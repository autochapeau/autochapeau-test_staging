from odoo import fields, models


class StockWarehouse(models.Model):
    _inherit = "stock.warehouse"

    branch_id = fields.Many2one(
        "hr.department",
        string="Branch",
        domain="[('department_type', '=', 'branche')]",
        help="Branch linked to warehouse.",
    )
    work_order_manager_ids = fields.Many2many(
        "res.users", "stock_warehouse_work_order_manager_rel", string="Work Order Managers",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_manager").ids)],
    )
    work_order_technician_ids = fields.Many2many(
        "res.users", "stock_warehouse_work_order_technician_rel", string="Work Order Technicians",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_employee").ids)],
    )
    workshop_task_manager_ids = fields.Many2many(
        "res.users", "stock_warehouse_workshop_task_manager_rel", string="Task Managers",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_manager").ids)],
    )
    workshop_task_technician_ids = fields.Many2many(
        "res.users", "stock_warehouse_workshop_task_technician_rel", string="Task Technicians",
        domain=lambda self: [("groups_id", "in", self.env.ref("work_orders.group_workshop_employee").ids)],
    )


class HrDepartment(models.Model):
    _inherit = "hr.department"

    workshop_warehouse_ids = fields.One2many("stock.warehouse", "branch_id")
