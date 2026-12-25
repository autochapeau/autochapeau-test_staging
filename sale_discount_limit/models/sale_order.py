from markupsafe import Markup

from odoo import _, api, fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from .team import LEVELS, STAGES

DRAFT = ("draft", "sent")
ACTIVITY = "sale_discount_limit.activity_discount_approval"
_APPROVAL_TOKEN = object()
PROTECTED = {"discount_decisions", "discount_approved", "discount_approved_by_id", "discount_approved_percent"}


def exceeds(value, limit):
    return float_compare(value, limit, precision_digits=2) > 0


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
    discount_decisions = fields.Json(copy=False, readonly=True)
    discount_approved = fields.Boolean(copy=False, readonly=True)
    discount_approved_by_id = fields.Many2one("res.users", copy=False, readonly=True)
    discount_approved_percent = fields.Float(copy=False, readonly=True)
    can_approve_discount = fields.Boolean(compute="_compute_discount_flow")
    discount_confirm_blocked = fields.Boolean(compute="_compute_discount_flow")
    discount_step = fields.Char(compute="_compute_discount_flow")
    discount_status = fields.Char(compute="_compute_discount_flow")
    discount_history = fields.Html(compute="_compute_discount_flow")
    discount_approval_state = fields.Selection([
        ("not_required", "Not Required"), ("to_approve", "Waiting Approval"),
        ("approved", "Approved"), ("rejected", "Rejected"), ("blocked", "Configuration Required"),
    ], string="Discount Approval", compute="_compute_discount_flow")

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

    def _uses_discount_levels(self):
        return bool(self.team_id.discount_level or self.env["sale.discount.limit"]._rules_for(self.company_id)[0])

    def _discount_route(self, percent):
        """Return ordered (role, users) pairs and any blocking configuration error."""
        company = self.company_id or self.env.company
        levels, _legacy = self.env["sale.discount.limit"]._rules_for(company)
        seller = self.user_id
        if not levels and not self.team_id.discount_level:
            if not exceeds(percent, self._discount_salesperson_limit()):
                return [], False, False
            leader = self.team_id.sudo().user_id.filtered(
                lambda u: u.active and u != seller and company in u.company_ids)
            return [("legacy", leader)], False, False

        team = self.team_id.sudo().with_context(active_test=True)
        teams = seller._discount_teams(company)
        if not exceeds(percent, 0):
            return [], False, True
        if not seller or team not in teams:
            return [], _("Select a sales team with a Type Level that includes the salesperson."), True
        level = team.discount_level
        if level not in levels:
            return [], _("Missing discount limit for %s.", dict(LEVELS)[level]), True
        if not exceeds(percent, levels[level]):
            return [], False, True

        if level == "rep" and team.discount_by_salesperson:
            branches = teams.filtered(lambda t: t.discount_level == "rep" and not t.discount_by_salesperson)
            if len(branches) != 1:
                return [], _("Assign the salesperson to exactly one branch for discount approvals."), True
            team = branches

        start = STAGES.index(level) + 1 if level in STAGES else 0
        route = []
        previous = levels[level]
        for role in STAGES[start:]:
            if role not in levels or levels[role] < previous:
                return route, _("Check the discount limit for %s.", dict(LEVELS)[role]), True
            target = team["discount_%s_id" % role]
            users = self.env["res.users"].sudo()
            if (target.active and target.discount_level == role
                    and (not target.company_id or target.company_id == company)):
                leaders = getattr(target, "team_leader_ids", target.user_id)
                users = leaders.filtered(
                    lambda u: u.active and not u.share and u != seller and company in u.company_ids
                )
            route.append((role, users))
            if users and not exceeds(percent, levels[role]):
                return route, False, True
            previous = levels[role]
        if route and not route[-1][1]:
            return route, _("No eligible manager at this or any higher approval level."), True
        return route, _("Discount exceeds the configured approval limits."), True

    def _discount_flow(self):
        self.ensure_one()
        percent = self._get_max_line_discount_percent()
        decisions = self.discount_decisions or []
        if self.state == "sale" and not self.discount_approved:
            route, error, managed = [], False, False
        elif self.state == "sale" and self.discount_approved and decisions:
            route = []
            for decision in decisions:
                route.extend((role, self.env["res.users"]) for role in decision.get("skipped", []))
                route.append((decision["role"], self.env["res.users"].sudo().browse(decision["users"])))
            percent, error, managed = self.discount_approved_percent, False, True
        else:
            route, error, managed = self._discount_route(percent)
        labels = dict(LEVELS, legacy=_("Discount Approver"))
        if route and not managed and self.discount_approved and not decisions and not exceeds(percent, self.discount_approved_percent):
            decisions = [dict(role="legacy", uid=self.discount_approved_by_id.id, date="", reason="")]
        # Empty stages are displayed for audit, never counted as approvals.
        history = route
        skipped = {}
        if managed:
            route = []
            pending = []
            for role, users in history:
                if not users:
                    pending.append(role)
                    continue
                skipped[role] = pending
                pending = []
                route.append((role, users))
        approved = 0
        rejected = False
        for (role, users), decision in zip(route, decisions):
            if role != decision["role"] or decision["uid"] not in users.ids:
                break
            if decision["reason"]:
                rejected = decision["reason"]
                break
            approved += 1
        if len(decisions) != approved + int(bool(rejected)):
            error = _("Approvers changed. Reset the approval cycle.")
        for role, users in route:
            if not users:
                error = _("No eligible approver for %s. Check the sales team configuration.", labels[role])
                break
        step, candidates = route[approved] if approved < len(route) else (False, self.env["res.users"])
        if error:
            step, candidates = False, self.env["res.users"]
        if rejected:
            state, status = "rejected", _("Rejected: %s", rejected)
        elif error:
            state, status = "blocked", error
        elif step and not managed:
            state, status = "to_approve", _("Confirm sends a review request to the sales team leader.")
        elif step:
            state, status = "to_approve", _("Waiting for %s", labels[step])
        elif route and not managed:
            state, status = "approved", _("Approved. The sales team leader can confirm this quotation.")
        elif route:
            state, status = "approved", _("Approved. The salesperson can confirm the quotation.")
        else:
            state, status = "not_required", _("No approval required.")
        return dict(percent=percent, route=route, history=history, skipped=skipped, decisions=decisions, labels=labels,
                    managed=managed, state=state, status=status, step=step, candidates=candidates)

    def _discount_table(self, flow):
        rows = []
        decisions = {item["role"]: item for item in flow["decisions"]}
        for role, users in flow["history"]:
            decision = decisions.get(role, {})
            status = _("Waiting") if flow["step"] == role else _("Pending")
            if decision:
                status = _("Rejected") if decision["reason"] else _("Approved")
            elif not users and flow["managed"]:
                status = (_("Skipped: no eligible manager") if any(
                    role in stages for stages in flow["skipped"].values()
                ) else _("Blocked: no eligible manager"))
            rows.append(Markup("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>") % (
                flow["labels"][role], ", ".join(users.mapped("name")), status,
                self.env["res.users"].sudo().browse(decision["uid"]).name if decision else "",
                decision.get("date", ""),
            ))
        return Markup('<table class="table table-sm"><thead><tr><th>%s</th><th>%s</th><th>%s</th>'
                      '<th>%s</th><th>%s</th></tr></thead><tbody>%s</tbody></table>') % (
            _("Stage"), _("Responsible users"), _("Status"), _("Decided by"), _("Date (UTC)"), Markup("").join(rows))

    @api.depends_context("uid", "lang")
    @api.depends("user_id", "company_id", "team_id", "state", "discount_decisions", "discount_approved",
                 "order_line.discount", "order_line.price_unit", "order_line.product_uom_qty",
                 "order_line.product_id", "order_line.display_type")
    def _compute_discount_flow(self):
        for order in self:
            flow = order._discount_flow()
            order.discount_status = flow["status"]
            order.discount_approval_state = flow["state"]
            order.discount_step = flow["step"]
            order.can_approve_discount = (order.state in DRAFT and flow["state"] == "to_approve"
                                          and self.env.uid in flow["candidates"].ids)
            order.discount_confirm_blocked = flow["managed"] and bool(order._discount_blocker(flow))
            order.discount_history = order._discount_table(flow)

    def _discount_blocker(self, flow):
        if flow["state"] not in ("approved", "not_required"):
            return flow["status"]
        if flow["managed"] and self.user_id.id != self.env.uid:
            return _("Only the assigned salesperson can confirm this quotation.")
        return False

    def _discount_lock(self):
        if self.ids:
            self.env.cr.execute("SELECT id FROM sale_order WHERE id IN %s ORDER BY id FOR UPDATE", [tuple(self.ids)])

    def _refresh_discount_configuration(self):
        self._compute_discount_approval_flags()
        self.invalidate_recordset(["discount_approval_state", "discount_status", "discount_history",
                                   "discount_step", "can_approve_discount", "discount_confirm_blocked"])
        self._sync_discount_activities()

    def _sync_discount_activities(self):
        for order in self.sudo():
            if order.state not in DRAFT:
                continue
            flow = order._discount_flow()
            if not flow["managed"]:
                continue
            if flow["state"] == "to_approve":
                users = flow["candidates"]
            elif flow["state"] in ("approved", "rejected"):
                users = order.user_id
            else:
                users = self.env["res.users"]
            existing = order.activity_search([ACTIVITY])
            if set(existing.user_id.ids) == set(users.ids) and all(
                    a.summary == flow["status"][:200] for a in existing):
                continue
            existing.unlink()
            for user in users:
                order.activity_schedule(ACTIVITY, user_id=user.id, summary=flow["status"][:200])

    def _reset_discount_approval(self):
        for order in self.filtered(lambda o: o.state in DRAFT):
            if order.discount_decisions or order.discount_approved:
                order.with_context(discount_approval_token=_APPROVAL_TOKEN).write(dict(discount_decisions=False, discount_approved=False,
                                                   discount_approved_by_id=False, discount_approved_percent=0))
                order.message_post(body=_("Discount approvals reset."), subtype_xmlid="mail.mt_note")
            order._sync_discount_activities()

    def action_restart_discount(self):
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        self._discount_lock()
        if self.state not in DRAFT or self.user_id.id != self.env.uid:
            raise UserError(_("Only the salesperson may restart a quotation's approvals."))
        if self._discount_flow()["state"] not in ("blocked", "rejected"):
            raise UserError(_("Only rejected or blocked quotations may be resubmitted."))
        self._reset_discount_approval()

    def action_approve_discount(self):
        for order in self:
            if not order._uses_discount_levels() and not order._is_discount_team_approver():
                raise AccessError(_("The assigned sales team leader must approve this discount."))
            order._decide_discount("")
        return True

    def _decide_discount(self, reason):
        self.ensure_one()
        self.check_access_rights("write")
        self.check_access_rule("write")
        self._discount_lock()
        flow = self._discount_flow()
        if self.state not in DRAFT or flow["state"] != "to_approve" or self.env.uid not in flow["candidates"].ids:
            raise UserError(_("You cannot decide this approval step. %s", flow["status"]))
        decisions = flow["decisions"] + [dict(role=flow["step"], uid=self.env.uid,
                                              users=flow["candidates"].ids,
                                              skipped=flow["skipped"].get(flow["step"], []),
                                              date=fields.Datetime.to_string(fields.Datetime.now()), reason=reason)]
        final = not reason and len(decisions) == len(flow["route"])
        self.with_context(discount_approval_token=_APPROVAL_TOKEN).write(dict(discount_decisions=decisions, discount_approved=final,
                           discount_approved_by_id=self.env.uid if final else False,
                           discount_approved_percent=flow["percent"] if final else 0))
        self.message_post(body=_("%(role)s · %(user)s · %(percent)s%% · %(result)s",
                                 role=flow["labels"][flow["step"]], user=self.env.user.name,
                                 percent=flow["percent"], result=_("Rejected: %s", reason) if reason else _("Approved")),
                          subtype_xmlid="mail.mt_note")
        self._sync_discount_activities()
        return True

    def _check_discount_confirmation(self):
        self._discount_lock()
        for order in self:
            error = order._discount_blocker(order._discount_flow())
            if error:
                raise UserError(error)

    @api.model_create_multi
    def create(self, vals_list):
        approval_defaults = any(f'default_{name}' in self.env.context for name in PROTECTED)
        if self.env.uid != SUPERUSER_ID and (
                approval_defaults or any(PROTECTED & vals.keys() for vals in vals_list)):
            raise AccessError(_('Discount approval is recorded by the confirmation workflow.'))
        orders = super().create(vals_list)
        if orders.filtered(lambda o: o.state in ('sale', 'done') and o._uses_discount_levels() and (
                o.user_id.id != self.env.uid or any(o._discount_route(o._get_max_line_discount_percent())[:2]))):
            raise UserError(_('Create a quotation and complete the approval process first.'))
        if self.env.uid != SUPERUSER_ID and orders.filtered(
                lambda order: order.state in ('sale', 'done') and order.discount_approval_required):
            raise UserError(_('Use Confirm to request approval for a discount above the salesperson limit.'))
        return orders

    def write(self, vals):
        internal = self.env.context.get('discount_approval_token') is _APPROVAL_TOKEN
        direct_confirmation = self.browse()
        if not internal and self.env.uid != SUPERUSER_ID:
            if PROTECTED & vals.keys():
                raise AccessError(_('Discount approval is recorded by the confirmation workflow.'))
            if vals.get('state') in ('sale', 'done'):
                direct_confirmation = self.filtered(lambda order: order.state in ('draft', 'sent'))
        if not internal and vals.get('state') in ('sale', 'done') and any(
                o.state not in ('sale', 'done') and o._uses_discount_levels() for o in self):
            raise UserError(_('Use Confirm to complete the discount workflow.'))
        res = super().write(vals)
        if direct_confirmation.filtered('discount_approval_required'):
            raise UserError(_('Use Confirm to request approval for a discount above the salesperson limit.'))
        if not internal and ('user_id' in vals or 'team_id' in vals or 'company_id' in vals
                             or 'partner_id' in vals or 'pricelist_id' in vals or vals.get('state') == 'draft'):
            self._reset_discount_approval()
        if vals.get('state') == 'cancel':
            self.sudo().activity_unlink([ACTIVITY])
        return res

    def _request_discount_approval(self):
        for order in self:
            leader = order.team_id.user_id
            if not leader or not leader.active or leader == order.user_id or order.company_id not in leader.company_ids:
                raise UserError(_('Assign a different active sales team leader in this company to approve %s.') % order.display_name)
            activities = order.sudo().activity_search([ACTIVITY])
            activities.filtered(lambda activity: activity.user_id != leader).unlink()
            if not activities.filtered(lambda activity: activity.user_id == leader):
                order.sudo().activity_schedule(
                    ACTIVITY, user_id=leader.id,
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
            managed = quotations.filtered(lambda order: order._uses_discount_levels())
            managed._check_discount_confirmation()
            legacy = quotations - managed
            above_limit = legacy.filtered('discount_approval_required')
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
            (legacy - above_limit)._reset_discount_approval()
            approved = above_limit.filtered('discount_approved')
            if approved:
                approved.filtered(
                    lambda order: order.discount_approved_by_id != self.env.user
                    or float_compare(order.discount_approved_percent, order.discount_max_percent, precision_digits=2)
                )._reset_discount_approval()
            above_limit.filtered(lambda order: not order.discount_approved).action_approve_discount()
        result = super(SaleOrder, self.with_context(discount_approval_token=_APPROVAL_TOKEN)).action_confirm()
        quotations.filtered(lambda order: order.state in ('sale', 'done')).sudo().activity_feedback([ACTIVITY])
        return result


class DiscountRejection(models.TransientModel):
    _name = "sale.discount.rejection"
    _description = "Reject Discount"

    order_id = fields.Many2one("sale.order", required=True)
    reason = fields.Text(required=True)

    def action_reject(self):
        self.ensure_one()
        if not self.reason.strip():
            raise UserError(_("Enter a rejection reason."))
        self.order_id._decide_discount(self.reason.strip())
        return {"type": "ir.actions.act_window_close"}
