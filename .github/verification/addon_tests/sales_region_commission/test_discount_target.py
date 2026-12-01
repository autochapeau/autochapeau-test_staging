from odoo import Command
from odoo.exceptions import AccessError, UserError

from .test_commission import TestCommissionStudio


class TestDiscountTarget(TestCommissionStudio):
    def setUp(self):
        super().setUp()
        self.admin.write({"groups_id": [Command.link(self.env.ref("sales_team.group_sale_manager").id)]})
        self.env["sale.discount.limit"].create({
            "name": "QA salesperson allowance", "user_ids": [Command.set(self.alice.ids)],
            "max_discount_percent": 10, "company_id": self.env.company.id,
        })
        self.env["sale.discount.limit"].create({
            "name": "QA approval authority", "user_ids": [Command.set(self.admin.ids)],
            "max_discount_percent": 100, "company_id": self.env.company.id,
        })
        self.target = self.env["sales.commission.target"].create({
            "team_id": self.branch.id, "month": "2026-11-01", "amount": 10000,
            "member_target_ids": [Command.create({"user_id": self.alice.id, "amount": 10000})],
        })

    def approved_order(self, price=10000, discount=25, confirm=True):
        move = self.invoice(price=price, discount=discount)
        order = move.invoice_line_ids.sale_line_ids.order_id
        order.order_line.discount = discount
        order.with_user(self.admin).action_approve_discount()
        if confirm:
            order.action_confirm()
            order.date_order = "2026-11-05 09:00:00"
        return order

    def test_excess_discount_adds_money_to_target_and_dashboard(self):
        order = self.approved_order()
        self.assertEqual(order.commission_discount_limit, 10)
        self.assertEqual(order.commission_discount_target_amount, 1500)
        share = self.target.member_target_ids
        self.assertEqual(share.effective_amount, 11500)
        data = self.env["sales.commission.entry"].with_user(self.alice).dashboard("2026-11-01")
        self.assertEqual(data["base_target"], 10000)
        self.assertEqual(data["target_increase"], 1500)
        self.assertEqual(data["target"], 11500)
        self.assertEqual([row["id"] for row in data["target_adjustments"]], [order.id])
        self.assertEqual(data["target_adjustments"][0]["allowed_discount"], 10)

    def test_unapproved_or_draft_orders_do_not_increase_target(self):
        order = self.approved_order(confirm=False)
        self.assertEqual(order.commission_discount_target_amount, 0)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.order_line.discount = 30
            order.action_confirm()
        self.assertEqual(self.target.member_target_ids.effective_amount, 10000)

    def test_multiple_orders_cancel_and_restore_without_duplicates(self):
        first = self.approved_order()
        second = self.approved_order(price=2000, discount=30)
        share = self.target.member_target_ids
        self.assertEqual(share.effective_amount, 11900)
        first.write({"state": "cancel"})
        self.assertEqual(share.effective_amount, 10400)
        first.write({"state": "sale"})
        self.assertEqual(share.effective_amount, 11900)
        first.write({"state": "sale"})
        self.assertEqual(share.effective_amount, 11900)
        second.date_order = "2026-12-05 09:00:00"
        self.assertEqual(share.effective_amount, 11500)

    def test_saved_allowance_survives_later_limit_change(self):
        order = self.approved_order()
        self.env["sale.discount.limit"].search([("user_ids", "in", self.alice.ids)]).max_discount_percent = 30
        order.action_unlock()
        order.order_line.price_unit = 20000
        self.assertEqual(order.commission_discount_limit, 10)
        self.assertEqual(order.commission_discount_target_amount, 3000)
        with self.assertRaises(AccessError):
            order.with_user(self.alice).write({"commission_discount_target_amount": 0})

    def test_tax_included_price_uses_untaxed_base(self):
        order = self.approved_order(confirm=False)
        tax = self.tax_sale_a.copy({"price_include": True, "amount": 15})
        order.order_line.write({"price_unit": 11500, "tax_id": [Command.set(tax.ids)]})
        order.with_user(self.admin).action_approve_discount()
        order.action_confirm()
        order.date_order = "2026-11-05 09:00:00"
        self.assertEqual(order.commission_discount_target_amount, 1500)

    def test_target_period_team_and_salesperson_scope(self):
        self.approved_order()
        bob = self.env["sales.commission.entry"].with_user(self.bob).dashboard("2026-11-01")
        self.assertEqual(bob["target_increase"], 0)
        self.assertFalse(bob["target_adjustments"])
        december = self.env["sales.commission.entry"].with_user(self.alice).dashboard("2026-12-01")
        self.assertEqual(december["target_increase"], 0)

    def test_tier_achievement_uses_increased_target(self):
        self.approved_order()
        self.rule.write({
            "calculation_method": "tiers",
            "tier_ids": [Command.create({"kind": "product", "category_id": self.category.id,
                                        "achievement_from": 0, "achievement_to": 99.99, "rate": 2}),
                         Command.create({"kind": "product", "category_id": self.category.id,
                                        "achievement_from": 100, "rate": 4})],
        })
        move = self.invoice(price=10000)
        move.action_post()
        self.assertEqual(self.entries(move).personal_target, 11500)
        self.assertAlmostEqual(self.entries(move).achievement_percent, 86.96)
        self.assertEqual(self.entries(move).rate, 2)

    def test_mixed_line_discounts_charge_only_each_excess(self):
        order = self.approved_order(price=10000, discount=30, confirm=False)
        self.env["sale.order.line"].create({
            "order_id": order.id, "product_id": self.product.id,
            "product_uom_qty": 1, "price_unit": 5000, "discount": 5,
            "tax_id": [Command.clear()],
        })
        order.with_user(self.admin).action_approve_discount()
        order.action_confirm()
        self.assertEqual(order.commission_discount_target_amount, 2000)

    def test_fixed_discount_line_uses_same_allowance(self):
        move = self.invoice(price=10000)
        order = move.invoice_line_ids.sale_line_ids.order_id
        self.env["sale.order.line"].create({
            "order_id": order.id, "product_id": self.service.id,
            "product_uom_qty": 1, "price_unit": -2500,
            "tax_id": [Command.clear()],
        })
        order.with_user(self.admin).action_approve_discount()
        order.action_confirm()
        self.assertEqual(order.commission_discount_target_amount, 1500)

    def test_old_approval_without_saved_allowance_is_not_guessed(self):
        move = self.invoice(price=10000)
        order = move.invoice_line_ids.sale_line_ids.order_id
        order.write({"discount_approved": True, "state": "sale"})
        self.assertFalse(order.commission_discount_limit_saved)
        self.assertEqual(order.commission_discount_target_amount, 0)

    def test_new_target_member_can_be_edited_before_selecting_user(self):
        share = self.env["sales.commission.target.member"].new({
            "amount": 100, "target_id": self.target.id,
        })
        self.assertEqual(share.discount_target_increase, 0)
        self.assertEqual(share.effective_amount, 100)
