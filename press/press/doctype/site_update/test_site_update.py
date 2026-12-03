# Copyright (c) 2020, Frappe and Contributors
# See license.txt


import json
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob, poll_pending_jobs
from press.press.doctype.agent_job.test_agent_job import fake_agent_job
from press.press.doctype.app.test_app import create_test_app
from press.press.doctype.app_release.test_app_release import create_test_app_release
from press.press.doctype.app_release_difference.app_release_difference import AppReleaseDifference
from press.press.doctype.app_source.test_app_source import create_test_app_source
from press.press.doctype.deploy_candidate_difference.test_deploy_candidate_difference import (
	create_test_deploy_candidate_differences,
)
from press.press.doctype.release_group.test_release_group import (
	create_test_release_group,
)
from press.press.doctype.site.test_site import create_test_bench, create_test_site
from press.press.doctype.site_plan.test_site_plan import create_test_plan
from press.press.doctype.site_update.site_update import (
	SiteUpdate,
	get_automatic_update_destination,
	run_scheduled_updates,
)
from press.press.doctype.subscription.test_subscription import create_test_subscription


@patch.object(SiteUpdate, "start", new=Mock())
def create_test_site_update(site: str, destination_group: str, status: str):
	return frappe.get_doc(
		dict(doctype="Site Update", site=site, destination_group=destination_group, status=status)
	).insert(ignore_if_duplicate=True)


