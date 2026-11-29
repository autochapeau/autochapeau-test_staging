from odoo import _, fields, models
from odoo.exceptions import UserError, ValidationError


class CategoryBranchAnalyticWizard(models.TransientModel):
    _name = "category.branch.analytic.wizard"
    _description = "Configure Category Branch Analytic Accounts"

    category_id = fields.Many2one("product.category", required=True, readonly=True, ondelete="cascade")
    company_id = fields.Many2one("res.company", required=True, readonly=True, ondelete="cascade")
    line_ids = fields.One2many("category.branch.analytic.wizard.line", "wizard_id", string="Branches")

    def action_apply(self):
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        category = self.category_id
        category._check_branch_analytic_configuration_access()
        company = self.company_id
        if company != self.env.company:
            raise UserError(_("Switch to the configuration company before saving these accounts."))

        changed = self.line_ids.filtered(lambda line: line.account_id != line.original_account_id)
        if changed:
            branches = changed.branch_id.filtered_domain(category._sales_analytic_branch_domain(company))
            if len(branches) != len(changed):
                raise ValidationError(_("Each changed line must refer to a different active branch of this company."))

            mappings = self.env["product.category.branch.analytic"].sudo()
            current = {
                row.branch_id.id: row
                for row in mappings.search([
                    ("category_id", "=", category.id),
                    ("company_id", "=", company.id),
                    ("branch_id", "in", branches.ids),
                ])
            }
            for line in changed:
                row = current.get(line.branch_id.id, mappings)
                if row.account_id != line.original_account_id:
                    raise UserError(_("The account for %s was changed. Reopen the branch list and try again.", line.branch_id.display_name))
                if not line.account_id:
                    row.unlink()
                elif row:
                    row.account_id = line.account_id
                else:
                    mappings.create({
                        "category_id": category.id,
                        "company_id": company.id,
                        "branch_id": line.branch_id.id,
                        "account_id": line.account_id.id,
                    })

        return {"type": "ir.actions.act_window_close"}


class CategoryBranchAnalyticWizardLine(models.TransientModel):
    _name = "category.branch.analytic.wizard.line"
    _description = "Category Branch Analytic Account Selection"

    wizard_id = fields.Many2one("category.branch.analytic.wizard", required=True, ondelete="cascade")
    branch_id = fields.Many2one("hr.department", string="Branch", required=True, readonly=True, ondelete="cascade")
    account_id = fields.Many2one("account.analytic.account", string="Analytic Account", ondelete="set null")
    original_account_id = fields.Many2one("account.analytic.account", readonly=True, ondelete="set null")
