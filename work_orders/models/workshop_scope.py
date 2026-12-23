from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.osv import expression


class WorkshopScope(models.Model):
    _name = "workshop.access.scope"
    _description = "Workshop responsibility"
    _rec_name = "user_id"
    _order = "company_id, user_id, id"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    user_id = fields.Many2one(
        "res.users", required=True, index=True, ondelete="cascade",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_manager").ids)],
    )
    level = fields.Selection([
        ("warehouse", "This warehouse only"),
        ("supervisor", "Workshop supervisor (tasks only)"),
        ("manager", "Workshop manager (single-workshop orders)"),
        ("branch", "Branch manager (all workshops)"),
    ], required=True, default="supervisor")
    warehouse_id = fields.Many2one("stock.warehouse", ondelete="restrict",
                                   domain="[('company_id', '=', company_id)]")
    warehouse_access = fields.Selection([
        ("orders", "Orders only"), ("tasks", "Tasks only"), ("both", "Orders and tasks"),
    ], default="tasks")
    workshop_id = fields.Many2one("car.workshop", ondelete="restrict", domain="[('company_id', '=', company_id)]")
    all_branches = fields.Boolean(help="Include all existing and future branches of this company for this workshop.")
    branch_ids = fields.Many2many(
        "hr.department", string="Branches",
        domain="[('department_type', '=', 'branche'), ('company_id', 'in', [False, company_id])]",
    )

    @api.onchange("level", "all_branches")
    def _onchange_scope(self):
        if self.level == "warehouse":
            self.warehouse_id = self.env.context.get("source_warehouse_id") or self.warehouse_id
            self.branch_ids = False
        else:
            self.warehouse_id = False
        if self.level in ("branch", "warehouse"):
            self.workshop_id = False
            self.all_branches = False
        if self.all_branches:
            self.branch_ids = False

    @api.constrains("warehouse_id", "warehouse_access", "user_id", "level", "company_id", "workshop_id", "branch_ids", "all_branches")
    def _validate_scope(self):
        group = self.env.ref("work_orders.group_workshop_manager")
        for scope in self:
            if group not in scope.user_id.groups_id or scope.company_id not in scope.user_id.company_ids:
                raise ValidationError(_("Select a workshop manager with access to this company."))
            siblings = self.search([
                ("id", "!=", scope.id), ("company_id", "=", scope.company_id.id),
                ("user_id", "=", scope.user_id.id), ("level", "=", scope.level),
                ("warehouse_id", "=", scope.warehouse_id.id), ("workshop_id", "=", scope.workshop_id.id),
            ])
            if any(scope.level == "warehouse" or scope.all_branches or other.all_branches
                   or scope.branch_ids & other.branch_ids for other in siblings):
                raise ValidationError(_("This responsibility already exists. Edit the existing assignment instead."))
            if scope.level == "warehouse":
                if (not scope.warehouse_id or scope.warehouse_id.company_id != scope.company_id
                        or not scope.warehouse_access or scope.branch_ids or scope.all_branches or scope.workshop_id):
                    raise ValidationError(_("Select a warehouse and access in the same company."))
                continue
            if scope.warehouse_id:
                raise ValidationError(_("Only warehouse-specific access can specify a warehouse."))
            if scope.level == "branch":
                if scope.workshop_id or scope.all_branches:
                    raise ValidationError(_("Select specific branches for full branch access."))
            elif not scope.workshop_id or scope.workshop_id.company_id != scope.company_id:
                raise ValidationError(_("Select a workshop in the same company."))
            if bool(scope.branch_ids) == scope.all_branches:
                raise ValidationError(_("Select specific branches or enable All Branches."))
            if any(b.department_type != "branche" or (b.company_id and b.company_id != scope.company_id)
                   for b in scope.branch_ids):
                raise ValidationError(_("Select branches in the same company."))

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        self.env["stock.warehouse"].invalidate_model(["workshop_responsibility_ids"])
        self.env.registry.clear_cache()
        return records

    def write(self, vals):
        result = super().write(vals)
        self.env["stock.warehouse"].invalidate_model(["workshop_responsibility_ids"])
        self.env.registry.clear_cache()
        return result

    def unlink(self):
        result = super().unlink()
        self.env["stock.warehouse"].invalidate_model(["workshop_responsibility_ids"])
        self.env.registry.clear_cache()
        return result


