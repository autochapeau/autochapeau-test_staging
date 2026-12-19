from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, Command, fields, models
from odoo.exceptions import UserError


class TechniciansCommissionSettlement(models.Model):
    _name = "technicians.commission.settlement"
    _description = "Technicians Commissions Settlement"
    _inherit = ["mail.thread", "mail.activity.mixin"]

    name = fields.Char(compute="_compute_name", store=True)
    move_id = fields.Many2one(
        "account.move", string="Journal Entry", readonly=True, copy=False, ondelete="restrict",
    )
    total = fields.Float(compute="_compute_total", readonly=True, store=True)
    date_from = fields.Date(string="From", required=True)
    date_to = fields.Date(string="To", required=True)
    line_ids = fields.One2many(
        comodel_name="technicians.commission.settlement.line",
        inverse_name="settlement_id",
        string="Settlement lines",
        readonly=True,
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("settled", "Settled"),
            ("cancel", "Canceled"),
        ],
        readonly=True,
        required=True,
        default="draft", copy=False,
    )
    currency_id = fields.Many2one(
        comodel_name="res.currency",
        readonly=True,
        default=lambda self: self._default_currency_id(),
        required=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self._default_company_id(),
        required=True,
    )

    def _default_currency_id(self):
        return self.env.company.currency_id.id

    def _default_company_id(self):
        return self.env.company.id

    @api.depends("date_from", "date_to")
    def _compute_name(self):
        for settlement in self:
            settlement.name = f"{settlement.date_from}-{settlement.date_to}"

    @api.depends("line_ids", "line_ids.amount")
    def _compute_total(self):
        for record in self:
            record.total = sum(record.mapped("line_ids.amount"))

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if any(record.move_id or record.state != "draft" for record in records):
            raise UserError(_("Create technician settlements in draft and use Settle to finalize them."))
        return records

    def write(self, vals):
        if "move_id" in vals or vals.get("state") == "settled":
            raise UserError(_("Use Settle to finalize technician commissions."))
        if {"state", "date_from", "date_to", "company_id", "currency_id", "line_ids"} & vals.keys():
            if any(record.move_id for record in self):
                raise UserError(_("A booked technician settlement cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_booked(self):
        if any(record.move_id for record in self):
            raise UserError(_("A booked technician settlement cannot be deleted."))

    def action_cancel(self):
        self.write({"state": "cancel"})

    def action_settle(self):
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        self.env.cr.execute("SELECT id FROM technicians_commission_settlement WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        self.generate_commission_lines()
        values = {"state": "settled"}
        if self.company_id.sudo().technician_accrual_enabled:
            values["move_id"] = self._post_technician_commissions().id
        super().write(values)

    def _post_technician_commissions(self):
        company = self.company_id.sudo()
        company._check_technician_accounts()
        currency = company.currency_id
        if self.currency_id != currency:
            raise UserError(_("Settle technician commissions in the company currency."))
        if self.search_count([
            ("company_id", "=", company.id), ("id", "!=", self.id), ("move_id", "!=", False),
            ("date_from", "<=", self.date_to), ("date_to", ">=", self.date_from),
        ]):
            raise UserError(_("A booked technician settlement already covers part of this period."))
        lines = []
        for line in self.line_ids:
            amount = currency.round(line.amount)
            if not amount:
                continue
            if amount < 0:
                raise UserError(_("Technician commissions cannot be negative."))
            partner = line.employee_id.work_contact_id
            if not partner and company.technician_payable_id.account_type == "liability_payable":
                raise UserError(_("Set a work contact for %s before booking.", line.employee_id.name))
            details = {"name": _("Technician commission - %s", line.employee_id.name),
                       "partner_id": partner.id}
            lines.extend([
                Command.create(dict(details, account_id=company.technician_expense_id.id, debit=amount)),
                Command.create(dict(details, account_id=company.technician_payable_id.id,
                                    credit=amount, date_maturity=self.date_to)),
            ])
        if not lines:
            return self.env["account.move"]
        # Posting uses the settling user's accounting permissions.
        move = self.env["account.move"].with_company(self.company_id).create({
            "move_type": "entry", "date": self.date_to,
            "journal_id": company.technician_journal_id.id,
            "ref": _("Technician commissions %s (#%s)", self.name, self.id),
            "line_ids": lines,
        })
        move.action_post()
        return move

    def generate_commission_lines(self):
        self.ensure_one()
        if self.state != "draft" or self.move_id:
            raise UserError(_("Only draft settlements can be calculated."))
        if self.company_id not in self.env.companies or self.date_from > self.date_to:
            raise UserError(_("Select an allowed company and a valid date range."))
        tz = pytz.timezone(self.company_id.resource_calendar_id.tz or "UTC")

        def midnight(day):
            return tz.localize(datetime.combine(day, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)

        services = self.env["car.workorder.service"].search(
            [("date_end", ">=", midnight(self.date_from)),
             ("date_end", "<", midnight(self.date_to + timedelta(days=1))),
             ("workorder_id.company_id", "=", self.company_id.id),
             ("workorder_id.state", "=", "done")]
        )
        amounts_by_emp = {}
        rounding = self.currency_id.round
        accrue = self.company_id.sudo().technician_accrual_enabled
        for service in services:
            commission_amount = service.product_id.technicians_commission_amount
            # Use staff assigned on the service (prefilled from workcenter, can be adjusted).
            employees = service.staff_ids
            employees_count = len(employees)
            if not employees_count:
                continue
            if accrue and commission_amount < 0:
                raise UserError(_("Technician commissions cannot be negative."))
            share = commission_amount / employees_count
            for index, employee in enumerate(employees.sorted("id")):
                # Round cumulative shares so each service is allocated down to the last cent.
                amount = rounding(share * (index + 1)) - rounding(share * index) if accrue else share
                if employee.id in amounts_by_emp:
                    amounts_by_emp[employee.id]["amount"] += amount
                    amounts_by_emp[employee.id]["service_ids"].append(service.product_id.id)
                else:
                    amounts_by_emp[employee.id] = {
                        "amount": amount,
                        "service_ids": [service.product_id.id],
                    }
        lines = [(5, 0, 0)]
        for employee_id, values in amounts_by_emp.items():
            lines.append(
                (
                    0,
                    0,
                    {
                        "employee_id": employee_id,
                        "service_ids": [(6, 0, values["service_ids"])],
                        "amount": rounding(values["amount"]) if accrue else values["amount"],
                    },
                )
            )
        self.line_ids = lines


class TechniciansSettlementLine(models.Model):
    _name = "technicians.commission.settlement.line"
    _description = "Line of a technician commission settlement"

    def _check_unbooked(self):
        if any(self.mapped("settlement_id.move_id")):
            raise UserError(_("Booked technician commission lines cannot be changed."))

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines._check_unbooked()
        return lines

    def write(self, vals):
        self._check_unbooked()
        result = super().write(vals)
        if "settlement_id" in vals:
            self._check_unbooked()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_except_booked(self):
        self._check_unbooked()

    settlement_id = fields.Many2one(
        "technicians.commission.settlement",
        readonly=True,
        ondelete="cascade",
        required=True,
    )

    employee_id = fields.Many2one("hr.employee", readonly=True)
    service_ids = fields.Many2many("product.product", string="Services", readonly=True)
    amount = fields.Monetary(readonly=True)
    currency_id = fields.Many2one(
        related="settlement_id.currency_id",
        comodel_name="res.currency",
        store=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        related="settlement_id.company_id",
        store=True,
    )
