from odoo import Command
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install", "sales_analytic_priority")
class TestSalesAnalyticPriority(TransactionCase):
    def test_category_precedes_salesperson_and_invoice_preserves_selection(self):
        company = self.env.company
        plan = self.env["account.analytic.plan"].create({"name": "Sales priority test"})
        accounts = self.env["account.analytic.account"].create([
            {"name": name, "plan_id": plan.id, "company_id": company.id}
            for name in ("Category", "Salesperson", "Team", "Order", "First branch", "Second branch")
        ])
        category_account, user_account, team_account, order_account, first_account, second_account = accounts
        other_plan = self.env["account.analytic.plan"].create({"name": "Independent allocation test"})
        other_account = self.env["account.analytic.account"].create({
            "name": "Independent allocation", "plan_id": other_plan.id, "company_id": company.id,
        })
        category = self.env["product.category"].create({
            "name": "Configured sales category", "sales_analytic_account_id": category_account.id,
        })
        unconfigured_category = self.env["product.category"].create({"name": "Unconfigured sales category"})
        configured, unconfigured = self.env["product.product"].create([
            {"name": item.name, "categ_id": item.id, "detailed_type": "service"}
            for item in (category, unconfigured_category)
        ])
        self.env["account.analytic.distribution.model"].create({
            "product_id": configured.id, "company_id": company.id,
            "analytic_distribution": {f"{order_account.id},{other_account.id}": 100},
        })
        self.env["account.analytic.distribution.model"].create({
            "product_id": unconfigured.id, "company_id": company.id,
            "analytic_distribution": {str(other_account.id): 100},
        })
        salesperson = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Analytic sales user", "login": "test_sales_analytic_priority",
            "groups_id": [Command.link(self.env.ref("sales_team.group_sale_salesman").id)],
            "sales_analytic_account_id": user_account.id,
        })
        team = self.env["crm.team"].create({
            "name": "Analytic sales team", "company_id": company.id, "sales_analytic_account_id": team_account.id,
        })
        customer = self.env["res.partner"].create({"name": "Analytic priority customer"})
        vehicle_brand = self.env["fleet.vehicle.model.brand"].create({"name": "Analytic priority brand"})
        vehicle_model = self.env["fleet.vehicle.model"].create({
            "name": "Analytic priority model", "brand_id": vehicle_brand.id,
        })
        vehicle = self.env["fleet.vehicle"].create({
            "vin_sn": "QAANALYTIC261129", "model_id": vehicle_model.id, "partner_id": customer.id,
        })
        order = self.env["sale.order"].create({
            "partner_id": customer.id, "vehicle_id": vehicle.id, "order_type": "intern",
            "user_id": salesperson.id, "team_id": team.id, "analytic_account_id": order_account.id,
            "order_line": [Command.create({"product_id": product.id}) for product in (configured, unconfigured)],
        })
        category_line, user_line = order.order_line.sorted("id")
        expected = {str(category_account.id): 100, str(other_account.id): 100}
        self.assertEqual(category_line.analytic_distribution, expected)
        self.assertEqual(category_line._prepare_invoice_line()["analytic_distribution"], expected)
        user_distribution = {str(user_account.id): 100, str(other_account.id): 100}
        self.assertEqual(user_line.analytic_distribution, user_distribution)
        self.assertEqual(user_line._prepare_invoice_line()["analytic_distribution"], user_distribution)

        order.write({"user_id": False, "team_id": team.id})
        self.assertEqual(category_line.analytic_distribution, expected)
        self.assertEqual(user_line.analytic_distribution, {str(team_account.id): 100, str(other_account.id): 100})
        user_line.product_id = configured
        self.assertEqual(user_line.analytic_distribution, expected)

        invoice = self.env["account.move"].create({
            **order._prepare_invoice(),
            "invoice_line_ids": [Command.create(category_line._prepare_invoice_line(quantity=1))],
        })
        self.assertEqual(invoice.invoice_line_ids.analytic_distribution, expected)

        first, second, unconfigured_branch = self.env["hr.department"].create([
            {"name": name, "department_type": "branche", "company_id": company.id}
            for name in ("First analytic branch", "Second analytic branch", "Unconfigured analytic branch")
        ])
        action = category.action_configure_branch_analytics()
        wizard = self.env[action["res_model"]].browse(action["res_id"])
        self.assertIn(first, wizard.line_ids.branch_id)
        self.assertIn(second, wizard.line_ids.branch_id)
        self.assertIn(unconfigured_branch, wizard.line_ids.branch_id)
        wizard_branches = list(wizard.line_ids.mapped("branch_id"))
        with Form(wizard, view="partner_management.category_branch_analytic_wizard_form") as form:
            for branch, account in ((first, first_account), (second, second_account)):
                with form.line_ids.edit(wizard_branches.index(branch)) as row:
                    row.account_id = account
        wizard.action_apply()
        self.assertEqual(len(category.branch_sales_analytic_ids), 2)

        order.write({"user_id": salesperson.id, "branch_id": first.id})
        first_distribution = {str(first_account.id): 100, str(other_account.id): 100}
        self.assertEqual(category_line.analytic_distribution, first_distribution)
        self.assertEqual(category_line._prepare_invoice_line()["analytic_distribution"], first_distribution)
        branch_invoice = self.env["account.move"].create({
            **order._prepare_invoice(),
            "invoice_line_ids": [Command.create(category_line._prepare_invoice_line(quantity=1))],
        })
        self.assertEqual(branch_invoice.invoice_line_ids.analytic_distribution, first_distribution)
        order.branch_id = second
        self.assertEqual(category_line.analytic_distribution, {str(second_account.id): 100, str(other_account.id): 100})
        order.branch_id = unconfigured_branch
        self.assertEqual(category_line.analytic_distribution, expected)

        user_line.product_id = unconfigured
        self.assertEqual(user_line.analytic_distribution, user_distribution)
        fallback_invoice = self.env["account.move"].create({
            **order._prepare_invoice(),
            "invoice_line_ids": [
                Command.create(category_line._prepare_invoice_line(quantity=1)),
                Command.create(user_line._prepare_invoice_line(quantity=1)),
            ],
        })
        invoice_distribution = {
            line.product_id: line.analytic_distribution for line in fallback_invoice.invoice_line_ids
        }
        self.assertEqual(invoice_distribution[configured], expected)
        self.assertEqual(invoice_distribution[unconfigured], user_distribution)

        action = category.action_configure_branch_analytics()
        wizard = self.env[action["res_model"]].browse(action["res_id"])
        first_line = wizard.line_ids.filtered(lambda row: row.branch_id == first)
        self.assertEqual(first_line.account_id, first_account)
        first_line.account_id = False
        wizard.action_apply()
        self.assertEqual(category.branch_sales_analytic_ids.branch_id, second)
        order.branch_id = first
        self.assertEqual(category_line.analytic_distribution, expected)