class Users(models.Model):
    _inherit = "res.users"

    def _workshop_grants(self, target):
        """Combine explicit branch and workshop grants with warehouse-specific access."""
        self.ensure_one()
        if not self.has_group("work_orders.group_workshop_manager"):
            return None
        scopes = self.env["workshop.access.scope"].sudo().search([("user_id", "=", self.id)])
        # Warehouse-only assignments retain the original technician and viewer rules.
        if not scopes.filtered(lambda s: s.level != "warehouse"):
            return None
        clauses = []
        for scope in scopes:
            if scope.level == "warehouse":
                permission = "tasks" if target == "task" else "orders"
                if target != "branch_task" and scope.warehouse_access in (permission, "both"):
                    clauses.append([("company_id", "=", scope.company_id.id),
                                    ("warehouse_id", "=", scope.warehouse_id.id)])
                continue
            if target == "order" and scope.level == "supervisor":
                continue
            if target == "branch_task" and scope.level != "branch":
                continue
            branch = "workorder_id.branch_id" if target in ("task", "branch_task") else "branch_id"
            domain = [("company_id", "=", scope.company_id.id), ("warehouse_id", "!=", False)]
            domain.append((branch, "!=", False) if scope.all_branches else (branch, "in", scope.branch_ids.ids))
            if scope.level != "branch":
                if target == "order":
                    domain.append(("sole_workshop_id", "=", scope.workshop_id.id))
                elif target == "read":
                    domain.append(("scope_workshop_ids", "in", scope.workshop_id.ids))
                else:
                    domain.append(("workshop_id", "=", scope.workshop_id.id))
            clauses.append(domain)
        return expression.OR(clauses) if clauses else [("id", "=", 0)]

    def _workshop_domain(self, target):
        scoped = self._workshop_grants("task" if target == "task_write" else target)
        if scoped is not None:
            return scoped
        permission = "orders" if target in ("order", "read") else "tasks"
        warehouses = self.env["workshop.access.scope"].sudo().search([
            ("user_id", "=", self.id), ("level", "=", "warehouse"),
            ("warehouse_access", "in", [permission, "both"]),
        ]).warehouse_id.ids
        if target == "order":
            return ([("warehouse_id", "in", warehouses)]
                    if self.has_group("work_orders.group_workshop_manager") else [])
        if not self.has_group("work_orders.group_workshop_employee"):
            return []
        if self.has_group("work_orders.group_work_order_viewer_all") and (
                target != "task_write" or not self.has_group("work_orders.group_workshop_manager")):
            return []
        if target == "read":
            return ["|", ("warehouse_id", "in", warehouses),
                    "&", ("warehouse_id.work_order_technician_ids", "in", self.ids),
                    ("assigned_technician_user_ids", "in", self.ids)]
        return ["|", ("warehouse_id", "in", warehouses),
                "&", ("warehouse_id.workshop_task_technician_ids", "in", self.ids),
                ("staff_ids", "in", self.sudo().employee_ids.ids)]


class WorkOrder(models.Model):
    _inherit = "car.work.order"

    can_manage_order = fields.Boolean(compute="_compute_can_manage_order")

    @api.depends_context("uid", "company")
    @api.depends("branch_id", "warehouse_id", "sole_workshop_id")
    def _compute_can_manage_order(self):
        allowed = self.env["car.work.order"]
        if self.check_access_rights("write", raise_exception=False):
            allowed = self._origin._filter_access_rules("write")
        for order in self:
            order.can_manage_order = not order._origin or order._origin in allowed

    # Compute from EVERY line, including lines hidden by the operator's role.
    sole_workshop_id = fields.Many2one(
        "car.workshop", compute="_compute_scope_workshops", store=True, compute_sudo=True, index=True,
    )
    scope_workshop_ids = fields.Many2many(
        "car.workshop", compute="_compute_scope_workshops", store=True, compute_sudo=True,
    )

    @api.depends("service_ids.workshop_id")
    def _compute_scope_workshops(self):
        for order in self:
            lines = order.service_ids
            workshops = lines.workshop_id
            order.scope_workshop_ids = workshops
            order.sole_workshop_id = workshops if len(workshops) == 1 and all(
                line.workshop_id for line in lines
            ) else False

    def write(self, vals):
        if not self.env.su and {"sole_workshop_id", "scope_workshop_ids", "warehouse_id"} & vals.keys():
            raise AccessError(_("The work order scope is computed from its branch and services."))
        result = super().write(vals)
        if not self.env.su and {"branch_id", "company_id", "service_ids"} & vals.keys():
            self.check_access_rule("write")
        return result


class WorkOrderService(models.Model):
    _inherit = "car.workorder.service"

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            if any({"warehouse_id", "company_id"} & v.keys() for v in vals_list):
                raise AccessError(_("The task belongs to the warehouse of its work order."))
            if self.env.user._workshop_grants("task") is not None:
                orders = self.env["car.work.order"].browse([v["workorder_id"] for v in vals_list if v.get("workorder_id")])
                orders.check_access_rule("write")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and {"workorder_id", "workshop_id", "product_id"} & vals.keys():
            if self.env.user._workshop_grants("task") is not None:
                self.workorder_id.check_access_rule("write")
                if vals.get("workorder_id"):
                    self.env["car.work.order"].browse(vals["workorder_id"]).check_access_rule("write")
        if not self.env.su and {"warehouse_id", "company_id"} & vals.keys():
            raise AccessError(_("The task belongs to the warehouse of its work order."))
        result = super().write(vals)
        if not self.env.su and {"workshop_id", "workorder_id", "product_id"} & vals.keys():
            self.check_access_rule("write")
        return result