class TestSiteUpdate(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	@patch.object(AgentJob, "enqueue_http_request")
	@patch.object(
		AppReleaseDifference, "set_deploy_type", new=lambda diff: diff.update({"deploy_type": "Pull"})
	)
	@patch("frappe.utils.now_datetime")
	def test_auto_update_waits_for_the_latest_version_to_be_tested(self, now_datetime, enqueue_http_request):
		now = frappe.utils.get_datetime("2026-11-12 06:00:00")
		eight_days_ago = frappe.utils.add_days(now, -8)
		now_datetime.return_value = now
		version = "Version 15"
		group = create_test_release_group(
			[create_test_app(), create_test_app("another_app", "Another App")], frappe_version=version
		)
		source = frappe.get_doc("App Source", group.apps[0].source)
		second_source = frappe.get_doc("App Source", group.apps[1].source)
		current = create_test_bench(group=group, creation=frappe.utils.add_days(now, -12))
		frappe.db.set_value("Deploy Candidate", current.candidate, "creation", current.creation)
		tested_release = create_test_app_release(app_source=source)
		second_tested_release = create_test_app_release(app_source=second_source)
		tested = create_test_bench(group=group, server=current.server, creation=eight_days_ago)
		frappe.db.set_value("Deploy Candidate", tested.candidate, "creation", frappe.utils.add_days(now, -10))
		create_test_deploy_candidate_differences(tested.candidate)
		tested_release.db_set("creation", eight_days_ago)
		second_tested_release.db_set("creation", eight_days_ago)
		site = create_test_site(bench=current.name, minimum_testing_days=8)
		older_tester = create_test_site(bench=tested.name, team=site.team, creation=eight_days_ago)
		for app in older_tester.apps:
			app.db_set("creation", eight_days_ago)
		self.assertEqual(get_automatic_update_destination(site).name, tested.name)

		latest_release = create_test_app_release(app_source=source)
		latest = create_test_bench(
			group=group, server=current.server, creation=frappe.utils.add_days(now, -9)
		)
		frappe.db.set_value("Deploy Candidate", latest.candidate, "creation", frappe.utils.add_days(now, -1))
		create_test_deploy_candidate_differences(latest.candidate)
		self.assertIsNone(site.schedule_automatic_update())
		self.assertFalse(frappe.db.exists("Site Update", {"site": site.name}))

		latest_release.db_set("creation", eight_days_ago)
		tester = create_test_site(bench=latest.name, team=site.team, creation=eight_days_ago)
		for app in tester.apps:
			app.db_set("creation", eight_days_ago)
		self.assertIsNone(site.schedule_automatic_update())

		frappe.db.set_value("Deploy Candidate", latest.candidate, "creation", eight_days_ago)
		tester.db_set("team", "different-team")
		self.assertIsNone(site.schedule_automatic_update())
		tester.db_set("team", site.team)

		changed_app = next(app for app in tester.apps if app.app == source.app)
		changed_app.db_set("creation", frappe.utils.add_to_date(eight_days_ago, seconds=1))
		self.assertIsNone(site.schedule_automatic_update())
		changed_app.db_set("creation", eight_days_ago)

		site.only_update_at_specified_time = 1
		self.assertIsNone(site.schedule_automatic_update())
		update = site.schedule_automatic_update(at_specified_time=True)
		self.assertEqual(frappe.db.get_value("Site Update", update, "destination_bench"), latest.name)
		self.assertEqual(frappe.db.get_value("Site", site.name, "status"), "Pending")

	@patch.object(AgentJob, "enqueue_http_request")
	@patch.object(
		AppReleaseDifference, "set_deploy_type", new=lambda diff: diff.update({"deploy_type": "Pull"})
	)
	def test_scheduled_auto_update_with_zero_testing_days_waits_for_latest_bench(self, enqueue_http_request):
		group = create_test_release_group([create_test_app()], frappe_version="Version 15")
		source = frappe.get_doc("App Source", group.apps[0].source)
		current = create_test_bench(group=group)
		create_test_app_release(app_source=source)
		older = create_test_bench(group=group, server=current.server)
		create_test_deploy_candidate_differences(older.candidate)
		create_test_app_release(app_source=source)
		group.create_deploy_candidate()
		site = create_test_site(bench=current.name, only_update_at_specified_time=1, minimum_testing_days=0)

		self.assertIsNone(site.schedule_automatic_update(at_specified_time=True))
		self.assertFalse(frappe.db.exists("Site Update", {"site": site.name}))

		latest = create_test_bench(group=group, server=current.server)
		create_test_deploy_candidate_differences(latest.candidate)
		update = site.schedule_automatic_update(at_specified_time=True)
		self.assertEqual(frappe.db.get_value("Site Update", update, "destination_bench"), latest.name)

	def test_retarget_preserves_schedule_and_uses_new_bench(self):
		version = "Version 15"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)
		bench1 = create_test_bench(group=group)

		create_test_app_release(app_source=app_source)
		bench2 = create_test_bench(group=group, server=bench1.server)
		create_test_deploy_candidate_differences(bench2.candidate)

		site = create_test_site(bench=bench1.name)
		scheduled_time = frappe.utils.add_days(frappe.utils.now_datetime(), 2)
		site_update_name = site.schedule_update(scheduled_time=scheduled_time)
		site_update = frappe.get_doc("Site Update", site_update_name)
		self.assertEqual(site_update.destination_bench, bench2.name)

		create_test_app_release(app_source=app_source)
		bench3 = create_test_bench(group=group, server=bench1.server)
		create_test_deploy_candidate_differences(bench3.candidate)

		site_update.retarget(bench3.name)
		site_update.reload()

		self.assertEqual(site_update.status, "Scheduled")
		self.assertEqual(site_update.scheduled_time, scheduled_time)
		self.assertEqual(site_update.destination_bench, bench3.name)
		self.assertEqual(site_update.destination_candidate, bench3.candidate)

	@patch("press.press.doctype.site_update.site_update.frappe.get_all")
	def test_reserved_scheduled_updates_wait_for_the_new_bench(self, get_all):
		get_all.return_value = []

		run_scheduled_updates()

		get_all.assert_called_once()
		filters = get_all.call_args.args[1]
		self.assertEqual(get_all.call_args.args[0], "Site Update")
		self.assertEqual(get_all.call_args.kwargs, {"pluck": "name"})
		self.assertEqual(filters["status"], "Scheduled")
		self.assertEqual(filters["pending_bench_update"], ("is", "not set"))
		self.assertEqual(filters["scheduled_time"][0], "<=")

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_update_of_v12_site_skips_search_index(self):
		version = "Version 12"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)
		bench1 = create_test_bench(group=group)

		create_test_app_release(
			app_source=app_source
		)  # creates pull type release diff only but args are same

		bench2 = create_test_bench(group=group, server=bench1.server)
		self.assertNotEqual(bench1, bench2)

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		site = create_test_site(bench=bench1.name)
		site.schedule_update()

		agent_job = frappe.get_last_doc("Agent Job", dict(job_type=("like", "Update Site %")))
		self.assertLess(dict(skip_search_index=False).items(), json.loads(agent_job.request_data).items())

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_update_of_non_v12_site_doesnt_skip_search_index(self):
		version = "Version 13"
		app = create_test_app()
		app_source = create_test_app_source(version=version, app=app)
		group = create_test_release_group([app], frappe_version=version)
		bench1 = create_test_bench(group=group)

		create_test_app_release(
			app_source=app_source
		)  # creates pull type release diff only but args are same

		bench2 = create_test_bench(group=group, server=bench1.server)
		self.assertNotEqual(bench1, bench2)

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		site = create_test_site(bench=bench1.name)
		site.schedule_update()

		agent_job = frappe.get_last_doc("Agent Job", dict(job_type=("like", "Update Site %")))
		self.assertLess(dict(skip_search_index=True).items(), json.loads(agent_job.request_data).items())

	@patch.object(AgentJob, "enqueue_http_request", new=Mock())
	def test_site_update_throws_when_destination_doesnt_have_all_the_apps_in_the_site(
		self,
	):
		app1 = create_test_app()  # frappe
		app2 = create_test_app("app2", "App 2")
		app3 = create_test_app("app3", "App 3")

		group = create_test_release_group([app1, app2, app3])
		bench1 = create_test_bench(group=group)
		bench2 = create_test_bench(group=group, server=bench1.server)

		bench2.apps.pop()
		bench2.apps.pop()
		bench2.save()

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		site = create_test_site(bench=bench1.name)

		self.assertRaisesRegex(
			frappe.ValidationError,
			f".*apps installed on {site.name}: app., app.$",
			site.schedule_update,
		)

	@patch("press.press.doctype.server.server.frappe.db.commit", new=MagicMock)
	def test_site_update_callback_reallocates_workers_after_disable_maintenance_mode_job(
		self,
	):
		app1 = create_test_app()  # frappe
		app2 = create_test_app("app2", "App 2")
		app3 = create_test_app("app3", "App 3")

		group = create_test_release_group([app1, app2, app3])
		bench1 = create_test_bench(group=group)
		bench2 = create_test_bench(group=group, server=bench1.server)

		create_test_deploy_candidate_differences(bench2.candidate)  # for site update to be available

		site = create_test_site(bench=bench1.name)
		plan = create_test_plan(site.doctype, cpu_time=8)
		create_test_subscription(site.name, plan.name, site.team)
		site.reload()

		server = frappe.get_doc("Server", bench1.server)
		server.disable_agent_job_auto_retry = True
		server.save()
		server.auto_scale_workers()
		bench1.reload()
		bench2.reload()
		self.assertEqual(site.bench, bench1.name)
		self.assertGreater(bench1.gunicorn_workers, 2)
		self.assertGreater(bench1.background_workers, 1)
		self.assertEqual(bench2.gunicorn_workers, 2)
		self.assertEqual(bench2.background_workers, 1)

		with fake_agent_job(
			"Update Site Pull",
			"Success",
			steps=[{"name": "Disable Maintenance Mode", "status": "Success"}],
		):
			site.schedule_update()
			poll_pending_jobs()

		bench1.reload()
		bench2.reload()
		site.reload()

		self.assertEqual(site.bench, bench2.name)
		self.assertEqual(bench1.gunicorn_workers, 2)
		self.assertEqual(bench1.background_workers, 1)
		self.assertGreater(bench2.gunicorn_workers, 2)
		self.assertGreater(bench2.background_workers, 1)
