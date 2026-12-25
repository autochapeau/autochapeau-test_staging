from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestApproval(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Isolate the fixture limits from existing rules on restored databases.
        cls.env["sale.discount.limit"].search([("company_id", "in", [False, cls.env.company.id])]).active = False
        cls.extra = {}
        cls.people, cls.teams = {}, {}
        cls.partner = cls.env["res.partner"].create({"name": "Customer"})
        cls.product = cls.env["product.product"].create({"name": "Service", "type": "service"})
        if "order_type" in cls.env["sale.order"]._fields:
            brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Approval QA"})
            model = cls.env["fleet.vehicle.model"].create({"name": "Test Car", "brand_id": brand.id})
            car = cls.env["fleet.vehicle"].create({
                "model_id": model.id, "license_plate": "QA-APPROVAL",
                "vin_sn": "QAAPPROVAL0000001", "driver_id": cls.partner.id,
            })
            cls.extra = {"order_type": "intern", "vehicle_id": car.id}
        for role, limit in (("rep", 0), ("branch", 15), ("region", 20), ("director", 100), ("contracts", 100)):
            cls.env["sale.discount.limit"].create({"discount_level": role, "max_discount_percent": limit})
            user = new_test_user(cls.env, login="discount_" + role, groups="sales_team.group_sale_salesman_all_leads")
            cls.people[role] = user
            cls.teams[role] = cls.env["crm.team"].create({
                "name": role, "discount_level": role, "user_id": user.id, "member_ids": [Command.set(user.ids)],
            })
        cls.teams["rep"].write({"discount_%s_id" % role: cls.teams[role].id
                                for role in ("branch", "region", "director")})

    def quote(self, percent, role="rep"):
        user = self.people[role]
        return self.env["sale.order"].with_user(user).create({
            **self.extra, "partner_id": self.partner.id, "team_id": self.teams[role].id, "user_id": user.id,
            "order_line": [Command.create({"product_id": self.product.id, "price_unit": 100, "discount": percent})],
        })

    def test_boundaries(self):
        for percent, count in ((0, 0), (0.01, 1), (15, 1), (15.01, 2), (20, 2), (20.01, 3), (100, 3)):
            with self.subTest(percent=percent):
                order = self.quote(percent)
                for role in ("branch", "region", "director")[:count]:
                    self.assertTrue(order.discount_confirm_blocked)
                    self.assertEqual(order.discount_step, role)
                    self.assertIn(self.people[role], order.sudo().activity_ids.user_id)
                    with self.assertRaises(UserError):
                        order.action_confirm()
                    manager = order.with_user(self.people[role])
                    self.assertTrue(manager.can_approve_discount)
                    manager.action_approve_discount()
                    self.assertEqual(order.state, "draft")
                with self.assertRaises(UserError):
                    order.with_user(self.people["director"]).action_confirm()
                self.assertFalse(order.discount_confirm_blocked)
                order.action_confirm()
                self.assertEqual(order.state, "sale")

    def test_rejection_and_edits(self):
        order = self.quote(20)
        order.with_user(self.people["branch"]).action_approve_discount()
        wizard = self.env["sale.discount.rejection"].with_user(self.people["region"]).create({
            "order_id": order.id, "reason": "Review price",
        })
        wizard.action_reject()
        self.assertEqual(order.discount_approval_state, "rejected")
        self.assertIn("Review price", order.discount_status)
        with self.assertRaises(UserError):
            order.action_confirm()
        order.action_restart_discount()
        order.with_user(self.people["branch"]).action_approve_discount()
        if self.extra.get("vehicle_id"):
            # Car orders only allow a single unit of each service.
            order.order_line.discount = 19
        else:
            order.order_line.product_uom_qty = 2
        self.assertEqual(order.discount_step, "branch")
        self.assertTrue(any("Review price" in msg.body for msg in order.message_ids))

    def test_guards(self):
        order = self.quote(25)
        for role in ("region", "director", "contracts", "rep"):
            with self.assertRaises(UserError):
                order.with_user(self.people[role]).action_approve_discount()
        with self.assertRaises(UserError):
            order.write({"discount_approved": True})
        with self.assertRaises(UserError):
            order.write({"state": "sale"})
        zero = self.quote(0)
        with self.assertRaises(UserError):
            (zero | order).action_confirm()
        self.assertEqual(zero.state, "draft")
        self.teams["rep"].discount_branch_id = False
        with self.assertRaises(UserError):
            order.action_confirm()
        self.assertEqual(order._discount_flow()["step"], "region")

    def test_manager_limit(self):
        self.assertEqual(self.people["branch"]._get_max_sale_discount_percent(), 15)
        self.quote(15, "branch").action_confirm()
        self.teams["branch"].member_ids = [Command.clear()]
        self.assertEqual(self.people["branch"]._get_max_sale_discount_percent(), 0)

    def test_amount_and_final_edit(self):
        order = self.quote(10)
        order.write({"order_line": [Command.create({
            "product_id": self.product.id, "price_unit": -8,
        })]})
        self.assertAlmostEqual(order.discount_max_percent, 18)
        for role in ("branch", "region"):
            order.with_user(self.people[role]).action_approve_discount()
        self.assertFalse(order.discount_confirm_blocked)
        order.order_line[0].price_unit = 105
        self.assertTrue(order.discount_confirm_blocked)
        self.assertFalse(order.discount_decisions)
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_history_and_membership(self):
        confirmed = self.quote(15)
        confirmed.with_user(self.people["branch"]).action_approve_discount()
        confirmed.action_confirm()
        draft = self.quote(15)
        draft.with_user(self.people["branch"]).action_approve_discount()
        self.teams["branch"].user_id = False
        with self.assertRaises(UserError):
            draft.action_confirm()
        confirmed.invalidate_recordset()
        self.assertEqual(confirmed.discount_approval_state, "approved")
        self.assertIn(self.people["branch"].name, confirmed.discount_history)

    def test_membership_conflict(self):
        self.env["ir.config_parameter"].sudo().set_param("sales_team.membership_multi", True)
        with self.assertRaises(ValidationError):
            self.env["crm.team.member"].create({
                "crm_team_id": self.teams["region"].id, "user_id": self.people["branch"].id,
            })

    def test_legacy(self):
        self.env["sale.discount.limit"].search([]).write({"active": False})
        self.teams["rep"].discount_level = False
        self.env["sale.discount.limit"].create({
            "user_ids": [Command.set(self.people["branch"].ids)], "max_discount_percent": 15,
        })
        self.teams["rep"].user_id = self.people["branch"]
        order = self.quote(10)
        self.assertEqual(order.discount_step, "legacy")
        order.with_user(self.people["branch"]).action_approve_discount()
        order.with_user(self.people["branch"]).action_confirm()
        self.assertEqual(order.state, "sale")

    def test_member_without_leadership_cannot_approve(self):
        order = self.quote(10)
        branch = self.teams["branch"]
        leader = new_test_user(self.env, login="qa_leader_only", groups="sales_team.group_sale_salesman_all_leads")
        branch.user_id = leader
        self.assertEqual(order._discount_flow()["candidates"], leader)
        with self.assertRaises(UserError):
            order.with_user(self.people["branch"]).action_approve_discount()
        branch.user_id = False
        self.assertEqual(order._discount_flow()["candidates"], self.people["region"])
        self.assertEqual(order.sudo().activity_ids.user_id, self.people["region"])

    def test_empty_levels_escalate_and_preserve_history(self):
        self.teams["branch"].user_id = False
        self.teams["region"].user_id = self.people["rep"]
        order = self.quote(12)
        self.assertEqual(order.discount_step, "director")
        self.assertEqual(order.sudo().activity_ids.user_id, self.people["director"])
        self.assertEqual(str(order.discount_history).count("Skipped"), 2)
        with self.assertRaises(UserError):
            order.action_approve_discount()
        order.with_user(self.people["director"]).action_approve_discount()
        self.assertEqual(order.discount_decisions[0]["skipped"], ["branch", "region"])
        order.action_confirm()
        self.teams["region"].user_id = self.people["region"]
        order.invalidate_recordset()
        self.assertEqual(str(order.discount_history).count("Skipped"), 2)
        self.assertEqual(order.discount_approval_state, "approved")

    def test_middle_level_empty_and_rejection(self):
        order = self.quote(18)
        order.with_user(self.people["branch"]).action_approve_discount()
        self.teams["region"].user_id = False
        self.assertEqual(order._discount_flow()["step"], "director")
        order.with_user(self.people["director"])._decide_discount("Denied")
        self.assertEqual(order.discount_approval_state, "rejected")
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_no_higher_approver_blocks(self):
        self.teams["director"].user_id = False
        order = self.quote(25)
        self.assertEqual(order.discount_approval_state, "blocked")
        self.assertFalse(order._discount_flow()["candidates"])
        with self.assertRaises(UserError):
            order.action_confirm()
        self.teams["branch"].user_id = False
        self.teams["region"].user_id = False
        order = self.quote(10)
        self.assertEqual(order.discount_approval_state, "blocked")
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_activity_reassignment(self):
        order = self.quote(15)
        replacement = new_test_user(self.env, login="new_manager", groups="sales_team.group_sale_salesman_all_leads")
        self.teams["branch"].user_id = replacement
        self.assertEqual(order.sudo().activity_ids.user_id, replacement)
        with self.assertRaises(UserError):
            order.with_user(self.people["branch"]).action_approve_discount()
        order.with_user(replacement).action_approve_discount()
        self.assertEqual(order.sudo().activity_ids.user_id, self.people["rep"])

    def test_view_and_custom_thresholds(self):
        from lxml import etree
        arch = self.env["sale.order"].with_user(self.people["rep"]).get_view(
            self.env.ref("sale.view_order_form").id, "form")["arch"]
        buttons = etree.fromstring(arch).xpath("//header/button[@name='action_confirm']")
        self.assertEqual(len(buttons), 2)
        self.assertTrue(all("discount_confirm_blocked" in button.get("invisible") for button in buttons))
        self.env["sale.discount.limit"].search([("discount_level", "=", "branch")]).max_discount_percent = 12
        order = self.quote(13)
        order.with_user(self.people["branch"]).action_approve_discount()
        self.assertEqual(order.discount_step, "region")

    def test_direct_import_and_changed_limit(self):
        order = self.quote(15)
        order.with_user(self.people["branch"]).action_approve_discount()
        self.env["sale.discount.limit"].search([("discount_level", "=", "branch")]).max_discount_percent = 14
        self.assertEqual(order.discount_step, "region")
        self.assertEqual(order.sudo().activity_ids.user_id, self.people["region"])
        with self.assertRaises(UserError):
            order.action_confirm()
        with self.assertRaises(UserError):
            order.create({
                **self.extra, "partner_id": self.partner.id, "user_id": self.people["rep"].id,
                "team_id": self.teams["rep"].id, "state": "sale",
                "order_line": [Command.create({"product_id": self.product.id, "price_unit": 100, "discount": 25})],
            })

    def test_cross_branch_approval(self):
        self.env["ir.config_parameter"].sudo().set_param("sales_team.membership_multi", True)
        agency = self.env["crm.team"].create({
            "name": "Shared agency", "discount_level": "rep", "discount_by_salesperson": True,
            "member_ids": [Command.set(self.people["rep"].ids)],
        })
        order = self.quote(25)
        order.team_id = agency
        self.assertEqual(order._discount_flow()["candidates"], self.people["branch"])
        second = self.env["crm.team"].create({
            "name": "Second branch", "discount_level": "rep",
            "member_ids": [Command.set(self.people["rep"].ids)],
        })
        self.assertEqual(order._discount_flow()["state"], "blocked")
        with self.assertRaises(UserError):
            order.action_confirm()
        second.member_ids = [Command.clear()]
        for role in ("branch", "region", "director"):
            order.with_user(self.people[role]).action_approve_discount()
        order.action_confirm()
        self.assertEqual(order.state, "sale")
