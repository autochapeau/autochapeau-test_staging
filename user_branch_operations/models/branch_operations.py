from odoo import api, fields, models


class ResUsers(models.Model):
    _inherit = "res.users"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branch",
        domain="[('department_type', '=', 'branche')]",
        help="Default branch used when this user creates operational records.",
    )


class SaleOrder(models.Model):
    _inherit = "sale.order"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branche",
        domain="[('department_type', '=', 'branche')]",
        default=lambda self: self.env.user.branch_id,
        help="Branch related to the order.",
    )

    @api.onchange("user_id")
    def _onchange_salesperson_branch(self):
        branch = self.user_id.sudo().branch_id
        if branch and (not branch.company_id or branch.company_id == self.company_id):
            self.branch_id = branch

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for values in vals_list:
            values = dict(values)
            if "branch_id" not in values and values.get("user_id"):
                user = self.env["res.users"].browse(values["user_id"])
                branch = user.sudo().branch_id
                company = self.env["res.company"].browse(values.get("company_id")) or self.env.company
                if branch and (not branch.company_id or branch.company_id == company):
                    values["branch_id"] = branch.id
            prepared.append(values)
        return super().create(prepared)

    def _prepare_invoice(self):
        values = super()._prepare_invoice()
        values["branch_id"] = self.branch_id.id
        return values


class CarAppointment(models.Model):
    _inherit = "car.appointment"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branche",
        domain="[('department_type', '=', 'branche')]",
        default=lambda self: self.env.user.branch_id,
        help="Branch linked to this appointment.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("branch_id") and self.env.user.branch_id:
                vals["branch_id"] = self.env.user.branch_id.id
        return super().create(vals_list)


class AccountMove(models.Model):
    _inherit = "account.move"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branch",
        domain="[('department_type', '=', 'branche')]",
        default=lambda self: self.env.user.branch_id,
        help="Branch responsible for this journal entry or invoice.",
    )


class SaleOrderPayment(models.Model):
    _inherit = "sale.order.payment"

    branch_id = fields.Many2one(
        "hr.department",
        related="sale_order_id.branch_id",
        string="Branch",
        store=True,
        index=True,
    )

    def _create_advance_payment(self):
        self.ensure_one()
        payment_record = self.with_context(default_branch_id=self.branch_id.id)
        return super(SaleOrderPayment, payment_record)._create_advance_payment()
