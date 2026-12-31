"""Company switches must stay independent across installs and upgrades."""

from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling import batch_issues, install

CHECK = "controlling_guard_batch_issues"
PICK = "controlling_batch_picking"
RESTORE = "controlling_restore_delivery_center"
COST = "controlling_cost_prior_issues"


class TestStockControls(TestCase):
	def test_controls_are_opt_in_and_not_copied_between_companies(self):
		fields = {f["fieldname"]: f for f in install.CUSTOM_FIELDS["Company"]}
		for name in (CHECK, PICK, RESTORE, COST):
			field = fields[name]
			self.assertEqual(field["default"], "ERPNext" if name == PICK else "0")
			self.assertEqual(field["no_copy"], 1)
		self.assertEqual(fields[PICK]["options"].splitlines(), ["ERPNext", batch_issues.AUTO, batch_issues.STRICT])

	def test_sync_adds_only_missing_controls_and_does_not_reset_existing_values(self):
		known = {}
		for dt, fields in install.CUSTOM_FIELDS.items():
			for field in fields:
				if field["fieldname"] in (PICK, RESTORE):
					continue
				entry = frappe._dict(field, dt=dt, name=dt + "-" + field["fieldname"])
				known[entry.name] = entry
		known["Company-" + CHECK].default = "1"
		with (
			patch.object(frappe, "get_all", return_value=list(known.values())),
			patch.object(frappe, "get_doc") as get_doc,
			patch.object(install, "create_custom_fields") as create,
		):
			install.sync_custom_fields()
			get_doc.assert_not_called()
			missing = create.call_args.args[0]
			self.assertEqual(set(missing), {"Company"})
			self.assertEqual({f["fieldname"] for f in missing["Company"]}, {PICK, RESTORE})
			self.assertEqual(known["Company-" + CHECK].default, "1")
