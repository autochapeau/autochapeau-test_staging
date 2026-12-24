from odoo import Command
from odoo.exceptions import AccessError, UserError

from .test_commission import TestCommissionStudio


class TestDiscountTarget(TestCommissionStudio):
    _isolate_commission_company = True

    def setUp(self):
        super().setUp()
        self.admin.write({"groups_id": [Command.link(self.env.ref("sales_team.group_sale_manager").id)]})
        self.branch.user_id = self.admin
        self.env["sale.discount.limit"].create({
            "name": "QA salesperson allowance", "user_ids": [Command.set(self.alice.ids)],
            "max_discount_percent": 10, "company_id": self.env.company.id,
        })
        self.env["sale.discount.limit"].create({
            "name": "QA approval authority", "user_ids": [Command.set(self.admin.ids)],
            "max_discount_percent": 100, "company_id": self.env.company.id,
        })
        # The inherited rollup case creates its own target for this same team and month.
        if self._testMethodName == "test_targets_rollup_without_double_count":
            return
        self.target = self.env["sales.commission.target"].create({
            "team_id": self.branch.id, "month": "2026-11-01", "amount": 10000,
            "member_target_ids": [Command.create({"user_id": self.alice.id, "amount": 10000})],
        })

    def review(self, order):
        self.env.flush_all()
        return self.env["sales.commission.discount.review"].with_user(self.admin).search([("order_id", "=", order.id)])

    def confirm_and_review(self, order, mode="excess"):
        order.with_user(self.admin).action_confirm()
        order.date_order = "2026-11-05 09:00:00"
        review = self.review(order)
        if mode == "excess":
            review.action_add_excess_discount()
        elif mode == "full":
            review.action_add_full_discount()
        return order

    def approved_order(self, price=10000, discount=25, confirm=True, mode="excess"):
        move = self.invoice(price=price, discount=discount)
        order = move.invoice_line_ids.sale_line_ids.order_id
        order.order_line.discount = discount
        order.with_user(self.admin).action_approve_discount()
        if confirm:
            self.confirm_and_review(order, mode)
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
        order.order_line.discount = 30
        order.with_user(self.alice).action_confirm()
        self.assertEqual(order.state, "draft")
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
        self.confirm_and_review(order)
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
        self.confirm_and_review(order)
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
        self.confirm_and_review(order)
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

    def test_salesperson_request_creates_one_activity_and_only_team_leader_confirms(self):
        invoice = self.invoice(price=10000)
        order = invoice.invoice_line_ids.sale_line_ids.order_id
        order.order_line.discount = 25
        self.branch.user_id = self.manager
        request = order.with_user(self.alice).action_confirm()
        self.assertEqual(request["tag"], "display_notification")
        self.assertEqual(order.state, "draft")
        order.with_user(self.alice).action_confirm()
        order.with_user(1).action_confirm()
        activity = order.sudo().activity_search(["sale_discount_limit.activity_discount_approval"])
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.user_id, self.manager)
        with self.assertRaises(AccessError):
            order.with_user(self.admin).action_approve_discount()
        with self.assertRaises(AccessError):
            order.with_user(self.alice).write({"discount_approved": True})
        for context in ({"default_discount_approved": True}, {"default_commission_discount_target_mode": "full"}):
            with self.assertRaises(AccessError):
                self.env["sale.order"].with_user(self.alice).with_context(**context).create({})
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.with_user(self.alice).write({"state": "sale"})
        order.with_user(self.manager).action_confirm()
        self.assertEqual(order.state, "sale")
        self.assertEqual(order.discount_approved_by_id, self.manager)
        self.assertFalse(order.sudo().activity_search(["sale_discount_limit.activity_discount_approval"]))
        self.assertEqual(order.commission_discount_target_amount, 0)

    def test_review_posts_full_or_excess_to_member_and_team_once(self):
        self.env["sale.discount.limit"].search([("user_ids", "in", self.alice.ids)]).max_discount_percent = 20
        first = self.approved_order(mode=False)
        self.assertEqual(first.commission_discount_limit, 20)
        self.assertEqual(self.target.effective_amount, 10000)
        review = self.review(first)
        self.assertEqual(review.full_amount, 2500)
        self.assertEqual(review.excess_amount, 500)
        with self.assertRaises(AccessError):
            review.with_user(self.alice).action_add_full_discount()
        review.action_add_full_discount()
        review.action_add_full_discount()
        with self.assertRaises(UserError):
            review.action_add_excess_discount()
        self.assertEqual(first.commission_discount_reviewed_by, self.admin)
        self.assertEqual(self.target.member_target_ids.effective_amount, 12500)
        self.assertEqual(self.target.effective_amount, 12500)
        second = self.approved_order(mode="excess")
        self.assertEqual(second.commission_discount_target_amount, 500)
        self.assertEqual(self.target.effective_amount, 13000)
        first.action_unlock()
        first.with_context(disable_cancel_warning=True).action_cancel()
        self.assertEqual(self.target.effective_amount, 10500)

    def test_limit_change_updates_an_existing_draft(self):
        invoice = self.invoice(price=10000)
        order = invoice.invoice_line_ids.sale_line_ids.order_id
        order.order_line.discount = 20
        self.assertTrue(order.discount_approval_required)
        rule = self.env["sale.discount.limit"].search([("user_ids", "in", self.alice.ids)])
        rule.max_discount_percent = 20
        self.assertFalse(order.discount_approval_required)
        order.with_user(self.alice).action_confirm()
        self.assertEqual(order.state, "sale")
        self.assertFalse(order.discount_approved)
