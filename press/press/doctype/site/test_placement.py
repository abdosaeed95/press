from unittest import TestCase
from unittest.mock import patch

import frappe
import requests

from press.press.doctype.site import placement


class TestPlacement(TestCase):
	def setUp(self):
		self.default = frappe._dict(server="default", group="group", candidate="new", use_for_new_sites=1)
		self.other = frappe._dict(server="other", group="group", candidate="new", use_for_new_sites=0)
		self.old = frappe._dict(server="old", group="group", candidate="old", use_for_new_sites=0)
		self.benches = [self.default, self.other, self.old]
		mock = patch.object(placement, "frappe")
		self.addCleanup(mock.stop)
		self.frappe = mock.start()
		self.frappe.DoesNotExistError = frappe.DoesNotExistError
		self.frappe.db.sql.return_value = [("other", 3)]
		self.frappe.db.get_single_value.return_value = "monitor.example"

	@patch.object(requests, "get")
	def test_measured_load_beats_default_and_site_count_within_latest_candidate(self, get):
		get.return_value.json.return_value = {
			"data": {
				"result": [
					{"metric": {"instance": server}, "value": [1, value]}
					for server, value in [("default", "0.8"), ("other", "0.2"), ("old", "0.1")]
				]
			}
		}
		self.assertIs(placement.least_loaded_bench(self.benches), self.other)
		get.assert_called_once()

	@patch.object(placement, "get_server_loads", return_value={"other": 0.4})
	def test_missing_measurement_is_not_zero(self, loads):
		self.assertIs(placement.least_loaded_bench(self.benches), self.other)

	@patch.object(requests, "get", side_effect=requests.Timeout)
	def test_timeout_uses_site_counts_including_empty_servers(self, get):
		self.frappe.db.sql.return_value = [("default", 2)]
		self.assertIs(placement.least_loaded_bench(self.benches), self.other)

	def test_single_current_server_skips_monitoring(self):
		self.assertIs(placement.least_loaded_bench([self.default, self.old]), self.default)
		self.frappe.db.get_single_value.assert_not_called()
