from odoo import _, Command, api, fields, models
from odoo.exceptions import AccessError, ValidationError


def _sales_analytic_domain(model):
    return [("active", "=", True), ("company_id", "in", [False, model.env.company.id])]


def _remove_analytic_accounts(distribution, accounts):
    excluded_ids = {str(account.id) for account in accounts}
    result = {}
    for key, percent in distribution.items():
        remaining = ",".join(ident for ident in key.split(",") if ident not in excluded_ids)
        if remaining:
            result[remaining] = result.get(remaining, 0) + percent
    return result


class ProductCategory(models.Model):
    _inherit = "product.category"

    sales_analytic_account_id = fields.Many2one(
        "account.analytic.account", string="Sales Analytic Account", company_dependent=True,
        domain=_sales_analytic_domain, groups="analytic.group_analytic_accounting",
        help="Default category account when the order has no branch-specific category account.",
    )
    branch_sales_analytic_ids = fields.One2many(
        "product.category.branch.analytic", "category_id", string="Branch Accounts",
        groups="analytic.group_analytic_accounting",
    )

    def _check_branch_analytic_configuration_access(self):
        if not self.env.user.has_group("analytic.group_analytic_accounting") and not self.env.su:
            raise AccessError(_("You need Analytic Accounting access to configure branch accounts."))
        self.check_access_rights("write")
        self.check_access_rule("write")

    @api.model
    def _sales_analytic_branch_domain(self, company):
        return [("department_type", "=", "branche"), ("active", "=", True),
                ("company_id", "in", [False, company.id])]

    def action_configure_branch_analytics(self):
        self.ensure_one()
        self._check_branch_analytic_configuration_access()
        company = self.env.company
        branches = self.env["hr.department"].search(self._sales_analytic_branch_domain(company), order="name, id")
        accounts = {
            row.branch_id.id: row.account_id.id
            for row in self.branch_sales_analytic_ids.filtered(lambda row: row.company_id == company)
        }
        wizard = self.env["category.branch.analytic.wizard"].create({
            "category_id": self.id,
            "company_id": company.id,
            "line_ids": [
                Command.create({
                    "branch_id": branch.id,
                    "account_id": accounts.get(branch.id),
                    "original_account_id": accounts.get(branch.id),
                })
                for branch in branches
            ],
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Branch Analytic Accounts"),
            "res_model": wizard._name,
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
            "context": {"dialog_size": "large"},
        }


class ProductCategoryBranchAnalytic(models.Model):
    _name = "product.category.branch.analytic"
    _description = "Product Category Branch Analytic Account"
    _order = "company_id, branch_id"
    _rec_name = "branch_id"

    category_id = fields.Many2one("product.category", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one("res.company", required=True, ondelete="cascade", index=True)
    branch_id = fields.Many2one("hr.department", string="Branch", required=True, ondelete="cascade")
    account_id = fields.Many2one("account.analytic.account", string="Analytic Account", required=True, ondelete="cascade")

    _sql_constraints = [
        ("unique_category_company_branch", "unique(category_id, company_id, branch_id)",
         "Each branch can have one analytic account per product category and company."),
    ]

    @api.constrains("branch_id", "company_id", "account_id")
    def _check_company_accounts(self):
        for row in self:
            if not row.branch_id.filtered_domain(row.category_id._sales_analytic_branch_domain(row.company_id)):
                raise ValidationError(_("Select an active branch from the configuration company."))
            if not row.account_id.filtered_domain(_sales_analytic_domain(row.with_company(row.company_id))):
                raise ValidationError(_("Select an active analytic account from the configuration company."))


class ResUsers(models.Model):
    _inherit = "res.users"

    sales_analytic_account_id = fields.Many2one(
        "account.analytic.account", string="Sales Analytic Account", company_dependent=True,
        domain=_sales_analytic_domain, groups="base.group_system",
        help="Account used when neither the branch nor the product category has a configured account.",
    )


class SalesTeam(models.Model):
    _inherit = "crm.team"

    sales_analytic_account_id = fields.Many2one(
        "account.analytic.account", string="Sales Analytic Account", check_company=True,
        domain="[('company_id', 'in', [False, company_id]), ('active', '=', True)]",
    )

    def _merge_team_analytic_distribution(self, distribution, company, previous_auto=False, preferred_account=False):
        if self:
            self.ensure_one()
        result = dict(distribution or {})
        account = preferred_account or self.sales_analytic_account_id
        if account and (not account.active or (account.company_id and account.company_id != company)):
            raise ValidationError(_("The sales team's analytic account must be active and belong to the order's company."))
        accounts = self.env["account.analytic.account"].sudo().browse([
            int(ident) for key in result for ident in key.split(",") if ident
        ]).exists()
        # Replace a previously generated default only if the entire old plan is
        # still the untouched, 100% default. User allocations remain protected.
        if previous_auto:
            old_plan_accounts = accounts.filtered(lambda a: a.root_plan_id == previous_auto.root_plan_id)
            old_percent = sum(percent for key, percent in result.items() if str(previous_auto.id) in key.split(","))
            if old_plan_accounts == previous_auto and old_percent == 100:
                result = _remove_analytic_accounts(result, previous_auto)
                accounts -= previous_auto
        if not account:
            return result, False
        plan_accounts = accounts.filtered(lambda a: a.root_plan_id == account.root_plan_id)
        if preferred_account:
            result = _remove_analytic_accounts(result, plan_accounts)
        elif plan_accounts:
            return result, False
        result[str(account.id)] = 100.0
        return result, True


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    sales_team_analytic_account_id = fields.Many2one(
        "account.analytic.account", readonly=True, copy=False,
    )
    sales_category_user_analytic_account_id = fields.Many2one(
        "account.analytic.account", readonly=True, copy=False,
    )

    def _get_category_or_user_analytic_account(self, branch_accounts):
        self.ensure_one()
        company = self.company_id or self.env.company
        line = self.sudo().with_company(company)
        domain = _sales_analytic_domain(line)
        category = line.product_id.categ_id
        branch = line.order_id.branch_id
        branch_account = branch_accounts.get((category.id, company.id, branch.id))
        return (
            (branch_account and branch_account.filtered_domain(domain))
            or category.sales_analytic_account_id.filtered_domain(domain)
            or line.order_id.user_id.sales_analytic_account_id.filtered_domain(domain)
        )

    @api.depends("order_id.partner_id", "product_id", "order_id.user_id", "order_id.company_id", "order_id.branch_id", "order_id.team_id",
                 "order_id.team_id.sales_analytic_account_id")
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        lines = self.filtered(lambda item: not item.display_type)
        branch_accounts = {
            (row.category_id.id, row.company_id.id, row.branch_id.id): row.account_id
            for row in self.env["product.category.branch.analytic"].sudo().search([
                ("category_id", "in", lines.product_id.categ_id.ids),
                ("company_id", "in", (lines.company_id | self.env.company).ids),
                ("branch_id", "in", lines.order_id.branch_id.ids),
            ])
        }
        for line in lines:
            preferred = line._get_category_or_user_analytic_account(branch_accounts) if line.product_id else False
            distribution, generated = line.order_id.team_id._merge_team_analytic_distribution(
                line.analytic_distribution, line.company_id or line.env.company,
                line.sales_category_user_analytic_account_id or line.sales_team_analytic_account_id,
                preferred_account=preferred,
            )
            line.analytic_distribution = distribution
            line.sales_category_user_analytic_account_id = preferred if generated else False
            line.sales_team_analytic_account_id = (
                line.order_id.team_id.sales_analytic_account_id if generated and not preferred else False
            )

    def _set_analytic_distribution(self, inv_line_vals, **optional_values):
        preferred = self.sudo().sales_category_user_analytic_account_id
        order_account = self.sudo().order_id.analytic_account_id
        if preferred and order_account and preferred.root_plan_id == order_account.root_plan_id:
            # The order-level account may otherwise add another 100% to the selected plan.
            if self.analytic_distribution and not self.display_type:
                inv_line_vals["analytic_distribution"] = dict(self.analytic_distribution)
            return
        return super()._set_analytic_distribution(inv_line_vals, **optional_values)


class SaleOrder(models.Model):
    _inherit = "sale.order"

    def action_prepare_team_analytic_backfill(self):
        if not self.env.su and not self.env.user.has_group("sales_team.group_sale_manager"):
            raise AccessError(_("Only sales managers can update historical sales analytics."))
        self.check_access_rights("write")
        self.check_access_rule("write")
        wizard = self.env["team.analytic.backfill"].create({"sale_order_ids": [(6, 0, self.ids)]})
        return wizard._open_preview()


class AccountMove(models.Model):
    _inherit = "account.move"

    def action_prepare_team_analytic_backfill(self):
        if not self.env.su and not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Only accounting managers can update historical invoice analytics."))
        self.check_access_rights("write")
        self.check_access_rule("write")
        wizard = self.env["team.analytic.backfill"].create({"move_ids": [(6, 0, self.ids)]})
        return wizard._open_preview()
