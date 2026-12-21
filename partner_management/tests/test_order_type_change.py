from odoo import Command
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOrderTypeChange(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer, cls.contract_customer = cls.env["res.partner"].create([
            {"name": "Car owner", "partner_type": "internal"},
            {"name": "Contract customer", "partner_type": "contract"},
        ])
        brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Test brand"})
        model = cls.env["fleet.vehicle.model"].create({
            "name": "Test model",
            "brand_id": brand.id,
        })
        cls.car = cls.env["fleet.vehicle"].create({
            "vin_sn": "ORDERTYPETEST01",
            "model_id": model.id,
            "partner_id": cls.customer.id,
        })
        cls.products = cls.env["product.product"].create([
            {"name": "Test product", "detailed_type": "product"},
            {"name": "Test service", "detailed_type": "service"},
        ])

    def _make_internal_order(self):
        return self.env["sale.order"].create({
            "partner_id": self.customer.id,
            "order_type": "intern",
            "vehicle_id": self.car.id,
            "order_line": [Command.create({"product_id": product.id}) for product in self.products],
        })

    def _line_values(self, order):
        order.flush_recordset()
        order.order_line.flush_recordset()
        order.invalidate_recordset(["order_line"])
        order.order_line.invalidate_recordset()
        return order.order_line.sorted("id").read([
            "product_id", "name", "product_uom_qty", "product_uom", "price_unit", "discount",
        ])

    def test_change_to_external_from_form(self):
        order = self._make_internal_order()
        lines = self._line_values(order)
        form = Form(order)
        form.order_type = "extern"
        self.assertEqual(len(form.order_line), 2)
        form.save()

        self.assertEqual(order.order_type, "extern")
        self.assertEqual(self._line_values(order), lines)

    def test_change_to_contract_from_form(self):
        order = self._make_internal_order()
        lines = self._line_values(order)
        replacement_car = self.env["fleet.vehicle"].create({
            "vin_sn": "ORDERTYPETEST02",
            "model_id": self.car.model_id.id,
            "partner_id": self.customer.id,
        })
        form = Form(order)
        form.order_type = "contract"
        self.assertFalse(form.vehicle_id)
        self.assertEqual(len(form.order_line), 2)
        form.partner_id = self.contract_customer
        form.subordinate_id = self.customer
        form.vehicle_id = replacement_car
        form.save()

        self.assertEqual(order.order_type, "contract")
        self.assertEqual(order.vehicle_id, replacement_car)
        self.assertEqual(self._line_values(order), lines)
