import unittest
from unittest.mock import MagicMock, patch

import frappe

from press.integrations import shared_shell


@patch.object(shared_shell, "frappe")
class TestSharedShell(unittest.TestCase):
	def setUp(self):
		self.settings = frappe._dict(enable_shared_shell=1, shared_shell_pilot="first")
		self.first = frappe._dict(name="first", is_primary=1, platform="x86_64")

	def test_pilot_schedules_only_the_selected_host_and_previously_managed_hosts(self, api):
		api.get_single.return_value = self.settings
		api.get_all.return_value = [
			self.first,
			frappe._dict(name="old", shared_shell_status="Ready", is_primary=1),
			frappe._dict(name="other", is_primary=1),
			frappe._dict(name="replica", is_primary=0),
			frappe._dict(name="arm", is_primary=1, platform="arm64"),
		]
		shared_shell.reconcile()
		self.assertEqual(
			[call.kwargs["server_name"] for call in api.enqueue.call_args_list], ["first", "old"]
		)
		self.assertTrue(api.enqueue.call_args.kwargs["deduplicate"])
		api.enqueue.reset_mock()
		self.settings.shared_shell_pilot = ""
		shared_shell.reconcile()
		self.assertEqual(api.enqueue.call_count, 3)

	@patch.object(shared_shell, "Ansible")
	def test_queued_work_rechecks_disable_and_reports_failed_health_checks(self, runner, api):
		api.get_single.return_value = self.settings
		server = MagicMock(is_primary=1, status="Active", is_server_setup=1, halt_agent_jobs=0)
		server.name = "first"
		api.get_doc.return_value = server
		runner.return_value.run.return_value.status = "Failure"
		shared_shell.apply("first")
		server.db_set.assert_called_once_with("shared_shell_status", "Failed", update_modified=False)
		self.settings.enable_shared_shell = 0
		runner.return_value.run.return_value.status = "Success"
		shared_shell.apply("first")
		self.assertFalse(runner.call_args.kwargs["variables"]["shell_enabled"])
		server.db_set.assert_called_with("shared_shell_status", "Stopped", update_modified=False)
		server.halt_agent_jobs = 1
		shared_shell.apply("first")
		self.assertEqual(runner.call_count, 2)


class TestBridgePolicy(unittest.TestCase):
	def test_only_trusted_images_receive_the_mount_even_with_group_overrides(self):
		from press.press.doctype.bench.bench import Bench

		bench = frappe._dict(
			group="team", build="build", candidate="candidate", apps=[frappe._dict(app="ai", source="repo")]
		)
		group = frappe._dict(bench_config='{"shared_shell":true}', public=True)
		with patch("press.press.doctype.bench.bench.frappe") as api:
			for url, policy, matched, expected in [
				("https://github.com/divic-tech/ai", {}, True, True),
				("https://github.com/divic-tech/ai", {}, False, False),
				("https://github.com/divic-tech/ai", {"cli_sandbox": False}, True, False),
				("https://example.org/other", {}, True, False),
			]:
				build = frappe._dict(name="verified", includes_anydesk=True) if matched else None
				api.db.get_value.side_effect = [group, build, url]
				Bench.update_bench_config_with_rg_config(bench, {"docker_image": "bench:v1", **policy})
				self.assertIs(frappe.parse_json(bench.bench_config)["shared_shell"], expected)
