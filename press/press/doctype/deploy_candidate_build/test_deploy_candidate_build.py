# Copyright (c) 2025, Frappe and Contributors
# See license.txt


import json
import typing
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.bench.bench import Bench
from press.press.doctype.deploy_candidate.test_deploy_candidate import (
	create_test_deploy_candidate,
	create_test_deploy_candidate_build,
	create_test_press_admin_team,
)
from press.press.doctype.deploy_candidate_build.deploy_candidate_build import DeployCandidateBuild
from press.press.doctype.release_group.test_release_group import (
	create_test_release_group,
)
from press.press.doctype.server.test_server import create_test_server

if typing.TYPE_CHECKING:
	from press.press.doctype.deploy.deploy import Deploy
	from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate


@patch("press.press.doctype.deploy_candidate.deploy_candidate.frappe.db.commit", new=Mock())
@patch.object(AgentJob, "enqueue_http_request", new=Mock())
class TestDeployCandidateBuild(unittest.TestCase):
	def setUp(self):
		self.team = create_test_press_admin_team()
		self.user: str = self.team.user
		app = create_test_app()
		self.create_build_servers()
		group = create_test_release_group(
			[app], self.user, servers=[self.x86_build_server.name, self.arm_build_server.name]
		)
		group.db_set("team", self.team.name)
		frappe.set_user(self.user)
		self.deploy_candidate = create_test_deploy_candidate(group)
		self.deploy_candidate_build = create_test_deploy_candidate_build(self.deploy_candidate)
		self.deploy_candidate_build.run_build = False

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def test_anydesk_requires_private_group_and_declared_source(self):
		build = self.deploy_candidate_build
		app = build.candidate.apps[0]
		app.app = "ai"
		project = {"ai": {"pyproject": {"deploy": {"dependencies": {"anydesk": True}}}}}
		self.assertFalse(build._includes_anydesk(project))
		frappe.db.set_value("App Source", app.source, "repository_url", "https://github.com/divic-tech/ai")
		self.assertFalse(build._includes_anydesk({"ai": {"pyproject": {}}}))
		self.assertTrue(build._includes_anydesk(project))
		frappe.db.set_value("Release Group", build.group, "public", 1)
		self.assertFalse(build._includes_anydesk(project))

	def test_anydesk_worker_image(self):
		build = self.deploy_candidate_build
		build.candidate._set_additional_packages()
		build.candidate._set_container_mounts()
		with TemporaryDirectory() as build.build_directory:
			self.assertNotIn("deb.anydesk.com", build._generate_dockerfile())
			build.includes_anydesk = True
			for platform, arch in (("x86_64", "amd64"), ("arm64", "arm64")):
				build.platform = platform
				content = build._generate_dockerfile()
				self.assertIn(f"_{arch}.deb", content)
				self.assertIn("sha256sum --check", content)
				self.assertIn("/usr/local/bin/anydesk", content)

	def test_sandbox_requires_matching_image_and_respects_policy(self):
		build = self.deploy_candidate_build
		build.includes_anydesk = True
		build.docker_image = "registry.test/bench:1"
		build.status = "Success"
		build.insert()
		bench = frappe.new_doc("Bench")
		bench.group, bench.candidate, bench.build = build.group, build.deploy_candidate, build.name
		config = {"docker_image": build.docker_image, "single_container": True}
		bench.update_bench_config_with_rg_config(dict(config))
		self.assertIs(json.loads(bench.bench_config)["cli_sandbox"], True)
		for override in ({"docker_image": "other"}, {"single_container": False}):
			bench.update_bench_config_with_rg_config(config | override)
			self.assertNotIn("cli_sandbox", json.loads(bench.bench_config))
		frappe.db.set_value("Release Group", build.group, "bench_config", '{"cli_sandbox": false}')
		bench.update_bench_config_with_rg_config(config)
		self.assertIs(json.loads(bench.bench_config)["cli_sandbox"], False)

	def create_build_servers(self):
		self.x86_build_server = create_test_server(platform="x86_64", use_for_build=True)
		self.arm_build_server = create_test_server(platform="arm64", use_for_build=True)

	@patch("press.press.doctype.deploy_candidate_build.deploy_candidate_build.Agent")
	def test_agent_build_publishes_one_compressed_image(self, agent):
		build = self.deploy_candidate_build
		build.build_server = self.x86_build_server.name
		build.docker_image_repository = "registry.example.test/fodista/bench"
		build.docker_image_tag = "build-001"
		build._package_and_upload_context = Mock(return_value="context.tar.gz")
		build._fetch_registry_settings = Mock(
			return_value=frappe._dict(
				{
					"docker_registry_url": "registry.example.test",
					"docker_registry_username": "user",
					"docker_registry_password": "password",
				}
			)
		)

		for enabled in (0, 1):
			frappe.db.set_value("Release Group", build.candidate.group, "apply_new_build", enabled)
			agent.reset_mock()
			build._run_agent_jobs()

			agent.return_value.run_build.assert_called_once()
			parameters = agent.return_value.run_build.call_args.args[0]
			self.assertTrue(parameters["apply_new_build"])
			self.assertEqual(parameters["image_compression"], "zstd")
			self.assertEqual(parameters["image_compression_level"], 22)
			self.assertTrue(parameters["force_compression"])
			self.assertTrue(parameters["oci_mediatypes"])

	def test_local_push_always_compresses_all_layers(self):
		build = self.deploy_candidate_build
		build.docker_image_repository = "registry.example.test/fodista/bench"
		build.docker_image_tag = "build-001"
		for enabled in (0, 1):
			frappe.db.set_value("Release Group", build.candidate.group, "apply_new_build", enabled)
			build.no_push = False
			command = build._get_local_build_command(build._use_buildx_builder())
			self.assertIn("--builder", command)
			output = command[command.index("--output") + 1].split(",")
			for option in (
				"push=true",
				"compression=zstd",
				"compression-level=22",
				"force-compression=true",
				"oci-mediatypes=true",
			):
				self.assertIn(option, output)

			build.no_push = True
			command = build._get_local_build_command(build._use_buildx_builder())
			self.assertIn("--load", command)
			self.assertNotIn("--output", command)
			self.assertEqual("--builder" in command, bool(enabled))

	@patch("press.press.doctype.deploy_candidate_build.deploy_candidate_build.Agent")
	def test_agent_build_without_push_preserves_local_build(self, agent):
		build = self.deploy_candidate_build
		build.no_push = True
		build.build_server = self.x86_build_server.name
		build.docker_image_repository = "registry.example.test/fodista/bench"
		build.docker_image_tag = "build-001"
		build._package_and_upload_context = Mock(return_value="context.tar.gz")
		build._fetch_registry_settings = Mock(
			return_value=frappe._dict(
				{
					"docker_registry_url": "registry.example.test",
					"docker_registry_username": "user",
					"docker_registry_password": "password",
				}
			)
		)

		build._run_agent_jobs()

		parameters = agent.return_value.run_build.call_args.args[0]
		self.assertFalse(parameters["apply_new_build"])
		self.assertEqual(parameters["image_tag"], "build-001")
		self.assertNotIn("image_compression", parameters)

	@patch("press.press.doctype.deploy_candidate.deploy_candidate.frappe.enqueue_doc", new=Mock())
	@patch.object(DeployCandidateBuild, "_process_run_build", new=Mock())
	@patch.object(Bench, "after_insert", new=Mock())
	def test_correct_build_flow(self):
		dc: DeployCandidate = self.deploy_candidate
		deploy_candidate_build_name = dc.build().get("message")

		deploy_candidate_build: DeployCandidateBuild = frappe.get_doc(
			"Deploy Candidate Build", deploy_candidate_build_name
		)

		deploy_candidate_build.set_build_server()
		build_server_platform = frappe.get_value("Server", deploy_candidate_build.build_server, "platform")
		self.assertEqual(build_server_platform, "x86_64")
		deploy_candidate_build.status = "Success"
		deploy_candidate_build.save()

		job = frappe._dict(
			{"request_data": json.dumps({"deploy_candidate_build": deploy_candidate_build_name})}
		)
		deploy_candidate_build.process_run_build(job, response_data=None)

		# Intel build has finished and been processed
		dc: DeployCandidate = dc.reload()
		self.assertEqual(dc.intel_build, deploy_candidate_build_name)

		# Auto triggered from process run build of the last dc
		newly_created_build: DeployCandidateBuild = frappe.get_last_doc(
			"Deploy Candidate Build", {"deploy_candidate": dc.name}
		)
		self.assertEqual(newly_created_build.platform, "arm64")

		job = frappe._dict({"request_data": json.dumps({"deploy_candidate_build": newly_created_build.name})})
		newly_created_build.status = "Success"
		newly_created_build.save()
		newly_created_build.process_run_build(job, response_data=None)

		# ARM Build has finished and been processed
		dc: DeployCandidate = dc.reload()
		self.assertEqual(dc.arm_build, newly_created_build.name)

		# Assert no more builds are created
		test_build: DeployCandidateBuild = frappe.get_last_doc(
			"Deploy Candidate Build", {"deploy_candidate": dc.name}
		)
		self.assertEqual(test_build.name, newly_created_build.name)

	@patch("press.press.doctype.deploy_candidate.deploy_candidate.frappe.enqueue_doc", new=Mock())
	@patch.object(Bench, "after_insert", new=Mock())
	@patch.object(DeployCandidateBuild, "_process_run_build", new=Mock())
	def test_multi_server_deploy(self):
		dc: DeployCandidate = self.deploy_candidate
		deploy_candidate_build_name = dc.build_and_deploy()

		# Intel Build
		deploy_candidate_build: DeployCandidateBuild = frappe.get_doc(
			"Deploy Candidate Build", deploy_candidate_build_name
		)
		deploy_candidate_build.status = "Success"
		deploy_candidate_build.docker_image = "testdockerimage"
		deploy_candidate_build.includes_anydesk = True
		deploy_candidate_build.save()
		job = frappe._dict(
			{
				"request_data": json.dumps(
					{
						"deploy_candidate_build": deploy_candidate_build_name,
						"deploy_after_build": deploy_candidate_build.deploy_after_build,
					}
				)
			}
		)
		deploy_candidate_build.process_run_build(job, response_data=None)

		# Ensure no deploy create after only one build is completed
		self.assertEqual(frappe.get_all("Deploy", {"candidate": dc.name}), [])

		# ARM Build
		newly_created_build: DeployCandidateBuild = frappe.get_last_doc(
			"Deploy Candidate Build", {"deploy_candidate": dc.name}
		)
		newly_created_build.status = "Success"
		newly_created_build.docker_image = "testdockerimage2"
		newly_created_build.save()
		job = frappe._dict(
			{
				"request_data": json.dumps(
					{
						"deploy_candidate_build": newly_created_build.name,
						"deploy_after_build": newly_created_build.deploy_after_build,
					}
				)
			}
		)
		newly_created_build.process_run_build(job, response_data=None)
		self.assertEqual(len(frappe.get_all("Deploy", {"candidate": dc.name})), 1)

		# Check correct build association with the bench
		deploy: Deploy = frappe.get_doc("Deploy", {"candidate": dc.name})
		for bench_ref in deploy.benches:
			server, bench = bench_ref.server, bench_ref.bench
			build = frappe.get_value("Bench", bench, "build")
			server_platform = frappe.get_value("Server", server, "platform")
			build_platform = frappe.get_value("Deploy Candidate Build", build, "platform")

			self.assertEqual(server_platform, build_platform)
			config = json.loads(frappe.get_value("Bench", bench, "bench_config"))
			self.assertEqual(config.get("cli_sandbox"), True if build_platform == "x86_64" else None)
			if build_platform == "arm64":
				self.assertEqual(newly_created_build.name, build)
			else:
				self.assertEqual(deploy_candidate_build.name, build)
