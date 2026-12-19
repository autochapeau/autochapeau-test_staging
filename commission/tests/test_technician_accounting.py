from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestTechnicianAccounting(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.resource_calendar_id.tz = "UTC"
        cls.journal = cls.env["account.journal"].create({
            "name": "Technician accrual", "code": "TECH", "type": "general",
        })
        cls.expense, cls.payable = cls.env["account.account"].create([
            {"name": "Commission expense", "code": "681211", "account_type": "expense"},
            {"name": "Accrued commissions", "code": "281211", "account_type": "liability_current"},
        ])
        cls.period = {"date_from": "2025-03-01", "date_to": "2025-03-31"}
        cls.settlement = cls.env["technicians.commission.settlement"].create(cls.period)

    def enable(self):
        settings = self.env["res.config.settings"].create({
            "technician_accrual_enabled": True,
            "technician_journal_id": self.journal.id,
            "technician_expense_id": self.expense.id,
            "technician_payable_id": self.payable.id,
        })
        settings.set_values()
        self.assertTrue(self.company.technician_accrual_enabled)

    def test_invalid_configuration(self):
        with self.assertRaises(ValidationError):
            self.env["res.config.settings"].create({"technician_accrual_enabled": True}).set_values()

    def test_disabled(self):
        self.company.technician_accrual_enabled = False
        self._create_services(125)
        self.settlement.action_settle()
        self.assertEqual(self.settlement.total, 125)
        self.assertFalse(self.settlement.move_id)
        self.assertEqual(self.settlement.state, "settled")

    def test_empty(self):
        self.enable()
        self.settlement.action_settle()
        self.assertFalse(self.settlement.move_id)

    def _create_services(self, amount):
        staff = self.env["hr.employee"].create([
            {"name": name, "is_technician": True} for name in ("Tech A", "Tech B")
        ])
        model = self.env["fleet.vehicle.model"].create({
            "name": "Test car", "brand_id": self.env["fleet.vehicle.model.brand"].create({"name": "Test"}).id,
        })
        vehicle = self.env["fleet.vehicle"].create({"model_id": model.id, "vin_sn": "TECH12345678"})
        order = self.env["car.work.order"].create({
            "vehicle_id": vehicle.id, "partner_id": self.company.partner_id.id,
        })
        product = self.env["product.product"].create({
            "name": "Repair", "type": "service", "technicians_commission_amount": amount,
        })
        for end in ("2025-03-31 23:59:59", "2025-04-01 00:00:00"):
            self.env["car.workorder.service"].create({
                "product_id": product.id, "staff_ids": [Command.set(staff.ids)],
                "date_end": end, "workorder_id": order.id,
            })
        order.state = "done"

    def test_rounding(self):
        self.enable()
        self._create_services(125.01)
        self.settlement.action_settle()
        self.assertEqual(sorted(self.settlement.line_ids.mapped("amount")), [62.50, 62.51])
        self.assertAlmostEqual(sum(self.settlement.move_id.line_ids.mapped("debit")), 125.01)

    def test_settle(self):
        self.enable()
        self._create_services(125)
        self.settlement.action_settle()
        move = self.settlement.move_id
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.journal_id, self.journal)
        self.assertEqual(move.date, self.settlement.date_to)
        self.assertEqual(self.settlement.total, 125)
        self.assertEqual(move.line_ids.filtered(lambda l: l.account_id == self.expense).mapped("debit"), [62.5, 62.5])
        self.assertEqual(move.line_ids.filtered(lambda l: l.account_id == self.payable).mapped("credit"), [62.5, 62.5])
        with self.assertRaises(UserError):
            self.settlement.action_settle()
        with self.assertRaises(UserError):
            self.settlement.action_cancel()
        with self.assertRaises(UserError):
            self.settlement.line_ids.unlink()
        with self.assertRaises(UserError):
            self.settlement.create(self.period).action_settle()
