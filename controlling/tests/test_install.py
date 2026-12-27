"""The app installs without the internet when what it needs is there (INT-03, D-10)."""

from unittest.mock import patch

import frappe
from frappe.installer import parse_app_name
from frappe.tests.utils import FrappeTestCase


class TestInstall(FrappeTestCase):
	def test_what_it_needs_is_found_without_a_question(self):
		required = frappe.get_hooks("required_apps", app_name="controlling")
		with patch("requests.head", side_effect=AssertionError("asks the internet")):
			self.assertEqual([parse_app_name(name) for name in required], ["erpnext"])
		self.assertIn("erpnext", frappe.get_installed_apps())
