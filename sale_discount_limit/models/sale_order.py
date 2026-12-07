from odoo import _, api, fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare


_APPROVAL_FIELDS = {'discount_approved', 'discount_approved_by_id', 'discount_approved_percent'}
_APPROVAL_TOKEN = object()
_ACTIVITY_TYPE = 'sale_discount_limit.activity_discount_approval'


class SaleOrder(models.Model):
    _inherit = "sale.order"

    discount_max_percent = fields.Float(
        string="Max Line Discount (%)",
        compute="_compute_discount_approval_flags",
        store=True,
    )
    discount_approval_required = fields.Boolean(
        string="Discount Approval Required",
        compute="_compute_discount_approval_flags",
        store=True,
    )
    discount_approved = fields.Boolean(
        string="Discount Approved",
        copy=False,
        readonly=True,
    )
    discount_approved_by_id = fields.Many2one(
        "res.users",
        string="Discount Approved By",
        copy=False,
        readonly=True,
    )
    discount_approved_percent = fields.Float(
        string="Approved Max Discount (%)",
        copy=False,
        readonly=True,
    )
    can_approve_discount = fields.Boolean(
        string="Can Approve Discount",
        compute="_compute_can_approve_discount",
    )
    discount_approval_state = fields.Selection(
        [
            ("not_required", "Not Required"),
            ("to_approve", "Waiting Approval"),
            ("approved", "Approved"),
        ],
        string="Approval Status",
        compute="_compute_discount_approval_state",
        store=True,
    )

    @api.depends("discount_approval_required", "discount_approved")
    def _compute_discount_approval_state(self):
        for order in self:
            if order.discount_approved:
                order.discount_approval_state = "approved"
            elif order.discount_approval_required:
                order.discount_approval_state = "to_approve"
            else:
                order.discount_approval_state = "not_required"

    @api.depends(
        "order_line.discount",
        "order_line.display_type",
        "order_line.product_id",
        "order_line.price_unit",
        "order_line.product_uom_qty", "order_line.is_downpayment",
        "user_id", "company_id",
        "user_id.sale_discount_limit_ids",
        "user_id.sale_discount_limit_ids.active",
        "user_id.sale_discount_limit_ids.max_discount_percent",
        "user_id.sale_discount_limit_ids.company_id",
    )
    def _compute_discount_approval_flags(self):
        for order in self:
            max_discount = order._get_max_line_discount_percent()
            order.discount_max_percent = max_discount
            order.discount_approval_required = (
                float_compare(max_discount, order._discount_salesperson_limit(), precision_digits=2) > 0
            )

    def _discount_salesperson_limit(self):
        self.ensure_one()
        return self.user_id.with_company(self.company_id)._get_max_sale_discount_percent() if self.user_id else 0

    def _is_discount_team_approver(self):
        self.ensure_one()
        return self.team_id.user_id == self.env.user and self.user_id != self.env.user

    @api.depends('discount_approval_required', 'discount_approved', 'state', 'team_id.user_id', 'user_id')
    @api.depends_context('uid')
    def _compute_can_approve_discount(self):
        for order in self:
            order.can_approve_discount = (
                order.state in ('draft', 'sent') and order.discount_approval_required
                and not order.discount_approved and order._is_discount_team_approver()
            )

    def _get_max_line_discount_percent(self):
        self.ensure_one()
        max_discount = 0.0
        base_amount = 0.0
        percent_money = 0.0
        amount_discount = 0.0

        for line in self.order_line:
            if line.is_downpayment or line._sale_discount_limit_skip():
                continue
            if line._sale_discount_limit_is_amount_line():
                amount_discount += abs(line._sale_discount_limit_base_amount())
                continue

            line_base = line._sale_discount_limit_base_amount()
            line_percent = line.discount or 0.0
            base_amount += line_base
            percent_money += line_base * line_percent / 100.0
            if float_compare(line_percent, max_discount, precision_digits=2) > 0:
                max_discount = line_percent

        if float_compare(base_amount, 0.0, precision_digits=2) > 0:
            combined = (percent_money + amount_discount) / base_amount * 100.0
            if float_compare(combined, max_discount, precision_digits=2) > 0:
                max_discount = combined
        elif float_compare(amount_discount, 0.0, precision_digits=2) > 0:
            max_discount = 100.0

        return max_discount

    def _reset_discount_approval(self):
        orders = self.filtered(
            lambda order: order.discount_approved and order.state in ('draft', 'sent')
        )
        if not orders:
            return
        orders.with_context(discount_approval_token=_APPROVAL_TOKEN).write({
            'discount_approved': False,
            'discount_approved_by_id': False,
            'discount_approved_percent': 0,
        })

    @api.model_create_multi
    def create(self, vals_list):
        approval_defaults = any(f'default_{name}' in self.env.context for name in _APPROVAL_FIELDS)
        if self.env.uid != SUPERUSER_ID and (
                approval_defaults or any(_APPROVAL_FIELDS & vals.keys() for vals in vals_list)):
            raise AccessError(_('Discount approval is recorded by the confirmation workflow.'))
        orders = super().create(vals_list)
        if self.env.uid != SUPERUSER_ID and orders.filtered(
                lambda order: order.state in ('sale', 'done') and order.discount_approval_required):
            raise UserError(_('Use Confirm to request approval for a discount above the salesperson limit.'))
        return orders

    def write(self, vals):
        internal = self.env.context.get('discount_approval_token') is _APPROVAL_TOKEN
        direct_confirmation = self.browse()
        if not internal and self.env.uid != SUPERUSER_ID:
            if _APPROVAL_FIELDS & vals.keys():
                raise AccessError(_('Discount approval is recorded by the confirmation workflow.'))
            if vals.get('state') in ('sale', 'done'):
                direct_confirmation = self.filtered(lambda order: order.state in ('draft', 'sent'))
        res = super().write(vals)
        if direct_confirmation.filtered('discount_approval_required'):
            raise UserError(_('Use Confirm to request approval for a discount above the salesperson limit.'))
        if not internal and ('user_id' in vals or 'team_id' in vals or 'company_id' in vals
                             or vals.get('state') in ('draft', 'sent')):
            self._reset_discount_approval()
        if vals.get('state') == 'cancel':
            self.sudo().activity_unlink([_ACTIVITY_TYPE])
        return res

    def action_approve_discount(self):
        self.check_access_rights('write')
        self.check_access_rule('write')
        for order in self:
            if order.state not in ('draft', 'sent') or not order.discount_approval_required:
                raise UserError(_('Only draft quotations above the salesperson limit require discount approval.'))
            if not order._is_discount_team_approver():
                raise AccessError(_('The assigned sales team leader must approve this discount.'))
            if order.discount_approved:
                raise UserError(_('This order discount is already approved.'))
            order.with_context(discount_approval_token=_APPROVAL_TOKEN).write({
                'discount_approved': True,
                'discount_approved_by_id': self.env.uid,
                'discount_approved_percent': order.discount_max_percent,
            })
            order.message_post(body=_(
                'Discount approved by %(approver)s. Salesperson limit: %(limit)s%%. Order discount: %(discount)s%%.',
                approver=self.env.user.display_name, limit=order._discount_salesperson_limit(),
                discount=order.discount_max_percent,
            ), subtype_xmlid='mail.mt_note')
        return True

    def _request_discount_approval(self):
        for order in self:
            leader = order.team_id.user_id
            if not leader or not leader.active or leader == order.user_id or order.company_id not in leader.company_ids:
                raise UserError(_('Assign a different active sales team leader in this company to approve %s.') % order.display_name)
            activities = order.sudo().activity_search([_ACTIVITY_TYPE])
            activities.filtered(lambda activity: activity.user_id != leader).unlink()
            if not activities.filtered(lambda activity: activity.user_id == leader):
                order.sudo().activity_schedule(
                    _ACTIVITY_TYPE, user_id=leader.id,
                    note=_('Review the discount and confirm this quotation if approved.'),
                )

    def action_confirm(self):
        quotations = self.filtered(lambda order: order.state in ('draft', 'sent'))
        if quotations:
            self.check_access_rights('write')
            self.check_access_rule('write')
            for order in quotations.sorted('id'):
                # Serialize repeated requests and confirmations of the same quotation.
                self.env.cr.execute('UPDATE sale_order SET write_date = write_date WHERE id = %s', [order.id])
            above_limit = quotations.filtered('discount_approval_required')
            waiting = above_limit.filtered(lambda order: not order._is_discount_team_approver())
            if waiting:
                waiting._request_discount_approval()
                return {
                    'type': 'ir.actions.client', 'tag': 'display_notification',
                    'params': {
                        'type': 'warning', 'sticky': True,
                        'message': _('Confirmation is pending. The sales team leader has an activity to review the discount.'),
                        'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
                    },
                }
            (quotations - above_limit)._reset_discount_approval()
            approved = above_limit.filtered('discount_approved')
            if approved:
                approved.filtered(
                    lambda order: order.discount_approved_by_id != self.env.user
                    or float_compare(order.discount_approved_percent, order.discount_max_percent, precision_digits=2)
                )._reset_discount_approval()
            above_limit.filtered(lambda order: not order.discount_approved).action_approve_discount()
        result = super(SaleOrder, self.with_context(discount_approval_token=_APPROVAL_TOKEN)).action_confirm()
        quotations.filtered(lambda order: order.state in ('sale', 'done')).sudo().activity_feedback([_ACTIVITY_TYPE])
        return result
