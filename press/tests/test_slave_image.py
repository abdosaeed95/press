# Copyright (c) 2026, Frappe and contributors
# See license.txt

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from press.press.doctype.console_integration_settings.console_integration_settings import (
	ConsoleIntegrationSettings,
)
from press.press.doctype.deploy_candidate.deploy_candidate import DeployCandidate
from press.press.doctype.deploy_candidate_build.deploy_candidate_build import DeployCandidateBuild
from press.tests.test_bench_image import TEMPLATES


def render(template, context, is_path=False):
	if is_path:
		return TEMPLATES.get_template(template).render(context)
	return template or ""


class TestSlaveImage(unittest.TestCase):
	def setUp(self):
		directory = TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.path = Path(directory.name)
		self.build = object.__new__(DeployCandidateBuild)
		self.build.name = "test-build"
		self.build.group = "test-group"
		group_flag = patch("frappe.get_value", return_value=0)
		self.group_flag = group_flag.start()
		self.addCleanup(group_flag.stop)
		self.build.platform = "x86_64"
		self.build.includes_anydesk = True
		self.build.build_directory = directory.name
		self.build.docker_image_repository = "registry.test/bench"
		self.build.docker_image_tag = "candidate"
		self.build.no_cache = self.build.no_push = False
		candidate = self.build.candidate = object.__new__(DeployCandidate)
		candidate.apps = [frappe._dict(app=app, app_name=app) for app in ("frappe", "fodista", "ai", "dash")]
		candidate.packages = [frappe._dict(package_manager="apt", package="shared-package")]
		candidate.dependencies = []
		candidate.get_dependency_version = Mock(return_value="0.12.6")
		candidate.apply_new_build = True
		self.pmf = {
			app.app: {
				"repo_path": self.path / app.app,
				"pyproject": {"deploy": {"dependencies": {"apt": {"packages": [app.app + "-pkg"]}}}},
			}
			for app in candidate.apps
		}
		for files in self.pmf.values():
			files["repo_path"].mkdir()

	@patch("frappe.render_template", side_effect=render)
	@patch("frappe.get_single")
	def test_group_opt_out_skips_console_and_preserves_regular_image(self, settings, _render):
		self.group_flag.return_value = 1
		self.build._prepare_slave_image(self.pmf)
		self.group_flag.assert_called_once_with("Release Group", self.build.group, "exclude_slave_build")
		settings.assert_not_called()
		self.assertFalse(self.build._has_slave_image())
		self.assertFalse((self.path / "apps-slave.txt").exists())
		self.build._generate_apps_txt()
		self.assertEqual((self.path / "apps.txt").read_text(), "frappe\nfodista\nai\ndash")
		self.assertIn("apps/dash", self.build._generate_dockerfile())

	@patch("frappe.logger")
	@patch("frappe.get_single")
	def test_excluded_dependency_keeps_the_regular_image_only(self, settings, logger):
		settings.return_value.get_slave_excluded_apps.return_value = {"ai"}
		(self.path / "fodista" / "hooks.py").write_text('required_apps = ["ai"]')
		self.build._prepare_slave_image(self.pmf)
		logger.return_value.warning.assert_called_once()
		self.assertFalse(self.build._has_slave_image())

	@patch("frappe.render_template", side_effect=render)
	@patch("frappe.get_single")
	def test_slave_dockerfile_filters_packages_and_apps_before_installation(self, settings, _render):
		settings.return_value.get_slave_excluded_apps.return_value = {"ai", "dash", "frappe"}
		with patch.object(
			DeployCandidate, "append", lambda doc, key, row: doc.packages.append(frappe._dict(row))
		):
			self.build._prepare_slave_image(self.pmf)
			self.build.candidate._update_packages(self.pmf)
			self.build.candidate._set_additional_packages()
		self.build._generate_apps_txt()
		primary = self.build._generate_dockerfile()
		slave = (self.path / "Dockerfile.slave").read_text()
		self.assertTrue(self.build._has_slave_image())
		self.assertEqual((self.path / "apps-slave.txt").read_text(), "frappe\nfodista")
		self.assertEqual((self.path / "apps.txt").read_text(), "frappe\nfodista\nai\ndash")
		self.assertIn("apps-slave.txt /home/frappe/frappe-bench/sites/apps.txt", slave)
		self.assertIn("shared-package", slave)
		self.assertIn("fodista-pkg", slave)
		for marker in ("deb.anydesk.com", "apps/ai", "ai-pkg", "apps/dash", "dash-pkg"):
			self.assertIn(marker, primary)
			self.assertNotIn(marker, slave)
		self.assertNotIn("apps-slave.txt", primary)
		command = self.build._get_local_build_command(True, slave=True)
		self.assertEqual(command[command.index("-t") + 1], "registry.test/bench:candidate-slave")
		self.assertEqual(command[command.index("-f") + 1], str(self.path / "Dockerfile.slave"))
		self.assertIn("name=registry.test/bench:candidate-slave,", command[command.index("--output") + 1])

	@patch("frappe.logger")
	@patch("frappe.get_single")
	def test_missing_or_unavailable_exclusions_keep_the_regular_build(self, settings, logger):
		settings.return_value.get_slave_excluded_apps.return_value = set()
		self.build._prepare_slave_image(self.pmf)
		self.assertFalse(self.build._has_slave_image())
		settings.side_effect = TimeoutError
		self.build._prepare_slave_image(self.pmf)
		logger.return_value.warning.assert_called_once()
		self.assertFalse(self.build._has_slave_image())

	@patch("requests.Session.get")
	def test_lookup_is_bounded_and_only_returns_matching_exclusions(self, get):
		settings = object.__new__(ConsoleIntegrationSettings)
		settings.console_url = "https://console.test/"
		settings.access_key = "key"
		settings.get_password = Mock(return_value="secret")
		get.return_value.json.return_value = {"data": [{"name": app} for app in ("frappe", "dash", "other")]}
		apps = ["frappe", "fodista", "dash"]
		self.assertEqual(settings.get_slave_excluded_apps(apps), {"dash"})
		self.assertEqual(get.call_args.args[0], "https://console.test/api/resource/App")
		self.assertEqual(get.call_args.kwargs["timeout"], 10)
		params = get.call_args.kwargs["params"]
		self.assertEqual(json.loads(params["filters"]), {"excluded_in_slave": 1, "name": ["in", apps]})
		self.assertEqual(params["limit_page_length"], len(apps))
