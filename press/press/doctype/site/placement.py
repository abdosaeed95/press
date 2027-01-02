from math import isfinite

import frappe
import requests
from frappe import _


def select_bench(proxy_servers, groups, *, preferred_cluster=None, server=None, server_cluster=None):
	Bench = frappe.qb.DocType("Bench")
	Server = frappe.qb.DocType("Server")

	bench_query = (
		frappe.qb.from_(Bench)
		.select(
			Bench.name, Bench.server, Bench.group, Bench.candidate, Bench.cluster, Server.use_for_new_sites
		)
		.join(Server)
		.on(Bench.server == Server.name)
		.where(Server.proxy_server.isin(proxy_servers))
		.where(Server.status == "Active")
		.where(Bench.group.isin(groups))
		.where(Bench.status == "Active")
		.orderby(Bench.creation, order=frappe.qb.desc)
	)
	if server:
		bench_query = bench_query.where(Server.name == server)
	else:
		bench_query = bench_query.where(Server.is_primary == 1)
	if server_cluster is not None:
		bench_query = bench_query.where(Server.cluster == server_cluster)

	benches = bench_query.run(as_dict=True) if proxy_servers else []
	if preferred_cluster:
		preferred = [bench for bench in benches if bench.cluster == preferred_cluster]
		benches = preferred or benches
	return least_loaded_bench(benches)


def least_loaded_bench(benches):
	"""Balance only replicas of the newest eligible deployment, in creation order."""
	if not benches:
		frappe.throw(_("No bench available to deploy this site"))

	latest = benches[0]
	servers = {}
	for bench in benches:
		if (bench.group, bench.candidate) == (latest.group, latest.candidate):
			servers.setdefault(bench.server, bench)
	if len(servers) == 1:
		return latest

	loads = get_server_loads()
	counts = dict(
		frappe.db.sql(
			"""
			SELECT server, COUNT(*) FROM tabSite
			WHERE server IN %s AND status NOT IN ('Archived', 'Suspended')
			GROUP BY server
			""",
			[tuple(servers)],
		)
	)
	return min(
		servers.values(),
		key=lambda b: (loads.get(b.server, float("inf")), counts.get(b.server, 0), -b.use_for_new_sites),
	)


def get_server_loads():
	"""Five-minute load per logical CPU, as in Server Stats, in one instant query."""
	monitor = frappe.db.get_single_value("Press Settings", "monitor_server")
	if not monitor:
		return {}

	try:
		doc = frappe.get_cached_doc("Monitor Server", monitor)
		password = doc.get_password("grafana_password", raise_exception=False)
		if not password:
			return {}
		response = requests.get(
			f"https://{monitor}/prometheus/api/v1/query",
			params={
				"query": 'avg by (instance) (node_load5{job="node"} and on(instance) (up{job="node"} == 1)) '
				'/ count by (instance) (node_cpu_seconds_total{job="node",mode="idle"})'
			},
			auth=(doc.prometheus_username or "frappe", password),
			timeout=2,
		)
		response.raise_for_status()
		return {
			row["metric"]["instance"]: load
			for row in response.json()["data"]["result"]
			if isfinite(load := float(row["value"][1])) and load >= 0
		}
	except (requests.RequestException, KeyError, IndexError, TypeError, ValueError, frappe.DoesNotExistError):
		frappe.logger().warning("Server load unavailable during site placement", exc_info=True)
		return {}
