from datetime import datetime, time, timedelta

from odoo import _, api, fields, models, tools
from odoo.exceptions import AccessError, UserError


_LIMIT_FIELDS = {
    "commission_discount_limit", "commission_discount_limit_saved", "commission_discount_target_amount",
    "commission_discount_full_amount", "commission_discount_excess_amount", "commission_discount_target_mode",
    "commission_discount_reviewed_by", "commission_discount_reviewed_at",
}


class SaleOrder(models.Model):
    _inherit = "sale.order"

    commission_company_currency_id = fields.Many2one(related="company_id.currency_id")
    commission_discount_limit = fields.Float(
        string="Approved salesperson discount limit (%)", readonly=True, copy=False,
    )
    commission_discount_limit_saved = fields.Boolean(readonly=True, copy=False)
    commission_discount_target_amount = fields.Monetary(
        string="Discount Added to Target", currency_field="commission_company_currency_id",
        compute="_compute_discount_target_amount", store=True, compute_sudo=True,
    )

    commission_discount_full_amount = fields.Monetary(
        string="Full Discount", currency_field="commission_company_currency_id",
        compute="_compute_discount_target_amount", store=True, compute_sudo=True,
    )
    commission_discount_excess_amount = fields.Monetary(
        string="Excess Discount", currency_field="commission_company_currency_id",
        compute="_compute_discount_target_amount", store=True, compute_sudo=True,
    )
    commission_discount_target_mode = fields.Selection(
        [("full", "Full Discount"), ("excess", "Excess Only")], readonly=True, copy=False,
    )
    commission_discount_reviewed_by = fields.Many2one("res.users", readonly=True, copy=False)
    commission_discount_reviewed_at = fields.Datetime(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        review_defaults = any(f"default_{name}" in self.env.context for name in _LIMIT_FIELDS)
        if not self.env.su and (review_defaults or any(_LIMIT_FIELDS.intersection(vals) for vals in vals_list)):
            raise AccessError(_("The salesperson discount limit is captured by discount approval."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and _LIMIT_FIELDS.intersection(vals):
            raise AccessError(_("The salesperson discount limit is captured by discount approval."))
        result = super().write(vals)
        if vals.get("discount_approved") is False:
            self.sudo().write({
                "commission_discount_limit_saved": False,
                "commission_discount_target_mode": False,
                "commission_discount_reviewed_by": False,
                "commission_discount_reviewed_at": False,
            })
        return result

    def action_approve_discount(self):
        result = super().action_approve_discount()
        for order in self:
            limit = order.user_id.with_company(order.company_id)._get_max_sale_discount_percent()
            order.sudo().write({
                "commission_discount_limit": limit,
                "commission_discount_limit_saved": True,
            })
        return result

    @api.depends(
        "discount_approved", "commission_discount_limit", "commission_discount_limit_saved",
        "state", "date_order", "currency_id", "company_id", "commission_discount_target_mode",
        "order_line.price_unit", "order_line.product_uom_qty", "order_line.discount",
        "order_line.tax_id", "order_line.price_subtotal", "order_line.display_type", "order_line.product_id",
        "order_line.is_downpayment",
    )
    def _compute_discount_target_amount(self):
        for order in self:
            order.commission_discount_target_amount = 0
            order.commission_discount_full_amount = 0
            order.commission_discount_excess_amount = 0
            if not (order.discount_approved and order.commission_discount_limit_saved):
                continue
            lines = order.order_line.filtered(
                lambda line: not line._sale_discount_limit_skip() and not line.is_downpayment
            )
            products = lines.filtered(
                lambda line: not line._sale_discount_limit_is_amount_line()
                and line.price_unit > 0 and line.product_uom_qty > 0
            )
            bases = {
                line.id: line.tax_id.compute_all(
                    line.price_unit, currency=order.currency_id,
                    quantity=line.product_uom_qty, product=line.product_id,
                    partner=order.partner_shipping_id,
                )["total_excluded"]
                for line in products
            }
            base_total = sum(bases.values())
            extra_lines = lines.filtered(lambda line: line._sale_discount_limit_is_amount_line())
            amount_discount = -sum(extra_lines.mapped("price_subtotal"))
            full = surcharge = 0
            for line in products:
                base = bases[line.id]
                allocated = max(0, amount_discount) * base / base_total if base_total else 0
                discount_amount = max(0, base * line.discount / 100 + allocated)
                full += discount_amount
                surcharge += max(0, discount_amount - base * order.commission_discount_limit / 100)
            day = fields.Date.to_date(order.date_order) or fields.Date.context_today(order)
            order.commission_discount_full_amount = order.currency_id._convert(
                full, order.company_id.currency_id, order.company_id, day,
            )
            order.commission_discount_excess_amount = order.currency_id._convert(
                surcharge, order.company_id.currency_id, order.company_id, day,
            )
            if order.state in ("sale", "done") and order.commission_discount_target_mode:
                order.commission_discount_target_amount = (
                    order.commission_discount_full_amount if order.commission_discount_target_mode == "full"
                    else order.commission_discount_excess_amount
                )


class Entry(models.Model):
    _inherit = "sales.commission.entry"

    @api.model
    def _discount_target_orders(self, start, end, company, user=False, teams=False):
        # Every sudo read is restricted to commission scope before fetching orders.
        domain = [
            ("company_id", "=", company.id), ("state", "in", ("sale", "done")),
            ("commission_discount_target_amount", ">", 0),
            ("date_order", ">=", datetime.combine(start, time.min)),
            ("date_order", "<", datetime.combine(end + timedelta(days=1), time.min)),
        ]
        if not self.env.su and not user and not self.env.user.has_group("sales_region_commission.group_admin"):
            domain += ["|", ("user_id", "=", self.env.uid),
                       ("team_id", "in", self.env.user.commission_visible_team_ids())]
        if user:
            domain.append(("user_id", "=", user.id))
        if teams is not False:
            domain.append(("team_id", "in", teams.ids))
        return self.env["sale.order"].sudo().search(domain, order="date_order, id")


class MemberTarget(models.Model):
    _inherit = "sales.commission.target.member"

    discount_target_increase = fields.Monetary(compute="_compute_effective_amount")
    effective_amount = fields.Monetary(string="Target after discount increases", compute="_compute_effective_amount")

    @api.depends(
        "amount", "target_id.month", "target_id.date_end", "team_id", "company_id",
        "user_id.commission_discount_order_ids.commission_discount_target_amount",
        "user_id.commission_discount_order_ids.date_order",
        "user_id.commission_discount_order_ids.team_id",
    )
    def _compute_effective_amount(self):
        for share in self:
            if not (share.user_id and share.team_id and share.company_id
                    and share.target_id.month and share.target_id.date_end):
                share.discount_target_increase = 0
                share.effective_amount = share.amount
                continue
            orders = self.env["sales.commission.entry"]._discount_target_orders(
                share.target_id.month, share.target_id.date_end, share.company_id,
                user=share.user_id, teams=share.team_id,
            )
            share.discount_target_increase = sum(orders.mapped("commission_discount_target_amount"))
            share.effective_amount = share.amount + share.discount_target_increase


class Users(models.Model):
    _inherit = "res.users"

    commission_discount_order_ids = fields.One2many("sale.order", "user_id")


class Target(models.Model):
    _inherit = "sales.commission.target"

    discount_target_increase = fields.Monetary(compute="_compute_discount_adjusted_target", compute_sudo=True)
    effective_amount = fields.Monetary(
        string="Total Target after Discount Increases", compute="_compute_discount_adjusted_target", compute_sudo=True,
    )

    @api.depends("amount", "member_target_ids.discount_target_increase")
    def _compute_discount_adjusted_target(self):
        for target in self:
            target.discount_target_increase = sum(target.member_target_ids.mapped("discount_target_increase"))
            target.effective_amount = target.amount + target.discount_target_increase


class DiscountReview(models.Model):
    _name = "sales.commission.discount.review"
    _description = "Review discounts above the salesperson limit"
    _auto = False
    _order = "date_order desc, id desc"

    order_id = fields.Many2one("sale.order", string="Sales Order", readonly=True)
    user_id = fields.Many2one("res.users", string="Salesperson", readonly=True)
    team_id = fields.Many2one("crm.team", readonly=True)
    company_id = fields.Many2one("res.company", readonly=True)
    currency_id = fields.Many2one("res.currency", readonly=True)
    date_order = fields.Datetime(string="Confirmed On", readonly=True)
    order_state = fields.Selection([("sale", "Sales Order"), ("done", "Locked"), ("cancel", "Cancelled")], readonly=True)
    allowed_discount = fields.Float(string="Allowed Discount %", readonly=True, digits=(16, 2))
    approved_discount = fields.Float(string="Approved Discount %", readonly=True, digits=(16, 2))
    full_amount = fields.Monetary(string="Full Discount", readonly=True)
    excess_amount = fields.Monetary(string="Excess Discount", readonly=True)
    applied_amount = fields.Monetary(string="Added to Target", readonly=True)
    mode = fields.Selection([("full", "Full Discount"), ("excess", "Excess Only")], string="Decision", readonly=True)
    approved_by = fields.Many2one("res.users", string="Approved By", readonly=True)
    reviewed_by = fields.Many2one("res.users", readonly=True)
    reviewed_at = fields.Datetime(readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute("""
            CREATE VIEW sales_commission_discount_review AS
            SELECT so.id, so.id AS order_id, so.user_id, so.team_id, so.company_id, company.currency_id,
                   so.date_order, so.state AS order_state, so.commission_discount_limit AS allowed_discount,
                   so.discount_approved_percent AS approved_discount, so.commission_discount_full_amount AS full_amount,
                   so.commission_discount_excess_amount AS excess_amount,
                   so.commission_discount_target_amount AS applied_amount,
                   so.commission_discount_target_mode AS mode, so.discount_approved_by_id AS approved_by,
                   so.commission_discount_reviewed_by AS reviewed_by,
                   so.commission_discount_reviewed_at AS reviewed_at
              FROM sale_order so JOIN res_company company ON company.id = so.company_id
             WHERE so.discount_approved AND so.commission_discount_limit_saved
               AND so.state IN ('sale', 'done', 'cancel')
               AND (so.commission_discount_full_amount > 0 OR so.commission_discount_target_mode IS NOT NULL)
        """)

    def action_add_full_discount(self):
        return self._apply_target_increase("full")

    def action_add_excess_discount(self):
        return self._apply_target_increase("excess")

    def _apply_target_increase(self, mode):
        self.ensure_one()
        self.check_access_rights("read")
        self.check_access_rule("read")
        if not self.env.user.has_group("sales_region_commission.group_admin"):
            raise AccessError(_("Only a commission administrator can apply the discount to a sales target."))
        order = self.sudo().order_id.exists()
        if not order:
            raise UserError(_("The sales order is no longer available."))
        self.env.cr.execute("SELECT id FROM sale_order WHERE id = %s FOR UPDATE", [order.id])
        if order.state not in ("sale", "done") or not order.discount_approved or not order.commission_discount_limit_saved:
            raise UserError(_("A confirmed order with an approved discount is required."))
        if order.commission_discount_target_mode == mode:
            return True
        if order.commission_discount_target_mode:
            raise UserError(_("This discount has already been applied to the target."))
        day = fields.Date.to_date(order.date_order)
        member = self.env["sales.commission.target.member"].sudo().search_count([
            ("company_id", "=", order.company_id.id), ("team_id", "=", order.team_id.id),
            ("user_id", "=", order.user_id.id),
            ("target_id.month", "<=", day), ("target_id.date_end", ">=", day),
        ])
        if member != 1:
            raise UserError(_("Add this salesperson to the sales target covering the order confirmation date before applying the discount."))
        if not (order.commission_discount_full_amount if mode == "full" else order.commission_discount_excess_amount):
            raise UserError(_("The selected discount amount is zero."))
        order.write({
            "commission_discount_target_mode": mode,
            "commission_discount_reviewed_by": self.env.uid,
            "commission_discount_reviewed_at": fields.Datetime.now(),
        })
        return True
