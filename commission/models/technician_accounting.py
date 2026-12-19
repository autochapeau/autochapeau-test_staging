from odoo import _, fields, models
from odoo.exceptions import ValidationError


ACCOUNT_MANAGER = "account.group_account_manager"


class Company(models.Model):
    _inherit = "res.company"

    technician_accrual_enabled = fields.Boolean(
        string="Accrue technician commissions on settlement", groups=ACCOUNT_MANAGER
    )
    technician_journal_id = fields.Many2one(
        "account.journal", string="Technician commission journal", groups=ACCOUNT_MANAGER,
        check_company=True,
    )
    technician_expense_id = fields.Many2one(
        "account.account", string="Technician commission expense (Debit)",
        groups=ACCOUNT_MANAGER, check_company=True,
    )
    technician_payable_id = fields.Many2one(
        "account.account", string="Technician commission payable (Credit)",
        groups=ACCOUNT_MANAGER, check_company=True,
    )

    def _check_technician_accounts(self):
        self.ensure_one()
        journal = self.technician_journal_id
        expense = self.technician_expense_id
        payable = self.technician_payable_id
        if not journal or not expense or not payable:
            raise ValidationError(_("Set the technician journal, expense and payable accounts."))
        if journal.type != "general" or not journal.active:
            raise ValidationError(_("Select an active miscellaneous journal."))
        for item in (journal, expense, payable):
            if item.company_id != self or (item.currency_id and item.currency_id != self.currency_id):
                raise ValidationError(_("Use the settlement company and its currency for all three selections."))
        if expense.deprecated or expense.account_type not in ("expense", "expense_direct_cost"):
            raise ValidationError(_("Select an active technician expense account."))
        if payable.deprecated or payable.account_type not in ("liability_current", "liability_payable"):
            raise ValidationError(_("Select an active current liability or payable account."))


class Settings(models.TransientModel):
    _inherit = "res.config.settings"

    technician_accrual_enabled = fields.Boolean(
        related="company_id.technician_accrual_enabled", readonly=False, groups=ACCOUNT_MANAGER,
    )
    technician_journal_id = fields.Many2one(
        related="company_id.technician_journal_id", readonly=False, groups=ACCOUNT_MANAGER,
    )
    technician_expense_id = fields.Many2one(
        related="company_id.technician_expense_id", readonly=False, groups=ACCOUNT_MANAGER,
    )
    technician_payable_id = fields.Many2one(
        related="company_id.technician_payable_id", readonly=False, groups=ACCOUNT_MANAGER,
    )

    def set_values(self):
        super().set_values()
        if (self.env.su or self.env.user.has_group(ACCOUNT_MANAGER)) and self.technician_accrual_enabled:
            self.company_id._check_technician_accounts()
