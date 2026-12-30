# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.frappeclient import FrappeClient
from frappe.model.document import Document

if TYPE_CHECKING:
	from frappe.types import DF


class ConsoleIntegrationSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	if TYPE_CHECKING:
		access_key: DF.Data
		console_url: DF.Data
		secret: DF.Password
	# end: auto-generated types

	def get_slave_excluded_apps(self, apps: list[str]) -> set[str]:
		secret = self.get_password("secret", raise_exception=False)
		if not (self.console_url and self.access_key and secret and apps):
			return set()

		client = FrappeClient(self.console_url.rstrip("/"), api_key=self.access_key, api_secret=secret)
		# FrappeClient.get_list has no timeout. Bound this optional build lookup.
		with client.session as session:
			response = session.get(
				f"{client.url}/api/resource/App",
				headers=client.headers,
				params={
					"filters": json.dumps({"excluded_in_slave": 1, "name": ["in", apps]}),
					"limit_page_length": len(apps),
				},
				timeout=10,
			)
			response.raise_for_status()
			return {row["name"] for row in response.json()["data"]}.intersection(apps) - {"frappe"}

	def get_sites_without_slaves(self, sites: list[str]) -> list[str]:
		secret = self.get_password("secret", raise_exception=False)
		if not (self.console_url and self.access_key and secret):
			frappe.throw(_("Configure Console Integration Settings before selecting sites for update."))

		with FrappeClient(self.console_url.rstrip("/"), api_key=self.access_key, api_secret=secret) as client:
			masters = client.get_list(
				"Instance",
				fields=["name", "subscription"],
				filters={
					"name": ["in", sites],
					"instance_type": "Master",
					"status": ["!=", "Archived"],
				},
				limit_page_length=len(sites),
			)
			subscriptions = [master["subscription"] for master in masters if master.get("subscription")]
			slaves = (
				client.get_list(
					"Instance",
					fields=["subscription"],
					filters={
						"subscription": ["in", subscriptions],
						"instance_type": "Slave",
						"setup_complete": 1,
						"status": ["not in", ["Archived", "Archiving"]],
					},
					limit_page_length=10000,
				)
				if subscriptions
				else []
			)

		slave_subscriptions = {slave["subscription"] for slave in slaves}
		master_subscriptions = {master["name"]: master.get("subscription") for master in masters}
		return [site for site in sites if master_subscriptions.get(site) not in slave_subscriptions]
