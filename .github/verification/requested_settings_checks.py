"""Rollback-only acceptance checks for the requested operational settings."""
import importlib.util
from pathlib import Path
import unittest

from lxml import etree
from odoo import Command
from odoo.tests import loader
from odoo.tests.suite import OdooSuite

assert env.cr.dbname == "autochapeau_prod_test"
root = Path("/mnt/extra-addons")
source = root / ".github/verification/addon_tests/sale_split_payment/test_collection_fees.py"
spec = importlib.util.spec_from_file_location("odoo.addons.sale_split_payment.tests.test_requested_settings", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RequestedSettings(module.TestCollectionFeesProof):
    def test_fixed_fee_and_cap_before_tax(self):
        self.bank.write({"collection_fee_fixed": 10, "collection_fee_maximum": 100})
        pay = self.payment()
        pay.action_post()
        self.assertEqual(pay.collection_fee_amount, 100)
        self.assertEqual(pay.collection_fee_tax_amount, 15)
        liquidity, counterpart, extras = pay._seek_for_lines()
        self.assertEqual(liquidity.amount_currency, 11385)
        self.assertEqual(abs(counterpart.amount_currency), 11500)
        self.assertEqual(sum(pay.move_id.line_ids.mapped("balance")), 0)
        self.bank.write({"collection_fee_fixed": 99, "collection_fee_maximum": 200})
        self.assertEqual(pay.collection_fee_amount, 100)

    def test_fixed_fee_only_and_small_payment(self):
        self.bank.write({"collection_fee_percent": 0, "collection_fee_fixed": 10})
        pay = self.payment(amount=100)
        pay.action_post()
        self.assertEqual(pay.collection_fee_amount, 10)
        self.assertEqual(pay.collection_net_amount, 88.5)
        with self.assertRaises(module.ValidationError), self.env.cr.savepoint():
            self.payment(amount=5).action_post()

    def test_category_archive_keeps_existing_units(self):
        category = self.env["uom.category"].create({"name": "QA Archive Units"})
        unit = self.env["uom.uom"].create({"name": "QA Reference Unit", "category_id": category.id, "uom_type": "reference"})
        category.action_archive()
        self.assertFalse(self.env["uom.category"].search([("id", "=", category.id)]))
        self.assertEqual(unit.category_id, category)
        self.assertTrue(unit.active)
        category.action_unarchive()
        self.assertTrue(self.env["uom.category"].search([("id", "=", category.id)]))

    def test_salesperson_branch_defaults_and_override(self):
        branch = self.env["hr.department"].create({
            "name": "QA Default Branch", "department_type": "branche", "company_id": self.env.company.id,
        })
        other = branch.copy({"name": "QA Explicit Branch"})
        self.env.user.branch_id = branch
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id, "user_id": self.env.user.id,
            "order_type": "intern", "vehicle_id": self.vehicle.id,
        })
        self.assertEqual(order.branch_id, branch)
        order2 = order.copy({"branch_id": other.id})
        self.assertEqual(order2.branch_id, other)
        self.assertEqual(order._prepare_invoice()["branch_id"], branch.id)

    def test_collect_journal_hidden_and_proof_visible(self):
        for model, xmlid in (
            ("sale.split.payment.wizard", "sale_split_payment.view_sale_split_payment_wizard_form"),
            ("sale.multi.split.payment.wizard", "sale_split_payment.view_sale_multi_split_payment_wizard_form"),
        ):
            arch = etree.fromstring(self.env[model].get_view(self.env.ref(xmlid).id, "form")["arch"])
            self.assertTrue(all(node.get("invisible") == "1" for node in arch.xpath("//field[@name='journal_id']")))
            self.assertTrue(arch.xpath("//field[@name='transfer_proof_ids']"))


suite = OdooSuite(unittest.TestLoader().loadTestsFromTestCase(RequestedSettings))
try:
    result = loader.run_suite(suite)
    print("REQUESTED_SETTINGS_TESTS", result.testsRun, result.failures_count, result.errors_count, result.skipped)
    assert result.testsRun >= 5 and result.failures_count == result.errors_count == result.skipped == 0
finally:
    env.cr.rollback()
