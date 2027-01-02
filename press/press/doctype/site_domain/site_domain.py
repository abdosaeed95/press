# Copyright (c) 2020, Frappe and contributors
# For license information, please see license.txt
from __future__ import annotations

import json
import re
from typing import ClassVar

import frappe
import rq
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from press.agent import Agent
from press.api.site import check_dns_cname_a
from press.exceptions import (
	DNSValidationError,
)
from press.overrides import get_permission_query_conditions_for_doctype
from press.utils import log_error
from press.utils.dns import create_dns_record
from press.utils.jobs import has_job_timeout_exceeded


class SiteDomain(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		dns_response: DF.Code | None
		dns_type: DF.Literal["A", "NS", "CNAME"]
		domain: DF.Data
		cloudflare_custom_hostname_id: DF.Data | None
		cloudflare_error: DF.Code | None
		cloudflare_hostname_status: DF.Data | None
		cloudflare_last_synced: DF.Datetime | None
		cloudflare_ssl_status: DF.Data | None
		cloudflare_verification: DF.Code | None
		redirect_to_primary: DF.Check
		restrict_to_target_route: DF.Check
		target_route: DF.Data | None
		retry_count: DF.Int
		site: DF.Link
		status: DF.Literal["Pending", "In Progress", "Active", "Broken"]
		team: DF.Link
		tls_certificate: DF.Link | None
	# end: auto-generated types

	dashboard_fields: ClassVar = [
		"domain",
		"status",
		"dns_type",
		"site",
		"redirect_to_primary",
		"target_route",
		"restrict_to_target_route",
	]

	@staticmethod
	def get_list_query(query, filters=None, **list_args):
		domains = query.run(as_dict=1)
		if filters.site:
			host_name = frappe.db.get_value("Site", filters.site, "host_name")
			for domain in domains:
				if domain.domain == host_name:
					domain.primary = True
					break
			domains.sort(key=lambda domain: not domain.primary)
			return domains
		return None

	def after_insert(self):
		if self.default:
			return

		self.setup_cloudflare_saas()

		if self.has_root_tls_certificate:
			server = frappe.db.get_value("Site", self.site, "server")
			proxy_server = frappe.db.get_value("Server", server, "proxy_server")

			agent = Agent(server=proxy_server, server_type="Proxy Server")
			agent.add_domain_to_upstream(
				server=server, site=self.site, domain=self.domain, route=self.proxy_route
			)
			return

		self.create_tls_certificate()

	def setup_cloudflare_saas(self):
		from press.integrations.cloudflare_saas import provision_custom_hostname
		from press.press.doctype.cloudflare_settings.cloudflare_settings import (
			get_cloudflare_settings,
		)

		if self.has_root_tls_certificate:
			return

		settings = get_cloudflare_settings()
		if settings and settings.manage_saas and settings.default_zone:
			root_domain = frappe.get_doc("Root Domain", settings.default_zone)
			if root_domain.cloudflare_saas_enabled:
				provision_custom_hostname(self)

	@frappe.whitelist()
	def reconcile_cloudflare(self):
		from press.integrations.cloudflare_saas import reconcile_custom_hostname

		reconcile_custom_hostname(self)

	@property
	def proxy_route(self):
		if self.target_route:
			return {"target": self.target_route, "restrict": bool(cint(self.restrict_to_target_route))}
		return None

	def validate_route(self):
		self.target_route = (self.target_route or "").strip()
		if not self.target_route:
			self.restrict_to_target_route = 1
			return
		if self.default or self.redirect_to_primary:
			frappe.throw(_("A target route requires a custom domain without a primary redirect."))
		if not re.fullmatch(
			r"(?:/[A-Za-z0-9_~-][A-Za-z0-9_.~-]*)+", self.target_route
		) or self.target_route.endswith(".html"):
			frappe.throw(_("Enter a local path such as /dashboard/online/store without a query or fragment."))

	def validate(self):
		self.validate_route()
		if self.has_value_changed("redirect_to_primary"):
			if self.redirect_to_primary:
				self.setup_redirect_in_proxy()
			elif not self.is_new():
				self.remove_redirect_in_proxy()

	def on_update(self):
		previous = self.get_doc_before_save()
		if previous and previous.proxy_route != self.proxy_route:
			if self.status != "Active":
				frappe.throw(_("Only active domains can change their target route."))
			self.proxy_agent().update_host_route(self)

	@frappe.whitelist()
	def create_dns_record(self):
		site = frappe.get_doc("Site", self.site)
		if not self.domain.endswith(site.domain):
			return
		create_dns_record(site, self.domain)

	@property
	def default(self):
		return self.domain == self.site

	@property
	def has_root_tls_certificate(self):
		return bool(frappe.db.exists("Root Domain", self.domain.split(".", 1)[1], "name"))

	def setup_redirect_in_proxy(self):
		site = frappe.get_doc("Site", self.site)
		target = site.host_name
		if target == self.name:
			frappe.throw("Primary domain can't be redirected.", exc=frappe.exceptions.ValidationError)
		site.set_redirects_in_proxy([self.name])

	def remove_redirect_in_proxy(self):
		site = frappe.get_doc("Site", self.site)
		site.unset_redirects_in_proxy([self.name])

	def setup_redirect(self):
		self.redirect_to_primary = True
		self.save()

	def remove_redirect(self):
		self.redirect_to_primary = False
		self.save()

	def create_tls_certificate(self):
		certificate = frappe.get_doc(
			{
				"doctype": "TLS Certificate",
				"wildcard": False,
				"domain": self.domain,
				"team": self.team,
			}
		).insert()
		self.tls_certificate = certificate.name
		self.save()

	def process_tls_certificate_update(self):
		certificate = frappe.db.get_value(
			"TLS Certificate", self.tls_certificate, ["status", "creation"], as_dict=True
		)
		if certificate.status == "Active":
			self.create_agent_request()
		elif certificate.status == "Failure":
			self.status = "Broken"
			self.save()

	def proxy_agent(self):
		server = frappe.db.get_value("Site", self.site, "server")
		if frappe.db.get_value("Server", server, "is_standalone"):
			return Agent(server, server_type="Server")
		return Agent(frappe.db.get_value("Server", server, "proxy_server"), server_type="Proxy Server")

	def create_agent_request(self):
		self.proxy_agent().new_host(self)

	def create_remove_host_agent_request(self):
		self.proxy_agent().remove_host(self)

	def retry(self):
		self.status = "Pending"
		self.retry_count += 1
		self.save()
		if self.tls_certificate:
			certificate = frappe.get_doc("TLS Certificate", self.tls_certificate)
			certificate.obtain_certificate()
		else:
			self.create_tls_certificate()

	def on_trash(self):
		if self.domain == frappe.db.get_value("Site", self.site, "host_name"):
			frappe.throw(msg="Primary domain cannot be deleted", exc=frappe.exceptions.LinkExistsError)

		self.disavow_agent_jobs()
		if not (self.default and self.has_root_tls_certificate) or self.redirect_to_primary:
			self.create_remove_host_agent_request()
		if self.status == "Active":
			self.remove_domain_from_site_config()
		if self.cloudflare_custom_hostname_id:
			from press.integrations.cloudflare_saas import delete_custom_hostname

			delete_custom_hostname(self)

	def after_delete(self):
		self.delete_tls_certificate()

	def delete_tls_certificate(self):
		frappe.delete_doc("TLS Certificate", self.tls_certificate)

	def disavow_agent_jobs(self):
		jobs = frappe.get_all("Agent Job", filters={"host": self.name})
		for job in jobs:
			frappe.db.set_value("Agent Job", job.name, "host", None)

	def remove_domain_from_site_config(self):
		site_doc = frappe.get_doc("Site", self.site)
		if site_doc.status == "Archived":
			return
		site_doc.remove_domain_from_config(self.domain)


def process_new_host_job_update(job):
	domain_status = frappe.get_value("Site Domain", job.host, "status")

	updated_status = {
		"Pending": "Pending",
		"Running": "In Progress",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Broken",
	}[job.status]

	if updated_status != domain_status:
		frappe.db.set_value("Site Domain", job.host, "status", updated_status)
		if updated_status == "Active":
			frappe.get_doc("Site", job.site).add_domain_to_config(job.host)


def process_add_domain_to_upstream_job_update(job):
	request_data = json.loads(job.request_data)
	domain = request_data.get("domain")
	domain_status = frappe.get_value("Site Domain", domain, "status")

	updated_status = {
		"Pending": "Pending",
		"Running": "In Progress",
		"Success": "Active",
		"Failure": "Broken",
		"Delivery Failure": "Broken",
	}[job.status]

	if updated_status != domain_status:
		frappe.db.set_value("Site Domain", domain, "status", updated_status)

	if job.status in ["Failure", "Delivery Failure"]:
		frappe.db.set_value(
			"Product Trial Request", {"domain": request_data.get("domain")}, "status", "Error"
		)


def update_dns_type():
	Domain = frappe.qb.DocType("Site Domain")
	Certificate = frappe.qb.DocType("TLS Certificate")
	query = (
		frappe.qb.from_(Domain)
		.left_join(Certificate)
		.on(Domain.tls_certificate == Certificate.name)
		.where(Domain.tls_certificate.isnotnull())  # Don't query wildcard subdomains
		.select(
			Domain.name,
			Domain.domain,
			Domain.dns_type,
			Domain.site,
			Domain.tls_certificate,
			Certificate.retry_count,
		)
	)

	domains = query.run(as_dict=1)
	for domain in domains:
		if has_job_timeout_exceeded():
			return
		try:
			response = check_dns_cname_a(domain.site, domain.domain, ignore_proxying=True)
			if response["matched"] and response["type"] != domain.dns_type:
				frappe.db.set_value(
					"Site Domain", domain.name, "dns_type", response["type"], update_modified=False
				)
			if domain.retry_count > 0 and response["matched"]:
				# In the past we failed to obtain the certificate (likely because of DNS issues).
				# Since the DNS is now correct, we can retry obtaining the certificate.
				frappe.db.set_value(
					"TLS Certificate", domain.tls_certificate, "retry_count", 0, update_modified=False
				)

			pretty_response = json.dumps(response, indent=4, default=str)
			frappe.db.set_value(
				"Site Domain", domain.name, "dns_response", pretty_response, update_modified=False
			)
			frappe.db.commit()
		except DNSValidationError:
			pass
		except rq.timeouts.JobTimeoutException:
			return
		except Exception:
			frappe.db.rollback()
			log_error("DNS Check Failed", domain=domain)


get_permission_query_conditions = get_permission_query_conditions_for_doctype("Site Domain")
