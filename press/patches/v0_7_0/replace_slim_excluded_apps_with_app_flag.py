# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe


def execute():
	frappe.delete_doc_if_exists("DocType", "Slim Excluded Apps", force=True)
	frappe.delete_doc_if_exists("DocType", "Slim Excluded App", force=True)
