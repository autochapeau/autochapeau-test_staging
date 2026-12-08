from odoo import _, models
from odoo.exceptions import UserError


AUTOFLEX_WAREHOUSE_CODES = {
    "RY1WH": "CAFWH",
    "RY2WH": "CAFWH",
    "KHWH": "EAFWH",
    "DAWH": "EAFWH",
    "JEWH": "WAFWH",
}


class StockWarehouse(models.Model):
    _inherit = "stock.warehouse"

    def _get_autoflex_warehouse(self):
        self.ensure_one()
        branch_warehouse = self.sudo()
        if branch_warehouse.code in AUTOFLEX_WAREHOUSE_CODES.values():
            return branch_warehouse
        code = AUTOFLEX_WAREHOUSE_CODES.get(branch_warehouse.code)
        if not code:
            raise UserError(_("No regional Autoflex warehouse is mapped to %s.", branch_warehouse.display_name))
        warehouse = branch_warehouse.search([
            ("code", "=", code),
            ("company_id", "=", branch_warehouse.company_id.id),
            ("active", "=", True),
        ], limit=1)
        if not warehouse:
            raise UserError(_("The active Autoflex warehouse %s is missing for this company.", code))
        return warehouse


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _is_autoflex_stock_line(self):
        self.ensure_one()
        if self.display_type or self.product_id.type not in ("product", "consu"):
            return False
        category = self.product_id.categ_id.with_context(lang="en_US").sudo()
        while category and category.name != "Body Kits & Accessories Parts":
            category = category.parent_id
        return bool(category)

    def _prepare_procurement_values(self, group_id=False):
        values = super()._prepare_procurement_values(group_id=group_id)
        if self._is_autoflex_stock_line():
            warehouse = self.order_id.warehouse_id._get_autoflex_warehouse()
            values.update(warehouse_id=warehouse, route_ids=warehouse.delivery_route_id)
        return values


class WorkOrder(models.Model):
    _inherit = "car.work.order"

    def _get_service_material_warehouse(self, service, workshop=None):
        warehouse = self._get_branch_warehouse()
        workshop = (workshop or service.workshop_id).sudo()
        if workshop.code == "autoflex" or (
            not workshop.code and "autoflex" in (workshop.name or "").lower()
        ):
            return warehouse._get_autoflex_warehouse()
        return warehouse
