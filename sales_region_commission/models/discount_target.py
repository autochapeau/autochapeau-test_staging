from datetime import datetime, time, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError


_LIMIT_FIELDS = {"commission_discount_limit", "commission_discount_limit_saved", "commission_discount_target_amount"}


class SaleOrder(models.Model):
    _inherit = "sale.order"

    commission_company_currency_id = fields.Many2one(related="company_id.currency_id")
    commission_discount_limit = fields.Float(
        string="Approved salesperson discount limit (%)", readonly=True, copy=False,
    )
    commission_discount_limit_saved = fields.Boolean(readonly=True, copy=False)
    commission_discount_target_amount = fields.Monetary(
        string="Target increase from excess discount", currency_field="commission_company_currency_id",
        compute="_compute_discount_target_amount", store=True, compute_sudo=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(_LIMIT_FIELDS.intersection(vals) for vals in vals_list):
            raise AccessError(_("The salesperson discount limit is captured by discount approval."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and _LIMIT_FIELDS.intersection(vals):
            raise AccessError(_("The salesperson discount limit is captured by discount approval."))
        return super().write(vals)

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
        "state", "date_order", "currency_id", "company_id",
        "order_line.price_unit", "order_line.product_uom_qty", "order_line.discount",
        "order_line.tax_id", "order_line.price_subtotal", "order_line.display_type", "order_line.product_id",
        "order_line.is_downpayment",
    )
    def _compute_discount_target_amount(self):
        for order in self:
            order.commission_discount_target_amount = 0
            if not (order.discount_approved and order.commission_discount_limit_saved
                    and order.state in ("sale", "done")):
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
            surcharge = 0
            for line in products:
                base = bases[line.id]
                allocated = max(0, amount_discount) * base / base_total if base_total else 0
                discount_amount = base * line.discount / 100 + allocated
                surcharge += max(0, discount_amount - base * order.commission_discount_limit / 100)
            day = fields.Date.to_date(order.date_order) or fields.Date.context_today(order)
            order.commission_discount_target_amount = order.currency_id._convert(
                surcharge, order.company_id.currency_id, order.company_id, day,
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
