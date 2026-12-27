"""frappe.desk.query_report.run and export_query, for one check before them: a limited user is not given the prepared
result another user has of a report of this app. What answers is what answered before, another app's override or Frappe's."""

import frappe

from controlling import permissions

RUN, EXPORT = "frappe.desk.query_report.run", "frappe.desk.query_report.export_query"


def previous(method, ours):
	chain = frappe.get_hooks("override_whitelisted_methods", {}).get(method, [])
	before = chain[: chain.index(ours)] if ours in chain else []
	return frappe.get_attr(before[-1] if before else method)


@frappe.whitelist()
@frappe.read_only()
def run(report_name, filters=None, **more):
	permissions.check_prepared(report_name, filters)
	return frappe.call(
		previous(RUN, "controlling.query_report.run"), report_name=report_name, filters=filters, **more
	)


@frappe.whitelist()
def export_query():
	permissions.check_prepared(frappe.form_dict.get("report_name"), frappe.form_dict.get("filters"))
	return previous(EXPORT, "controlling.query_report.export_query")()
