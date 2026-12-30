"""Reconcile the optional shell VM independently of bench and server upgrades."""

import frappe

from press.runner import Ansible


def _enabled(settings, server):
	return bool(
		settings.enable_shared_shell
		and (not settings.shared_shell_pilot or settings.shared_shell_pilot == server.name)
		and server.is_primary
		and server.platform != "arm64"
	)


def reconcile():
	settings = frappe.get_single("Press Settings")
	for server in frappe.get_all(
		"Server",
		filters={"status": "Active", "is_server_setup": 1, "halt_agent_jobs": 0},
		fields=["name", "platform", "is_primary", "shared_shell_status"],
	):
		if not _enabled(settings, server) and server.shared_shell_status in (None, "", "Stopped"):
			continue
		frappe.enqueue(
			"press.integrations.shared_shell.apply",
			server_name=server.name,
			queue="long",
			timeout=2400,
			job_id=f"shared-shell-{server.name}",
			deduplicate=True,
		)


def apply(server_name):
	server = frappe.get_doc("Server", server_name)
	if server.status != "Active" or not server.is_server_setup or server.halt_agent_jobs:
		return
	# Re-read the current policy, including changes while this job was queued.
	enabled = _enabled(frappe.get_single("Press Settings"), server)
	status = "Failed"
	try:
		play = Ansible(
			playbook="shared_shell.yml",
			server=server,
			user=server._ssh_user(),
			port=server._ssh_port(),
			variables={"shell_enabled": enabled, "shell_recover": server.shared_shell_status == "Failed"},
		).run()
		if play.status == "Success":
			status = "Ready" if enabled else "Stopped"
	except Exception:
		frappe.log_error(title=f"Shared shell VM on {server.name}")
	server.db_set("shared_shell_status", status, update_modified=False)
