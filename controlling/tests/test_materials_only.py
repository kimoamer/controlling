"""A company that values its goods by materials and packaging only: the cost of the factory is an expense of the month,
and nothing is taken twice or left out."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import statement
from controlling.tests import training

COMPANY, ABBR, PREFIX = "_Test Materials Only", "TMAO", "_TMO "


class Materials(training.Month):
	loads = False


class TestMaterialsOnly(FrappeTestCase):
	def test_the_month_of_the_specification(self):
		month = Materials(COMPANY, ABBR, PREFIX).build()
		found = statement.read(
			{"company": COMPANY, **training.JAN, "view": statement.AFTER, "columns_by": "Cost Center"}
		)
		lines = {line.code: flt(line.cells.get((), {}).get("actual"), 2) for line in found.lines}
		self.assertEqual(lines["COGS"], -80000)
		self.assertEqual(lines["FACTORY"], -30000)
		self.assertEqual(lines["NET_RESULT"], 30000)
		closing = frappe.db.sql(
			"""select item_code, sum(stock_value_difference) from `tabStock Ledger Entry`
			where company = %s and is_cancelled = 0 and item_code in %s group by item_code""",
			(COMPANY, [month.name(item) for item in month.production]),
		)
		self.assertEqual(flt(sum(value for _item, value in closing), 2), 20000)
