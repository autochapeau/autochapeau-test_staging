from odoo import Command, api, fields, models


class StockWarehouse(models.Model):
    _inherit = "stock.warehouse"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branch",
        domain="[('department_type', '=', 'branche')]",
        help="Branch linked to warehouse.",
    )
    work_order_technician_ids = fields.Many2many(
        "res.users", "stock_warehouse_work_order_technician_rel", string="Work Order Technicians",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_employee").ids)],
    )
    workshop_task_technician_ids = fields.Many2many(
        "res.users", "stock_warehouse_workshop_task_technician_rel", string="Task Technicians",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_employee").ids)],
    )

    warehouse_assignment_ids = fields.One2many(
        "workshop.access.scope", "warehouse_id", groups="base.group_system",
    )
    workshop_responsibility_ids = fields.Many2many(
        "workshop.access.scope", compute="_compute_workshop_responsibilities",
        groups="base.group_system", string="Workshop Responsibilities",
    )

    def _responsibility_domain(self):
        self.ensure_one()
        domain = [("warehouse_id", "=", self._origin.id)]
        if self.branch_id:
            domain = ["|", "|", ("all_branches", "=", True),
                      ("branch_ids", "in", self.branch_id.ids)] + domain
        return [("company_id", "=", self.company_id.id)] + domain

    @api.depends("branch_id", "company_id")
    def _compute_workshop_responsibilities(self):
        for warehouse in self:
            warehouse.workshop_responsibility_ids = self.env["workshop.access.scope"].search(
                warehouse._responsibility_domain()
            ) if warehouse._origin.id else False

    def action_workshop_responsibilities(self):
        self.ensure_one()
        self.check_access_rights("read")
        self.check_access_rule("read")
        self.env["workshop.access.scope"].check_access_rights("read")
        action = self.env["ir.actions.actions"]._for_xml_id("work_orders.workshop_scope_action")
        action.update(domain=self._responsibility_domain(), context={
            "default_company_id": self.company_id.id,
            "default_branch_ids": [Command.set(self.branch_id.ids)],
            "default_level": "supervisor" if self.branch_id else "warehouse",
            "default_warehouse_id": self.id if not self.branch_id else False,
            "source_warehouse_id": self.id,
        })
        return action


class HrDepartment(models.Model):
    _inherit = "hr.department"

    workshop_warehouse_ids = fields.One2many("stock.warehouse", "branch_id")
