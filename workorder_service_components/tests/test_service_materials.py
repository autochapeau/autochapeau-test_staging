from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.regional_stock import AUTOFLEX_WAREHOUSE_CODES


@tagged("post_install", "-at_install")
class TestServiceMaterials(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True, mail_create_nosubscribe=True))
        cls.unit = cls.env.ref("uom.product_uom_unit")
        cls.dozens = cls.env.ref("uom.product_uom_dozen")
        cls.branch = cls.env["hr.department"].create({"name": "Material test branch", "department_type": "branche"})
        cls.warehouse = cls.env["stock.warehouse"].create({
            "name": "Material test warehouse", "code": "MATT", "branch_id": cls.branch.id,
            "company_id": cls.env.company.id,
        })
        cls.staff = cls.env["hr.employee"].create({"name": "Material technician", "is_technician": True, "branch_id": cls.branch.id})
        cls.customer = cls.env["res.partner"].create({"name": "Material test customer"})
        brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Material test brand"})
        model = cls.env["fleet.vehicle.model"].create({"name": "Material test car", "brand_id": brand.id})
        cls.vehicle = cls.env["fleet.vehicle"].create({
            "model_id": model.id, "license_plate": "MAT-TEST", "vin_sn": "MATERIALSTEST0001",
        })
        cls.material_brand = cls.env["car.material.brand"].create({"name": "Test material manufacturer"})
        cls.env = cls.env(context=dict(cls.env.context, default_material_brand_id=cls.material_brand.id))
        cls.service = cls.env["product.product"].create({"name": "Film installation test", "detailed_type": "service"})
        cls.film = cls.env["product.product"].create({"name": "Film material test", "detailed_type": "product", "uom_id": cls.unit.id, "uom_po_id": cls.unit.id})
        cls.liquid = cls.env["product.product"].create({"name": "Liquid material test", "detailed_type": "product", "uom_id": cls.unit.id, "uom_po_id": cls.unit.id})
        cls.right = cls.env["car.part"].create({"name": "Right door test"})
        cls.left = cls.env["car.part"].create({"name": "Left door test"})
        cls.right_config = cls.env["car.service.part"].create({
            "part_id": cls.right.id, "service_id": cls.service.id,
            "component_ids": [Command.create({"product_id": cls.film.id, "quantity": 2}),
                              Command.create({"product_id": cls.liquid.id, "quantity": 1})],
        })
        cls.left_config = cls.env["car.service.part"].create({
            "part_id": cls.left.id, "service_id": cls.service.id,
            "component_ids": [Command.create({"product_id": cls.film.id, "quantity": 3})],
        })
        cls.env["stock.quant"]._update_available_quantity(cls.film, cls.warehouse.lot_stock_id, 100)
        cls.env["stock.quant"]._update_available_quantity(cls.liquid, cls.warehouse.lot_stock_id, 100)

    def _order(self, services=None, products=None, branch=None):
        return self.env["car.work.order"].create({
            "partner_id": self.customer.id, "vehicle_id": self.vehicle.id,
            "branch_id": (branch or self.branch).id, "company_id": self.env.company.id,
            "service_ids": [Command.create({"product_id": service.id, "staff_ids": [Command.set(self.staff.ids)]})
                            for service in (services or self.service)],
            "product_ids": products or [],
        })

    def _start(self, order):
        # Exercise the actual delivery builder separately from the unrelated
        # appointment/check-in validation in action_confirm.
        order.picking_id = order._create_delivery_picking()
        order.state = "confirmed"
        order.action_start_materials()

    def _available(self, product):
        return self.env["stock.quant"]._get_available_quantity(product, self.warehouse.lot_stock_id)

    @patch.dict(AUTOFLEX_WAREHOUSE_CODES, {"ZRY1W": "ZCAFW"}, clear=True)
    def test_riyadh_autoflex_mixed_sale_and_service_issue(self):
        company = self.env.company
        if not company.chart_template:
            template = self.env["account.chart.template"]
            template.try_loading(template._guess_chart_template(company.country_id), company, install_demo=False)
        self.warehouse.code = "ZRY1W"
        regional = self.env["stock.warehouse"].create({"name": "Central Autoflex QA", "code": "ZCAFW"})
        root_category = self.env["product.category"].create({"name": "Body Kits & Accessories Parts"})
        category = self.env["product.category"].create({"name": "Accessories", "parent_id": root_category.id})
        accessory = self.env["product.product"].create({
            "name": "Autoflex accessory", "categ_id": category.id, "detailed_type": "product",
            "invoice_policy": "order",
        })
        workshop = self.env["car.workshop"].create({"name": "Autoflex", "code": "autoflex"})
        self.service.workshop_id = workshop
        Quant = self.env["stock.quant"]
        for product, quantity in [(accessory, 10), (self.film, 5), (self.liquid, 1)]:
            Quant._update_available_quantity(product, regional.lot_stock_id, quantity)
        analytic = self.env["account.analytic.account"].create({
            "name": "Riyadh", "plan_id": self.env["account.analytic.plan"].create({"name": "Branches"}).id,
        })
        distribution = {str(analytic.id): 100}
        SaleOrder = self.env["sale.order"]
        sale = SaleOrder.create({
            "partner_id": self.customer.id,
            "order_type": "intern",
            "vehicle_id": self.vehicle.id,
            "warehouse_id": self.warehouse.id,
            **({"branch_id": self.branch.id} if "branch_id" in SaleOrder._fields else {}),
            "order_line": [Command.create({
                "product_id": product.id, "product_uom_qty": 1, "price_unit": 100,
                "analytic_distribution": distribution,
            }) for product in (accessory | self.liquid | self.service)],
        })
        salesperson, team = sale.user_id, sale.team_id
        sale.action_confirm()
        accessory_line = sale.order_line.filtered(lambda line: line.product_id == accessory)
        regular_line = sale.order_line.filtered(lambda line: line.product_id == self.liquid)
        delivery = accessory_line.move_ids.picking_id
        self.assertEqual(delivery.location_id, regional.lot_stock_id)
        self.assertEqual(regular_line.move_ids.location_id, self.warehouse.lot_stock_id)
        self.assertEqual(sale.warehouse_id, self.warehouse)
        self.assertEqual((sale.user_id, sale.team_id), (salesperson, team))
        invoice = sale._create_invoices()
        if "branch_id" in invoice._fields:
            self.assertEqual(invoice.branch_id, self.branch)
        accessory_invoice_line = invoice.invoice_line_ids.filtered(lambda line: line.product_id == accessory)
        self.assertEqual(accessory_invoice_line.analytic_distribution, distribution)
        delivery.move_ids.picked = True
        delivery.button_validate()
        self.assertEqual(delivery.state, "done")
        self.assertEqual(Quant._get_available_quantity(accessory, regional.lot_stock_id), 9)

        regular_service = self.env["product.product"].create({
            "name": "Autochapeau service", "detailed_type": "service",
        })
        self.env["car.service.part"].create({
            "part_id": self.right.id, "service_id": regular_service.id,
            "component_ids": [Command.create({"product_id": self.film.id, "quantity": 1})],
        })
        work = self._order(services=self.service | regular_service, products=[
            Command.create({"product_id": accessory.id, "quantity": 1}),
        ])
        work.sale_order_id = sale
        self._start(work)
        self.assertIn(accessory, work.product_ids.product_id)
        self.assertNotIn(accessory, work.picking_id.move_ids.product_id)
        flex_task = work.service_ids.filtered(lambda task: task.product_id == self.service)
        regular_task = work.service_ids - flex_task
        self.assertEqual(work.product_ids.filtered(
            lambda line: line.source_task_id == flex_task).availability_warehouse_id, regional)
        self.assertFalse(any(work.product_ids.mapped("material_stock_shortage")))
        work.action_finish_materials()
        self.assertEqual(flex_task.material_picking_id.location_id, regional.lot_stock_id)
        self.assertEqual(regular_task.material_picking_id.location_id, self.warehouse.lot_stock_id)
        self.assertEqual(Quant._get_available_quantity(self.film, regional.lot_stock_id), 0)
        self.assertEqual(self._available(self.film), 99)

    def test_autoflex_regional_warehouse_map(self):
        self.assertEqual(AUTOFLEX_WAREHOUSE_CODES, {
            "RY1WH": "CAFWH", "RY2WH": "CAFWH", "KHWH": "EAFWH",
            "DAWH": "EAFWH", "JEWH": "WAFWH",
        })
        test_codes = {
            "ZRY1W": "ZCAFW", "ZRY2W": "ZCAFW", "ZKHWH": "ZEAFW",
            "ZDAWH": "ZEAFW", "ZJEWH": "ZWAFW",
        }
        Warehouse = self.env["stock.warehouse"]
        with patch.dict(AUTOFLEX_WAREHOUSE_CODES, test_codes, clear=True):
            regional = {
                code: Warehouse.create({"name": code, "code": code})
                for code in ("ZCAFW", "ZEAFW", "ZWAFW")
            }
            for branch_code, stock_code in test_codes.items():
                with self.subTest(branch=branch_code):
                    self.warehouse.code = branch_code
                    self.assertEqual(self.warehouse._get_autoflex_warehouse(), regional[stock_code])
            regional["ZWAFW"].active = False
            with self.assertRaisesRegex(UserError, "ZWAFW"):
                self.warehouse._get_autoflex_warehouse()

    def _linear_film_recipe(self, category_only=False):
        category = self._categorized_materials()
        self.service.service_part_ids.component_ids.unlink()
        category_uom = self.env['uom.category'].create({'name': 'QA Film Length'})
        metre = self.env['uom.uom'].create({'name': 'M', 'category_id': category_uom.id,
            'uom_type': 'reference', 'rounding': .0001})
        inch = self.env['uom.uom'].create({'name': 'In', 'category_id': category_uom.id,
            'uom_type': 'smaller', 'factor': 1 / .0254, 'rounding': .0001})
        self.film.write({'uom_id': metre.id, 'uom_po_id': metre.id, 'film_width_in': 60, 'roll_length_m': 30})
        recipe = self.env['car.bom'].create({'service_part_id': self.right_config.id,
            'material_category_id': category.id, 'product_id': False if category_only else self.film.id,
            'product_uom_id': inch.id, 'usage_mode': 'roll', 'standard_length_in': 65,
            'standard_width_in': 36, 'quantity': 1})
        return recipe, metre, inch

    def test_tinting_pdf_equivalent_length_examples_and_roll_metadata(self):
        _, metre, inch = self._linear_film_recipe()
        line = self._order().product_ids
        self.assertEqual(line.used_uom_id, inch)
        for length, width, expected in [(65, 36, 39), (42, 22, 15.4), (50, 30, 25), (45, 60, 45)]:
            self.assertAlmostEqual(line._film_quantity(length, width), expected, places=4)
        self.assertAlmostEqual(line._film_quantity(40, 20), 13.3334, places=4)
        self.assertAlmostEqual(line._film_used_length_m(), .9906, places=6)
        self.film.roll_length_m = 15
        line.product_id = self.film
        self.assertEqual(line.quantity, 39)
        self.assertEqual(line.used_uom_id, inch)

    def test_tinting_stock_issue_converts_inches_to_metres_once(self):
        _, metre, inch = self._linear_film_recipe()
        order = self._order()
        self._start(order)
        before = self._available(self.film)
        order.action_finish_materials()
        line = order.product_ids
        self.assertEqual(line.material_move_id.product_uom, inch)
        self.assertAlmostEqual(before - self._available(self.film), .9906, places=4)
        self.assertAlmostEqual(order.material_used_length_m, .9906, places=6)
        order.service_ids.action_finish()
        self.assertAlmostEqual(before - self._available(self.film), .9906, places=4)

    def test_tinting_manual_zero_survives_finish_and_updates_totals(self):
        self._linear_film_recipe()
        order = self._order()
        self._start(order)
        line = order.product_ids
        line.quantity = 0
        self.assertTrue(line.quantity_manual)
        self.assertEqual(order.material_used_length_m, 0)
        self.assertEqual(order.material_used_area_m2, 0)
        before = self._available(self.film)
        order.action_finish_materials()
        self.assertEqual(self._available(self.film), before)
        self.assertFalse(line.material_move_id)

    def test_tinting_manual_usage_converts_units_and_dimensions_reset_override(self):
        _, metre, inch = self._linear_film_recipe()
        line = self._order().product_ids
        line.quantity = 10
        self.assertTrue(line.quantity_manual)
        line.used_uom_id = metre
        self.assertAlmostEqual(line.quantity, .254)
        self.assertTrue(line.quantity_manual)
        line.actual_length_in = 60
        self.assertFalse(line.quantity_manual)
        self.assertAlmostEqual(line.quantity, .9144)

    def test_tinting_width_excess_is_visible_nonblocking_warning(self):
        recipe, _, _ = self._linear_film_recipe()
        recipe.standard_width_in = 65
        line = self._order().product_ids
        line.actual_width_in = 65
        self.assertIn('roll width', line.dimension_warning)
        self.assertGreater(line.quantity, 0)

    def test_tinting_category_brand_choices_and_rpc_validation(self):
        recipe, _, _ = self._linear_film_recipe(category_only=True)
        unrelated = self.env['car.material.brand'].create({'name': 'Unrelated category brand'})
        other_cat = self.env['product.category'].create({'name': 'Other materials'})
        self.env['product.product'].create({'name': 'Other category stock', 'detailed_type': 'product',
            'categ_id': other_cat.id, 'material_brand_id': unrelated.id})
        line = self._order().product_ids
        self.assertIn(self.material_brand, line.available_brand_ids)
        self.assertNotIn(unrelated, line.available_brand_ids)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            line.material_brand_id = unrelated

    def test_tinting_category_selection_form_preserves_inches(self):
        _, metre, inch = self._linear_film_recipe(category_only=True)
        order = self._order()
        self._start(order)
        with Form(order, view='work_orders.car_work_order_view_form') as form:
            with form.product_ids.edit(0) as row:
                row.material_brand_id = self.material_brand
                row.product_id = self.film
        self.assertEqual(order.product_ids.used_uom_id, inch)
        self.assertEqual(order.product_ids.quantity, 39)

    def test_tinting_preparer_form_preserves_unit_and_manual_zero(self):
        _, metre, inch = self._linear_film_recipe(category_only=True)
        order = self._order()
        order.write({'material_preparation_enabled': True, 'state': 'confirmed'})
        line = order.product_ids
        preparer = new_test_user(self.env(context=dict(self.env.context, no_reset_password=True)),
            login='tinting_material_preparer', groups='workorder_service_components.group_workshop_material_preparer')
        self.warehouse.workshop_preparer_ids = preparer
        request = self.env['car.workshop.preparation'].create({
            'workorder_id': order.id, 'task_id': line.source_task_id.id, 'service_id': line.service_id.id,
            'company_id': order.company_id.id, 'user_ids': [Command.link(preparer.id)],
            'line_ids': [Command.create({'material_line_id': line.id})],
        }).with_user(preparer)
        self.assertIn(self.material_brand, request.line_ids.available_brand_ids)
        with Form(request, view='workorder_service_components.workshop_material_preparation_form') as form:
            with form.line_ids.edit(0) as row:
                row.material_brand_id = self.material_brand
                row.product_id = self.film
                self.assertEqual(row.used_uom_id, inch)
                self.assertEqual(row.quantity, 39)
        self.assertFalse(line.quantity_manual)
        with Form(request, view='workorder_service_components.workshop_material_preparation_form') as form:
            with form.line_ids.edit(0) as row:
                row.quantity = 0
        self.assertEqual(line.quantity, 0)
        self.assertTrue(line.quantity_manual)

    def test_part_snapshots_and_actual_usage_consumed_once(self):
        order = self._order()
        self.assertEqual(len(order.product_ids), 3)
        self.assertEqual(set(order.product_ids.part_id.ids), set((self.right | self.left).ids))
        self._start(order)
        self.assertFalse(order.picking_id.move_ids)
        right_film = order.product_ids.filtered(lambda line: line.part_id == self.right and line.product_id == self.film)
        right_film.quantity = 4
        order.action_finish_materials()
        self.assertEqual(self._available(self.film), 93)
        self.assertEqual(self._available(self.liquid), 99)
        self.assertEqual(order.material_picking_ids.state, "done")
        self.assertEqual(order.service_ids.state, "quality")
        self.assertTrue(order.materials_finished)
        order.service_ids.action_finish()
        self.assertEqual(self._available(self.film), 93)
        self.assertEqual(len(order.material_picking_ids), 1)
        with self.assertRaises(UserError):
            right_film.quantity = 5

    def test_existing_bom_lines_are_adopted_without_duplicates(self):
        products = [Command.create({"service_id": self.service.id, "product_id": bom.product_id.id,
                                    "quantity": bom.quantity}) for bom in self.service.bom_ids]
        order = self._order(products=products)
        order._sync_part_materials()
        self.assertEqual(len(order.product_ids), 3)
        self.assertTrue(all(order.product_ids.mapped("source_task_id")))
        self.assertEqual(len(order.product_ids.source_component_id), 3)

    def test_same_service_twice_keeps_two_material_sets(self):
        order = self._order(services=[self.service, self.service])
        self.assertEqual(len(order.product_ids), 6)
        self._start(order)
        order.action_finish_materials()
        self.assertEqual(self._available(self.film), 90)
        self.assertEqual(len(order.material_picking_ids), 2)

    def test_insufficient_stock_rolls_back_finish(self):
        order = self._order()
        order.product_ids.filtered(lambda line: line.product_id == self.film)[:1].quantity = 200
        self._start(order)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.action_finish_materials()
        self.assertEqual(order.service_ids.state, "progress")
        self.assertFalse(order.material_picking_ids)
        self.assertEqual(self._available(self.film), 100)

    def test_units_are_converted_and_manual_products_stay_on_original_delivery(self):
        order = self._order(products=[Command.create({"product_id": self.liquid.id, "quantity": 2})])
        film_lines = order.product_ids.filtered(lambda line: line.product_id == self.film)
        film_lines[:1].write({"quantity": 1, "used_uom_id": self.dozens.id})
        self._start(order)
        self.assertEqual(len(order.picking_id.move_ids), 1)
        self.assertEqual(order.picking_id.move_ids.product_uom_qty, 2)
        order.action_finish_materials()
        self.assertEqual(self._available(self.film), 85)
        self.assertEqual(order.picking_id.state, "draft")

    def test_zero_usage_does_not_issue_material(self):
        order = self._order()
        order.product_ids.quantity = 0
        self._start(order)
        order.action_finish_materials()
        self.assertTrue(order.materials_finished)
        self.assertFalse(order.material_picking_ids)
        self.assertEqual(self._available(self.film), 100)

    def test_lot_selection_and_consumption(self):
        self.film.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "MAT-LOT", "product_id": self.film.id, "company_id": self.env.company.id})
        self.env["stock.quant"]._update_available_quantity(self.film, self.warehouse.lot_stock_id, 10, lot_id=lot)
        order = self._order()
        self._start(order)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.action_finish_materials()
        order.product_ids.filtered(lambda line: line.product_id == self.film).lot_id = lot
        order.action_finish_materials()
        move_lines = order.material_picking_ids.move_line_ids.filtered(lambda line: line.product_id == self.film)
        self.assertEqual(move_lines.lot_id, lot)
        self.assertEqual(sum(move_lines.mapped("quantity")), 5)

    def test_rework_does_not_repeat_original_issue(self):
        order = self._order()
        self._start(order)
        order.action_finish_materials()
        task = order.service_ids
        task.state = "waiting"
        task.action_start()
        task.action_finish()
        self.assertEqual(self._available(self.film), 95)
        self.assertEqual(len(order.material_picking_ids), 1)

    def test_invalid_material_and_unit_are_rejected(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.right_config.component_ids[:1].quantity = -1
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.right_config.component_ids[:1].product_id = self.service
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.right_config.component_ids[:1].product_uom_id = self.env.ref("uom.product_uom_meter")

    def test_issue_flags_cannot_be_forged(self):
        order = self._order()
        with self.assertRaises(UserError):
            order.service_ids.materials_issued = True

    def test_template_part_form_defaults_single_variant(self):
        template = self.service.product_tmpl_id
        roof = self.env["car.part"].create({"name": "Roof test"})
        with Form(self.env["car.service.part"].with_context(default_product_tmpl_id=template.id),
                  view="workorder_service_components.service_part_form") as form:
            form.part_id = roof
            with form.component_ids.new() as material:
                material.product_id = self.liquid
                material.quantity = 2
        part = form.record
        self.assertEqual(part.service_id, self.service)
        self.assertEqual(part.component_ids.service_id, self.service)
        self.assertIn(part, template.service_part_ids)

    def test_finish_requires_start_and_confirm(self):
        order = self._order()
        with self.assertRaises(UserError):
            order.action_start_materials()
        with self.assertRaises(UserError):
            order.service_ids.action_finish()
        self.assertEqual(self._available(self.film), 100)

    def test_changing_draft_service_removes_obsolete_snapshot(self):
        order = self._order()
        other = self.env["product.product"].create({"name": "Another service", "detailed_type": "service"})
        order.write({"service_ids": [Command.update(order.service_ids.id, {"product_id": other.id})]})
        self.assertFalse(order.product_ids)

    def test_draft_service_can_be_removed_with_its_snapshot(self):
        order = self._order()
        order.write({"service_ids": [Command.delete(order.service_ids.id)]})
        self.assertFalse(order.product_ids)

    def test_legacy_draft_delivery_is_rebuilt_before_consumption(self):
        order = self._order()
        order.product_ids.write({"source_task_id": False})
        # Simulate the delivery created by the previous module version.
        order.picking_id = order._create_delivery_picking()
        self.assertEqual(len(order.picking_id.move_ids), 3)
        order.state = "confirmed"
        order.action_start_materials()
        self.assertFalse(order.picking_id.move_ids)
        order.action_finish_materials()
        self.assertEqual(self._available(self.film), 95)

    def test_serial_consumption_uses_selected_serial(self):
        serial_product = self.env["product.product"].create({
            "name": "Serial test material", "detailed_type": "product", "tracking": "serial",
        })
        serial = self.env["stock.lot"].create({"name": "MAT-SERIAL", "product_id": serial_product.id, "company_id": self.env.company.id})
        self.env["stock.quant"]._update_available_quantity(serial_product, self.warehouse.lot_stock_id, 1, lot_id=serial)
        self.right_config.component_ids = [Command.create({"product_id": serial_product.id, "quantity": 1})]
        order = self._order()
        order.product_ids.filtered(lambda line: line.product_id == serial_product).lot_id = serial
        self._start(order)
        order.action_finish_materials()
        self.assertEqual(order.material_picking_ids.move_line_ids.filtered(lambda line: line.product_id == serial_product).lot_id, serial)

    def test_actual_confirmation_then_finish(self):
        slot = self.env["car.appointment.slot"].create({
            "date": "2099-01-15", "start_hour": 9, "duration": 1, "capacity": 5,
        })
        checkin = self.env["car.checkin"].create({
            "partner_id": self.customer.id, "vehicle_id": self.vehicle.id,
            "branch_id": self.branch.id, "state": "done",
        })
        appointment = self.env["car.appointment"].create({
            "appointment_slot_id": slot.id, "partner_id": self.customer.id,
            "vehicle_id": self.vehicle.id, "branch_id": self.branch.id, "car_checkin_id": checkin.id,
        })
        order = self._order()
        saved_lines = order.product_ids
        order.appointment_id = appointment
        order.action_confirm()
        self.assertEqual(order.state, "confirmed")
        self.assertTrue(order.material_preparation_enabled)
        self.assertEqual(order.product_ids, saved_lines)
        self.assertFalse(order.picking_id)
        order.material_preparation_ids.action_mark_prepared()
        order.action_progress()
        order.service_ids.action_start()
        order.service_ids.action_finish()
        self.assertEqual(self._available(self.film), 95)

    def test_legacy_new_order_confirms_without_the_disallowed_default_brand(self):
        recipe = self._film_recipe()
        recipe.allowed_brand_ids = self.material_brand
        order = self._order()
        order.product_ids.unlink()
        slot = self.env["car.appointment.slot"].create({
            "date": "2099-01-16", "start_hour": 9, "duration": 1, "capacity": 5,
        })
        checkin = self.env["car.checkin"].create({
            "partner_id": self.customer.id, "vehicle_id": self.vehicle.id,
            "branch_id": self.branch.id, "state": "done",
        })
        order.appointment_id = self.env["car.appointment"].create({
            "appointment_slot_id": slot.id, "partner_id": self.customer.id, "vehicle_id": self.vehicle.id,
            "branch_id": self.branch.id, "car_checkin_id": checkin.id,
        })
        self.film.material_brand_id = self.env["car.material.brand"].create({"name": "Unapproved legacy film"})
        approved = self.env["product.product"].create({
            "name": "Allowed legacy replacement", "detailed_type": "product",
            "material_brand_id": self.material_brand.id, "categ_id": self.film.categ_id.id,
            "uom_id": self.film.uom_id.id, "uom_po_id": self.film.uom_id.id,
            "film_width_in": 60, "roll_length_m": 15,
        })
        self.env["stock.quant"]._update_available_quantity(approved, self.warehouse.lot_stock_id, 1)
        manager = new_test_user(self.env(context=dict(self.env.context, no_reset_password=True)),
                                login="legacy_preparation_manager", groups="work_orders.group_workshop_manager")
        self.warehouse.write({
            "warehouse_assignment_ids": [Command.create({
                "user_id": manager.id, "level": "warehouse", "warehouse_access": "both",
            })],
            "workshop_material_manager_ids": [Command.link(manager.id)],
        })
        order = order.with_user(manager)
        with self.assertRaises(AccessError):
            order.material_preparation_enabled = True
        self.assertFalse(order.material_preparation_enabled)
        self.assertFalse(order.product_ids)

        # The normal form saves the assignment before the manager presses Confirm.
        order.write({"service_ids": [Command.update(order.service_ids.id, {"staff_ids": [Command.set(self.staff.ids)]})]})
        self.assertFalse(order.product_ids.product_id)
        order.action_confirm()
        self.assertEqual(order.state, "confirmed")
        self.assertTrue(order.material_preparation_enabled)
        self.assertFalse(order.product_ids.product_id)
        self.assertFalse(order.product_ids.material_brand_id)
        self.assertFalse(order.picking_id)
        self.assertEqual(self._available(approved), 1)

        request = order.material_preparation_ids
        self.assertEqual(request.line_ids.part_id, recipe.part_id)
        with self.assertRaises(UserError):
            order.action_progress()
        request.line_ids.write({"material_brand_id": self.material_brand.id, "product_id": approved.id})
        request.action_mark_prepared()
        order.action_progress()
        self.assertEqual(order.state, "progress")
        self.assertEqual(order.service_ids.state, "ready")
        self.assertEqual(self._available(approved), 1)

    def test_warehouse_responsibilities_share_and_revoke(self):
        user = new_test_user(self.env, login="warehouse_responsibility_test",
                             groups="work_orders.group_workshop_manager")
        action = self.warehouse.action_workshop_responsibilities()
        scopes = self.env["workshop.access.scope"].with_context(**action["context"])
        self.assertFalse(self.env.ref("work_orders.workshop_scope_menu").active)
        with self.assertRaises(AccessError):
            self.warehouse.with_user(user).action_workshop_responsibilities()
        before = self.warehouse.workshop_responsibility_ids
        form = Form(scopes)
        form.user_id = user
        form.level = "branch"
        record = form.save()
        self.assertEqual(record.branch_ids, self.branch)
        self.assertEqual(self.warehouse.workshop_responsibility_ids - before, record)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            record.copy()
        record.unlink()
        self.assertEqual(self.warehouse.workshop_responsibility_ids, before)
        form = Form(scopes)
        form.user_id = user
        form.level = "warehouse"
        form.warehouse_access = "orders"
        grant = form.save()
        self.assertEqual(grant.warehouse_id, self.warehouse)
        order = self._order()
        order.with_user(user).check_access_rule("write")
        with self.assertRaises(AccessError):
            order.service_ids.with_user(user).check_access_rule("write")
        grant.unlink()
        with self.assertRaises(AccessError):
            order.with_user(user).check_access_rule("write")

    def test_manager_can_finish_without_stock_administrator_access(self):
        user = new_test_user(self.env, login="material_test_manager", groups="work_orders.group_workshop_manager")
        self.warehouse.write({"warehouse_assignment_ids": [Command.create({
            "user_id": user.id, "level": "warehouse", "warehouse_access": "both",
        })]})
        self.staff.user_id = user
        order = self._order()
        self._start(order)
        self.assertFalse(user.has_group("stock.group_stock_user"))
        order.with_user(user).action_finish_materials()
        self.assertEqual(self._available(self.film), 95)

    def test_selected_lot_shortage_does_not_use_untracked_stock(self):
        self.film.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "MAT-LOW-LOT", "product_id": self.film.id, "company_id": self.env.company.id})
        self.env["stock.quant"]._update_available_quantity(self.film, self.warehouse.lot_stock_id, 1, lot_id=lot)
        order = self._order()
        order.product_ids.filtered(lambda line: line.product_id == self.film).lot_id = lot
        self._start(order)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.action_finish_materials()
        self.assertFalse(order.material_picking_ids)
        self.assertEqual(order.service_ids.state, "progress")

    def test_shortage_override_issues_full_consumption_on_selected_lot(self):
        self.warehouse.workshop_allow_stock_shortage_issue = True
        self.film.tracking = "lot"
        lots = self.env["stock.lot"].create([
            {"name": name, "product_id": self.film.id, "company_id": self.env.company.id}
            for name in ("SELECTED-LOT", "OTHER-LOT")
        ])
        selected_lot, other_lot = lots
        stock = self.env["stock.quant"]
        location = self.warehouse.lot_stock_id
        stock._update_available_quantity(self.film, location, -100)
        stock._update_available_quantity(self.film, location, 1, lot_id=selected_lot)
        stock._update_available_quantity(self.film, location, 100, lot_id=other_lot)
        order = self._order()
        order.product_ids.filtered(lambda line: line.product_id == self.film).lot_id = selected_lot
        self._start(order)
        order.action_finish_materials()
        move_lines = order.material_picking_ids.move_line_ids.filtered(lambda line: line.product_id == self.film)
        self.assertEqual(move_lines.lot_id, selected_lot)
        self.assertEqual(sum(move_lines.mapped("quantity")), 5)
        self.assertEqual(stock._get_available_quantity(
            self.film, location, lot_id=selected_lot, strict=True, allow_negative=True,
        ), -4)
        self.assertEqual(stock._get_available_quantity(self.film, location, lot_id=other_lot, strict=True), 100)

    def test_legacy_completed_delivery_does_not_issue_again(self):
        order = self._order()
        order.product_ids.write({"source_task_id": False})
        picking = order._create_delivery_picking()
        order.picking_id = picking
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked = True
        picking._action_done()
        self.assertEqual(self._available(self.film), 95)
        order.state = "confirmed"
        order.action_start_materials()
        self.assertTrue(order.service_ids.materials_issued)
        order.service_ids.action_finish()
        self.assertEqual(self._available(self.film), 95)
        self.assertFalse(order.material_picking_ids)

    def test_existing_material_can_be_grouped_without_copying_it(self):
        legacy = self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": self.liquid.id, "quantity": 2,
        })
        self.assertIn(legacy, self.service.ungrouped_component_ids)
        self.assertNotIn(self.right_config.component_ids[:1], self.service.ungrouped_component_ids)
        count = len(self.service.bom_ids)
        legacy.service_part_id = self.right_config
        self.service.invalidate_recordset(["ungrouped_component_ids"])
        self.assertNotIn(legacy, self.service.ungrouped_component_ids)
        self.assertIn(legacy, self.right_config.component_ids)
        self.assertEqual(len(self.service.bom_ids), count + 1)

    def test_ungrouped_materials_are_reference_only(self):
        legacy = self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": self.film.id, "quantity": 99,
        })
        order = self._order()
        self.assertIn(legacy, self.service.ungrouped_component_ids)
        self.assertIn(legacy, self.service.product_tmpl_id.ungrouped_component_ids)
        self.assertNotIn(legacy, self.service.bom_ids)
        self.assertEqual(len(order.product_ids), 3)
        self.assertNotIn(legacy, order.product_ids.source_component_id)
        self.assertEqual(sum(order.product_ids.mapped("suggested_qty")), 6)
        self.assertNotIn(legacy, order.service_ids._get_service_boms())
        order.service_ids._ensure_qa_items()
        self.assertNotIn(legacy, order.service_ids.qa_check_item_ids.bom_id)

    def test_deleting_configured_parts_does_not_reactivate_legacy_rows(self):
        legacy = self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": self.film.id, "quantity": 99,
        })
        existing_order = self._order()
        existing_ids = existing_order.product_ids.ids
        self.service.service_part_ids.unlink()
        self.assertTrue(legacy.exists())
        self.assertFalse(self.service.bom_ids)
        self.assertFalse(self._order().product_ids)
        self.assertEqual(existing_order.product_ids.ids, existing_ids)
        self.assertEqual(sum(existing_order.product_ids.mapped("quantity")), 6)

    def test_ungrouped_material_does_not_supply_manual_line_defaults(self):
        service = self.env["product.product"].create({
            "name": "Reference only service", "detailed_type": "service",
        })
        category = self.film.categ_id
        category.is_main_material_category = True
        self.env["car.bom"].create({
            "service_id": service.id, "product_id": self.film.id,
            "quantity": 99, "product_uom_id": self.dozens.id,
            "material_category_id": category.id,
        })
        order = self._order(services=service, products=[Command.create({
            "service_id": service.id, "product_id": self.film.id, "quantity": 1,
        })])
        line = order.product_ids
        self.assertEqual(len(line), 1)
        self.assertEqual(line.suggested_qty, 0)
        self.assertEqual(line.quantity, 1)
        self.assertEqual(line.used_uom_id, self.unit)
        self.assertFalse(line.material_category_id)
        self.assertFalse(line.source_component_id)

    def test_service_onchange_does_not_load_ungrouped_materials(self):
        self.service.service_part_ids.unlink()
        self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": self.film.id, "quantity": 99,
        })
        line = self.env["car.workorder.product"].new({"service_id": self.service.id})
        line._onchange_service_id_load_components()
        self.assertFalse(line.product_id)
        self.assertEqual(line.suggested_qty, 0)

    def test_ungrouped_reference_tables_are_readonly(self):
        for model, view in [
            ("product.product", "product.product_normal_form_view"),
            ("product.template", "product.product_template_only_form_view"),
        ]:
            arch = self.env[model].get_view(self.env.ref(view).id, "form")["arch"]
            fields = etree.fromstring(arch).xpath("//field[@name='ungrouped_component_ids']")
            self.assertTrue(fields)
            for field in fields:
                self.assertEqual(field.get("readonly"), "1")
                self.assertFalse(field.xpath("./tree[@editable]"))

    def test_appointment_only_loads_configured_materials(self):
        legacy = self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": self.film.id, "quantity": 99,
        })
        slot = self.env["car.appointment.slot"].create({
            "date": "2099-01-15", "start_hour": 9, "duration": 1, "capacity": 5,
            "is_available": True,
        })
        appointment = self.env["car.appointment"].create({
            "appointment_slot_id": slot.id, "partner_id": self.customer.id,
            "vehicle_id": self.vehicle.id, "branch_id": self.branch.id,
            "service_ids": [Command.create({"product_id": self.service.id})],
        })
        appointment.action_done()
        order = appointment.car_work_order_id
        self.assertTrue(order)
        self.assertEqual(len(order.product_ids), 3)
        self.assertNotIn(legacy, order.product_ids.source_component_id)
        self.assertEqual(sum(order.product_ids.mapped("suggested_qty")), 6)
        self.assertEqual(sum(order.product_ids.mapped("quantity")), 0)
        self.assertFalse(order.product_ids.product_id)

    def test_upsells_only_load_configured_materials(self):
        SaleOrder = self.env["sale.order"]
        methods = [(kind, getattr(SaleOrder, "_sync_%s_upsell_to_work_order" % kind, None))
                   for kind in ("contract", "extern")]
        if not any(method for kind, method in methods):
            self.skipTest("Upsell modules are not installed")
        reference_product = self.env["product.product"].create({
            "name": "Historical reference product", "detailed_type": "product",
        })
        self.env["car.bom"].create({
            "service_id": self.service.id, "product_id": reference_product.id, "quantity": 99,
        })
        empty_service = self.env["product.product"].create({
            "name": "Empty initial service", "detailed_type": "service",
        })
        agency = self.env["res.partner"].create({"name": "Material test agency"})
        agency_salesperson = self.env["res.partner"].create({
            "name": "Material test agency salesperson", "parent_id": agency.id,
        })
        for kind, method in methods:
            if not method:
                continue
            with self.subTest(upsell=kind):
                self.customer.partner_type = "contract"
                parent = SaleOrder.create({
                    "partner_id": self.customer.id, "order_type": kind, "vehicle_id": self.vehicle.id,
                    "agency_id": agency.id, "agency_salesperson_id": agency_salesperson.id,
                })
                order = self._order(services=empty_service)
                order.sale_order_id = parent
                upsell = SaleOrder.create({
                    "partner_id": self.customer.id, "related_sale_id": parent.id, "order_type": "intern",
                    "vehicle_id": self.vehicle.id,
                    "order_line": [Command.create({"product_id": self.service.id})],
                })
                getattr(upsell, "_sync_%s_upsell_to_work_order" % kind)()
                self.assertIn(self.service, order.service_ids.product_id)
                self.assertEqual(order.product_ids.product_id, self.film | self.liquid)
                self.assertNotIn(reference_product, order.product_ids.product_id)

    def test_combined_views_compile(self):
        for model, view in [
            ("product.product", "product.product_normal_form_view"),
            ("product.template", "product.product_template_only_form_view"),
            ("car.work.order", "work_orders.car_work_order_view_form"),
            ("car.service.part", "workorder_service_components.service_part_form"),
            ("car.service.component.batch", "workorder_service_components.service_component_batch_form"),
        ]:
            self.assertTrue(self.env[model].get_view(self.env.ref(view).id, "form")["arch"])

    def _categorized_materials(self):
        category = self.env["product.category"].create({"name": "Main films test", "is_main_material_category": True})
        child = self.env["product.category"].create({"name": "Child films test", "parent_id": category.id})
        grandchild = self.env["product.category"].create({"name": "Grandchild films test", "parent_id": child.id})
        self.film.categ_id = child
        self.liquid.categ_id = grandchild
        self.service.bom_ids.material_category_id = category
        return category

    def _batch_template(self):
        attribute = self.env["product.attribute"].create({"name": "Batch size test"})
        values = self.env["product.attribute.value"].create([
            {"name": name, "attribute_id": attribute.id} for name in ("Medium", "Large")
        ])
        return self.env["product.template"].create({
            "name": "Batch film service test", "detailed_type": "service",
            "attribute_line_ids": [Command.create({"attribute_id": attribute.id, "value_ids": [Command.set(values.ids)]})],
        })

    def _batch(self, template, category):
        return self.env["car.service.component.batch"].create({
            "product_tmpl_id": template.id, "service_ids": [Command.set(template.product_variant_ids.ids)],
            "part_id": self.right.id,
            "line_ids": [Command.create({"material_category_id": category.id, "product_id": self.film.id,
                                         "quantity": 4, "product_uom_id": self.unit.id})],
        })

    def test_batch_variants_independent_idempotent_and_existing_materials_kept(self):
        category = self._categorized_materials()
        template = self._batch_template()
        batch = self._batch(template, category)
        batch.action_apply()
        self.assertEqual(len(template.service_part_ids), 2)
        for variant in template.product_variant_ids:
            self.assertEqual(len(variant.bom_ids), 1)
            self.assertEqual(variant.bom_ids.material_category_id, category)
            self.assertEqual(variant.bom_ids.quantity, 4)
        self.env["car.bom"].create({"service_part_id": template.service_part_ids[0].id,
                                    "product_id": self.liquid.id, "quantity": 2})
        batch.line_ids.quantity = 6
        batch.action_apply()
        self.assertEqual(len(template.service_component_ids), 3)
        lines = template.service_component_ids.filtered(lambda line: line.product_id == self.film)
        lines[0].quantity = 7
        self.assertEqual(lines[1].quantity, 6)

    def test_batch_rejects_foreign_variant_without_partial_changes(self):
        category = self._categorized_materials()
        template = self._batch_template()
        batch = self._batch(template, category)
        batch.service_ids = self.service | template.product_variant_ids
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            batch.action_apply()
        self.assertFalse(template.service_part_ids)

    def test_batch_form_and_category_filter(self):
        category = self._categorized_materials()
        template = self._batch_template()
        with Form(self.env["car.service.component.batch"].with_context(default_product_tmpl_id=template.id),
                  view="workorder_service_components.service_component_batch_form") as form:
            form.part_ids.add(self.right)
            for service in template.product_variant_ids:
                form.service_ids.add(service)
            with form.line_ids.new() as line:
                line.material_category_id = category
                line.product_id = self.liquid
                line.quantity = 3
                self.assertEqual(line.product_uom_id, self.unit)
        form.record.action_apply()
        self.assertEqual(len(template.service_component_ids), 2)

    def test_configuration_rejects_material_outside_category(self):
        category = self._categorized_materials()
        other = self.env["product.product"].create({"name": "Outside material test", "detailed_type": "product"})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.right_config.component_ids[0].product_id = other
        batch = self._batch(self._batch_template(), category)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            batch.line_ids.product_id = other

    def test_replacement_in_confirmed_and_progress_issues_actual_substitute(self):
        category = self._categorized_materials()
        order = self._order()
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        self.assertEqual(line.material_category_id, category)
        source = line.source_component_id
        order.picking_id = order._create_delivery_picking()
        order.state = "confirmed"
        line.product_id = self.liquid
        self.assertEqual(line.suggested_qty, 2)
        self.assertEqual(line.quantity, 2)
        order.action_start_materials()
        line.product_id = self.film
        line.product_id = self.liquid
        self.assertEqual(line.source_component_id, source)
        self.assertEqual(line.service_id, self.service)
        self.assertEqual(line.part_id, self.right)
        order.action_finish_materials()
        self.assertEqual(line.material_move_id.product_id, self.liquid)
        self.assertEqual(self._available(self.film), 97)
        self.assertEqual(self._available(self.liquid), 97)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.product_id = self.film
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.material_category_id = False

    def test_replacement_rejects_other_category_and_category_tampering(self):
        self._categorized_materials()
        order = self._order()
        self._start(order)
        line = order.product_ids[0]
        other = self.env["product.product"].create({"name": "Other category test", "detailed_type": "product"})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.product_id = other
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.material_category_id = other.categ_id
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.service_id = other

    def test_replacement_clears_lot_and_updates_unit(self):
        self._categorized_materials()
        self.film.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "Old replacement lot", "product_id": self.film.id, "company_id": self.env.company.id})
        order = self._order()
        self._start(order)
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        line.lot_id = lot
        replacement = self.env["product.product"].create({
            "name": "Length replacement test", "detailed_type": "product", "categ_id": self.liquid.categ_id.id,
            "uom_id": self.env.ref("uom.product_uom_meter").id,
            "uom_po_id": self.env.ref("uom.product_uom_meter").id,
        })
        line.product_id = replacement
        self.assertFalse(line.lot_id)
        self.assertEqual(line.used_uom_id, replacement.uom_id)

    def test_explicit_replacement_lot_is_validated_and_retained(self):
        self._categorized_materials()
        self.liquid.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "Replacement lot test", "product_id": self.liquid.id, "company_id": self.env.company.id})
        order = self._order()
        self._start(order)
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        line.write({"product_id": self.liquid.id, "lot_id": lot.id})
        self.assertEqual(line.lot_id, lot)
        line.write({"product_id": self.liquid.id, "quantity": 4})
        self.assertEqual(line.lot_id, lot)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.write({"product_id": self.film.id, "lot_id": lot.id})

    def test_draft_resync_does_not_restore_replaced_product(self):
        self._categorized_materials()
        order = self._order()
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        line.product_id = self.liquid
        order._sync_part_materials()
        order._sync_part_materials()
        self.assertEqual(len(order.product_ids), 3)
        self.assertEqual(line.product_id, self.liquid)

    def test_legacy_product_lock_and_tags_preserved(self):
        order = self._order()
        self._start(order)
        line = order.product_ids[0]
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.product_id = self.liquid
        draft = self._order()
        tag = self.env["product.tag"].create({"name": "Legacy restricted test"})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            draft.product_ids[0].tag_id = tag

    def test_categorized_replacement_uses_category_instead_of_legacy_tag(self):
        self._categorized_materials()
        tag = self.service.service_tag_id
        self.film.product_tag_ids = tag
        order = self._order()
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        self.assertEqual(line.tag_id, tag)
        self._start(order)
        line.product_id = self.liquid
        self.assertEqual(line.product_id, self.liquid)

    def test_workshop_manager_can_batch_configure_and_replace_before_issue(self):
        category = self._categorized_materials()
        user = new_test_user(self.env, login="material_batch_manager", groups="work_orders.group_workshop_manager")
        self.warehouse.write({"warehouse_assignment_ids": [Command.create({
            "user_id": user.id, "level": "warehouse", "warehouse_access": "both",
        })]})
        self.staff.user_id = user
        template = self._batch_template()
        batch = self._batch(template, category)
        batch.with_user(user).action_apply()
        self.assertEqual(len(template.service_part_ids), 2)
        order = self._order()
        self._start(order)
        line = order.product_ids.filtered(lambda item: item.product_id == self.film)[0]
        line.with_user(user).product_id = self.liquid
        order.with_user(user).action_finish_materials()
        self.assertEqual(line.material_move_id.product_id, self.liquid)

    def test_batch_rejects_ordinary_user(self):
        category = self._categorized_materials()
        user = new_test_user(self.env, login="material_batch_reader", groups="base.group_user")
        batch = self._batch(self._batch_template(), category)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            batch.with_user(user).action_apply()

    def test_replacement_form_preserves_quantities_and_source(self):
        self._categorized_materials()
        order = self._order()
        self._start(order)
        with Form(order, view="work_orders.car_work_order_view_form") as form:
            # Products occur twice in the combined form (draft and confirmed).
            # Form resolves the editable list for the current order state.
            with form.product_ids.edit(0) as line:
                original_quantity = line.quantity
                original_suggested = line.suggested_qty
                line.product_id = self.liquid
                self.assertEqual(line.quantity, original_quantity)
                self.assertEqual(line.suggested_qty, original_suggested)
        self.assertEqual(order.product_ids[0].product_id, self.liquid)

    def test_replacement_shortage_rolls_back_finish(self):
        self._categorized_materials()
        order = self._order()
        self._start(order)
        replacement = self.env["product.product"].create({
            "name": "Unavailable substitute test", "detailed_type": "product", "categ_id": self.film.categ_id.id,
        })
        line = order.product_ids[0]
        line.product_id = replacement
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.action_finish_materials()
        self.assertEqual(order.service_ids.state, "progress")
        self.assertFalse(order.service_ids.materials_issued)
        self.assertFalse(order.material_picking_ids)
        self.assertEqual(self._available(self.film), 100)

    def test_batch_requires_marked_category_and_rejects_duplicate_input(self):
        category = self._categorized_materials()
        template = self._batch_template()
        batch = self._batch(template, category)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            batch.line_ids.material_category_id = self.film.categ_id
        batch.line_ids = [Command.create({"material_category_id": category.id, "product_id": self.film.id,
                                          "quantity": 2, "product_uom_id": self.unit.id})]
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            batch.action_apply()
        self.assertFalse(template.service_part_ids)

    def test_branch_availability_excludes_reservations_and_other_warehouses(self):
        other_branch = self.env["hr.department"].create({"name": "Other stock branch", "department_type": "branche"})
        other = self.env["stock.warehouse"].create({"name": "Other stock warehouse", "code": "AVOT", "branch_id": other_branch.id})
        shelf = self.env["stock.location"].create({"name": "Material shelf", "usage": "internal", "location_id": self.warehouse.lot_stock_id.id})
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(self.film, other.lot_stock_id, 500)
        Quant._update_available_quantity(self.film, shelf, 7)
        Quant._update_reserved_quantity(self.film, self.warehouse.lot_stock_id, 15)
        order = self._order()
        lines = order.product_ids.filtered(lambda line: line.product_id == self.film)
        self.assertEqual(lines.mapped("branch_available_qty"), [92, 92])
        self.assertEqual(lines.availability_warehouse_id, self.warehouse)
        self.assertFalse(any(lines.mapped("material_stock_shortage")))
        order.branch_id = other_branch
        self.assertEqual(lines.mapped("branch_available_qty"), [500, 500])
        self.assertEqual(lines.availability_warehouse_id, other)

    def test_branch_warning_totals_repeated_parts_and_does_not_reserve(self):
        self.env["stock.quant"]._update_available_quantity(self.film, self.warehouse.lot_stock_id, -96)
        order = self._order()
        lines = order.product_ids.filtered(lambda line: line.product_id == self.film)
        self.assertEqual(lines.mapped("branch_available_qty"), [4, 4])
        self.assertTrue(all(lines.mapped("material_stock_shortage")))
        message = lines[0]._onchange_warn_branch_stock()["warning"]
        self.assertEqual(message["title"], "Insufficient Material Stock")
        self.assertIn(self.warehouse.name, message["message"])
        self.assertIn("5.00", message["message"])
        self.assertEqual(self._available(self.film), 4)
        lines[1].quantity = 1
        self.assertFalse(any(lines.mapped("material_stock_shortage")))
        self.assertFalse(lines[0]._onchange_warn_branch_stock())

    def test_branch_availability_unit_conversion(self):
        order = self._order()
        line = order.product_ids.filtered(lambda line: line.product_id == self.film)[0]
        line.write({"used_uom_id": self.dozens.id, "quantity": 8})
        self.assertAlmostEqual(line.branch_available_qty, 100 / 12, places=2)
        self.assertFalse(line.material_stock_shortage)  # 96 + 3 units.
        line.quantity = 9
        self.assertTrue(line.material_stock_shortage)
        self.assertIn(self.dozens.display_name, line.material_stock_warning)

    def test_branch_availability_selected_lot_ignores_untracked_and_other_lots(self):
        self.film.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "Availability lot", "product_id": self.film.id, "company_id": self.env.company.id})
        other = self.env["stock.lot"].create({"name": "Other availability lot", "product_id": self.film.id, "company_id": self.env.company.id})
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(self.film, self.warehouse.lot_stock_id, 2, lot_id=lot)
        Quant._update_available_quantity(self.film, self.warehouse.lot_stock_id, 40, lot_id=other)
        Quant._update_reserved_quantity(self.film, self.warehouse.lot_stock_id, 1, lot_id=lot)
        line = self._order().product_ids.filtered(lambda line: line.product_id == self.film)[0]
        line.lot_id = lot
        self.assertEqual(line.branch_available_qty, 1)
        self.assertTrue(line.material_stock_shortage)
        line.lot_id = other
        self.assertEqual(line.branch_available_qty, 40)
        self.assertFalse(line.material_stock_shortage)

    def test_branch_warning_handles_missing_configuration_and_legacy_products(self):
        order = self._order()
        line = order.product_ids[0]
        order.branch_id = False
        self.assertEqual(line.branch_available_qty, 0)
        self.assertFalse(line.material_stock_shortage)
        self.assertIn("no branch", line.material_stock_warning)
        branch = self.env["hr.department"].create({"name": "Branch without warehouse", "department_type": "branche"})
        order.branch_id = branch
        self.assertIn("No warehouse", line.material_stock_warning)
        legacy = self.env["product.product"].create({"name": "Legacy consumable availability", "detailed_type": "consu"})
        manual = self.env["car.workorder.product"].create({"workorder_id": order.id, "product_id": legacy.id, "quantity": 10})
        self.assertFalse(manual.material_stock_warning)
        self.assertEqual(manual.branch_available_qty, 0)

    def test_branch_availability_manager_without_stock_access(self):
        user = new_test_user(self.env, login="material_availability_manager", groups="work_orders.group_workshop_manager")
        self.staff.user_id = user
        order = self._order()
        line = order.product_ids[0].with_user(user)
        self.assertFalse(user.has_group("stock.group_stock_user"))
        self.assertEqual(line.branch_available_qty, 100)
        line.quantity = 150
        self.assertTrue(line.material_stock_shortage)
        self.assertTrue(line._onchange_warn_branch_stock()["warning"])

    def test_branch_availability_onchange_replacement_and_quantity_form(self):
        self._categorized_materials()
        self.env["stock.quant"]._update_available_quantity(self.liquid, self.warehouse.lot_stock_id, -99)
        order = self._order()
        self._start(order)
        with Form(order, view="work_orders.car_work_order_view_form") as form:
            with form.product_ids.edit(0) as line:
                line.product_id = self.liquid
                self.assertEqual(line.branch_available_qty, 1)
                self.assertTrue(line.material_stock_shortage)
                self.assertIn("Insufficient stock", line.material_stock_warning)
                line.quantity = 0
                self.assertFalse(line.material_stock_shortage)
        self.assertEqual(order.product_ids[0].quantity, 0)
        self.assertEqual(order.product_ids[0].product_id, self.liquid)

    def test_branch_availability_no_warning_after_issue_and_refresh(self):
        order = self._order()
        self._start(order)
        line = order.product_ids[0]
        self.assertEqual(line.branch_available_qty, 100)
        order.action_finish_materials()
        self.assertEqual(line.branch_available_qty, 95)
        self.assertFalse(line.material_stock_shortage)
        self.assertFalse(line.material_stock_warning)
        self.env["stock.quant"]._update_available_quantity(self.film, self.warehouse.lot_stock_id, 9)
        line.invalidate_recordset(["branch_available_qty"])
        self.assertEqual(line.branch_available_qty, 104)

    def test_branch_availability_unsaved_line_does_not_double_count_origin(self):
        order = self._order()
        saved = order.product_ids[0]
        self.env["stock.quant"]._update_available_quantity(self.film, self.warehouse.lot_stock_id, -95)
        line = self.env["car.workorder.product"].new({
            "workorder_id": order.id, "product_id": self.film.id, "quantity": 2,
            "used_uom_id": self.unit.id,
        }, origin=saved)
        self.assertEqual(line.branch_available_qty, 5)
        self.assertFalse(line.material_stock_shortage)  # 2 + the other part's 3.

    def _film_recipe(self, category_only=False):
        category = self._categorized_materials()
        precise = self.env["uom.uom"].create({"name": "Precise film stock unit", "category_id": self.unit.category_id.id,
            "uom_type": "smaller", "factor": 1, "rounding": 0.000001})
        self.film.write({"uom_id": precise.id, "uom_po_id": precise.id, "film_width_in": 60, "roll_length_m": 15})
        self.env["uom.uom"].create({"name": "M", "category_id": precise.category_id.id, "uom_type": "smaller", "factor": 15, "rounding": .0001})
        self.right_config.component_ids.unlink()
        self.left_config.component_ids.unlink()
        recipe = self.env["car.bom"].create({"service_part_id": self.right_config.id,
            "material_category_id": category.id, "product_id": False if category_only else self.film.id,
            "usage_mode": "roll", "standard_length_in": 15, "standard_width_in": 20, "quantity": 1})
        return recipe

    def test_video_category_only_snapshot_and_selection_before_finish(self):
        recipe = self._film_recipe(category_only=True)
        order = self._order()
        self.assertEqual(len(order.product_ids), 1)
        line = order.product_ids
        self.assertEqual(line.source_component_id, recipe)
        self.assertFalse(line.product_id)
        self.assertEqual(line.actual_length_in, 15)
        self.assertEqual(line.quantity, 0)
        self._start(order)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.action_finish_materials()
        line.material_brand_id = self.material_brand
        line.product_id = self.film
        self.assertAlmostEqual(line.quantity, .0085)
        before = self._available(self.film)
        order.action_finish_materials()
        self.assertAlmostEqual(before - self._available(self.film), line.quantity, places=6)
        self.assertEqual(line.material_move_id.state, "done")
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.actual_length_in = 25

    def test_video_film_dimensions_snapshot_and_actual_stock(self):
        recipe = self._film_recipe()
        order = self._order()
        line = order.product_ids
        suggested = line.suggested_qty
        self._start(order)
        line.write({"actual_length_in": 20, "actual_width_in": 25})
        self.assertAlmostEqual(line.quantity, .0142)
        self.assertEqual(line.suggested_qty, suggested)
        recipe.standard_length_in = 12
        self.film.film_width_in = 70
        self.assertEqual(line.standard_length_in, 15)
        self.assertEqual(line.film_width_in, 60)
        before = self._available(self.film)
        order.action_finish_materials()
        self.assertAlmostEqual(before - self._available(self.film), line.quantity, places=6)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.quantity = 2

    def test_video_tolerance_boundary_and_car_budget(self):
        self._film_recipe()
        self.service.write({"material_total_length_in": 19, "material_total_width_in": 30})
        order = self._order()
        line = order.product_ids
        line.actual_length_in = 20
        self.assertNotIn("standard plus", line.dimension_warning or "")
        self.assertIn("car budget", line.dimension_warning)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.actual_length_in = 20.0001
        self.assertAlmostEqual(order.material_used_length_m, line.quantity * 15)
        self.assertAlmostEqual(order.material_used_area_m2, 20 * 20 * .0254 ** 2, places=4)
        self.service.material_total_length_in = 100
        self.assertEqual(order.service_ids.material_total_length_in, 19)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            order.service_ids.material_total_length_in = 200

    def test_work_order_allows_brands_outside_the_list_during_material_upload(self):
        recipe = self._film_recipe(category_only=True)
        brands = self.env["car.material.brand"].create([{"name": "Marvel test"}, {"name": "Miracle test"}])
        self.film.material_brand_id = brands[1]
        recipe.allowed_brand_ids = brands[0]
        line = self._order().product_ids
        line.material_brand_id = brands[1]
        line.product_id = self.film
        self.assertEqual(line.material_brand_id, brands[1])
        self.assertEqual(line.allowed_brand_ids, brands[0])
        self.assertEqual(line.product_id, self.film)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.material_brand_id = brands[0]
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.allowed_brand_ids = brands

    def test_video_roll_product_switch_updates_width_and_stock_quantity(self):
        self._film_recipe()
        replacement = self.env["product.product"].create({"name": "70 inch substitute", "detailed_type": "product",
            "categ_id": self.film.categ_id.id, "uom_id": self.film.uom_id.id, "uom_po_id": self.film.uom_id.id,
            "film_width_in": 70, "roll_length_m": 30})
        order = self._order()
        self._start(order)
        line = order.product_ids
        line.product_id = replacement
        self.assertEqual(line.film_width_in, 70)
        self.assertEqual(line.roll_length_m, 30)
        self.assertAlmostEqual(line.quantity, .0073)

    def test_video_rejects_invalid_dimensions_and_coarse_roll_unit(self):
        self._film_recipe()
        line = self._order().product_ids
        for values in ({"actual_length_in": -1}, {"actual_width_in": 61}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                line.write(values)
        line.write({"quantity": 10})
        self.assertTrue(line.quantity_manual)
        coarse = self.env["uom.uom"].create({"name": "Whole rolls only", "category_id": self.unit.category_id.id,
            "uom_type": "smaller", "factor": 1, "rounding": 1})
        bad = self.env["product.product"].create({"name": "Coarse unit film", "detailed_type": "product", "categ_id": self.film.categ_id.id,
            "uom_id": coarse.id, "uom_po_id": coarse.id, "film_width_in": 60, "roll_length_m": 15})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.product_id = bad

    def test_video_batch_multi_parts_and_size_overrides(self):
        category = self._categorized_materials()
        template = self._batch_template()
        variants = template.product_variant_ids
        batch = self._batch(template, category)
        batch.part_id = False
        batch.part_ids = self.left | self.right
        batch.variant_line_ids = [Command.create({"service_id": variants[0].id, "quantity": 7})]
        batch.action_apply()
        batch.action_apply()
        self.assertEqual(len(template.service_part_ids), 4)
        self.assertEqual(variants[0].bom_ids.mapped("quantity"), [7, 7])
        self.assertEqual(variants[1].bom_ids.mapped("quantity"), [4, 4])

    def test_video_whole_service_liquid_category_and_compatible_unit(self):
        category = self._categorized_materials()
        template = self._batch_template()
        batch = self._batch(template, category)
        batch.part_id = False
        batch.line_ids.product_id = False
        batch.action_apply()
        self.assertFalse(template.service_part_ids.part_id)
        self.assertEqual(len(template.service_part_ids), 2)
        order = self._order(services=template.product_variant_ids[:1])
        self.assertEqual(len(order.product_ids), 1)
        line = order.product_ids
        self.assertEqual(line.quantity, 4)
        self.assertFalse(line.product_id)
        self._start(order)
        line.material_brand_id = self.material_brand
        line.product_id = self.liquid
        order.action_finish_materials()
        self.assertEqual(self._available(self.liquid), 96)

    def test_video_film_configuration_form_and_category_unit(self):
        category = self._categorized_materials()
        with Form(self.env["car.service.component.batch"].with_context(default_product_tmpl_id=self.service.product_tmpl_id.id),
                  view="workorder_service_components.service_component_batch_form") as form:
            form.service_ids.add(self.service)
            form.part_ids.add(self.right)
            form.part_ids.add(self.left)
            with form.line_ids.new() as line:
                line.material_category_id = category
                line.usage_mode = "roll"
                line.standard_length_in = 15
                line.standard_width_in = 20
        form.record.action_apply()
        self.assertEqual(len(self.service.service_part_ids.component_ids.filtered(lambda row: not row.product_id)), 2)

    def test_video_category_resync_preserves_selected_product(self):
        self._film_recipe(category_only=True)
        order = self._order()
        line = order.product_ids
        line.material_brand_id = self.material_brand
        line.product_id = self.film
        order._sync_part_materials()
        order._sync_part_materials()
        self.assertEqual(len(order.product_ids), 1)
        self.assertEqual(line.product_id, self.film)

    def test_video_category_appointment_does_not_create_empty_or_duplicate_rows(self):
        self._film_recipe(category_only=True)
        slot = self.env["car.appointment.slot"].create({"date": "2099-01-16", "start_hour": 9,
            "duration": 1, "capacity": 5, "is_available": True})
        appointment = self.env["car.appointment"].create({"appointment_slot_id": slot.id, "partner_id": self.customer.id,
            "vehicle_id": self.vehicle.id, "branch_id": self.branch.id,
            "service_ids": [Command.create({"product_id": self.service.id})]})
        appointment.action_done()
        order = appointment.car_work_order_id
        self.assertEqual(len(order.product_ids), 1)
        self.assertTrue(order.product_ids.source_component_id)
        self.assertFalse(order.product_ids.product_id)

    def test_video_actual_dimensions_can_be_saved_in_workorder_form(self):
        self._film_recipe()
        order = self._order()
        self._start(order)
        with Form(order, view="work_orders.car_work_order_view_form") as form:
            with form.product_ids.edit(0) as line:
                line.actual_length_in = 20
                line.actual_width_in = 25
        self.assertEqual(order.product_ids.actual_length_in, 20)
        self.assertEqual(order.product_ids.quantity, .0142)

    def test_video_select_category_only_film_in_progress_form(self):
        # The web client shares the nested architecture between both occurrences
        # of product_ids, including the one hidden after confirmation.
        arch = self.env.ref('workorder_service_components.car_work_order_form_service_components').arch_db
        from lxml import etree
        root = etree.fromstring(arch.encode())
        for name in ('material_category_id', 'suggested_qty', 'used_uom_id'):
            for field in root.xpath(".//field[@name='product_ids']/tree/field[@name='%s']" % name):
                self.assertNotEqual(field.get('force_save'), '1')
        recipe = self._film_recipe(category_only=True)
        brand = self.env['car.material.brand'].create({'name': 'Operator form film brand'})
        self.film.material_brand_id = brand
        recipe.allowed_brand_ids = brand
        order = self._order()
        self._start(order)
        with Form(order, view='work_orders.car_work_order_view_form') as form:
            with form.product_ids.edit(0) as line:
                line.material_brand_id = brand
                line.product_id = self.film
        line = order.product_ids
        self.assertEqual(line.product_id, self.film)
        self.assertEqual(line.material_category_id, recipe.material_category_id)
        self.assertEqual(line.used_uom_id, self.film.uom_id)
        self.assertAlmostEqual(line.quantity, .0085)
        self.assertAlmostEqual(line.suggested_qty, .0085)
        with Form(order, view='work_orders.car_work_order_view_form') as form:
            with form.product_ids.edit(0) as edit:
                edit.actual_length_in = 20
        self.assertEqual(line.actual_length_in, 20)
        self.assertFalse(line.dimension_warning)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            line.material_category_id = self.env['product.category'].create({'name': 'Forbidden category change'})

    def test_video_category_quantity_keeps_configured_millilitres(self):
        category = self._categorized_materials()
        litre = self.env.ref("uom.product_uom_litre")
        ml = self.env["uom.uom"].create({"name": "Test millilitres", "category_id": litre.category_id.id,
            "uom_type": "smaller", "factor": 1000, "rounding": .001})
        self.liquid.write({"uom_id": litre.id, "uom_po_id": litre.id})
        self.service.service_part_ids.component_ids.unlink()
        self.env["car.bom"].create({"service_part_id": self.right_config.id, "material_category_id": category.id,
            "quantity": 250, "product_uom_id": ml.id})
        order = self._order()
        self._start(order)
        line = order.product_ids
        line.material_brand_id = self.material_brand
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.product_id = self.film
        line.product_id = self.liquid
        self.assertEqual(line.used_uom_id, ml)
        self.assertEqual(line.quantity, 250)
        before = self._available(self.liquid)
        order.action_finish_materials()
        self.assertAlmostEqual(before - self._available(self.liquid), .25)
        self.assertEqual(order.service_ids.qa_check_item_ids.product_id, self.liquid)

    def test_concrete_film_appointment_defers_selection(self):
        self._film_recipe()
        slot = self.env["car.appointment.slot"].create({"date": "2099-01-17", "start_hour": 9,
            "duration": 1, "capacity": 5, "is_available": True})
        appointment = self.env["car.appointment"].create({"appointment_slot_id": slot.id,
            "partner_id": self.customer.id, "vehicle_id": self.vehicle.id, "branch_id": self.branch.id,
            "service_ids": [Command.create({"product_id": self.service.id})]})
        appointment.action_done()
        order = appointment.car_work_order_id
        self.assertEqual(len(order.product_ids), 1)
        self.assertEqual(order.product_ids.usage_mode, "roll")
        self.assertEqual(order.product_ids.actual_length_in, 15)
        self.assertFalse(order.product_ids.product_id)
        self.assertEqual(order.product_ids.quantity, 0)

    def test_preparation_quantity_unit_preserves_usage_and_suggestion(self):
        self.right_config.component_ids.filtered(lambda component: component.product_id == self.liquid).quantity = 12
        order = self._order()
        order.write({"material_preparation_enabled": True, "state": "confirmed"})
        line = order.product_ids.filtered(lambda line: line.product_id == self.liquid)
        preparer = new_test_user(self.env(context=dict(self.env.context, no_reset_password=True)),
                                 login="quantity_preparer",
                                 groups="workorder_service_components.group_workshop_material_preparer")
        self.warehouse.workshop_preparer_ids = preparer
        request = self.env["car.workshop.preparation"].create({
            "workorder_id": order.id, "task_id": line.source_task_id.id, "service_id": line.service_id.id,
            "company_id": order.company_id.id, "user_ids": [Command.link(preparer.id)],
            "line_ids": [Command.create({"material_line_id": line.id})],
        }).with_user(preparer)
        with Form(request, view="workorder_service_components.workshop_material_preparation_form") as form:
            with form.line_ids.edit(0) as part:
                part.quantity = 24
                part.used_uom_id = self.dozens
                self.assertAlmostEqual(part.quantity, 2)
                self.assertAlmostEqual(part.suggested_qty, 1)
                part.used_uom_id = self.unit
                self.assertAlmostEqual(part.quantity, 24)
                part.used_uom_id = self.dozens
        self.assertEqual(line.used_uom_id, self.dozens)
        self.assertAlmostEqual(line.quantity, 2)
        self.assertAlmostEqual(request.line_ids.branch_available_qty, 100 / 12, places=4)
        request.line_ids.used_uom_id = self.unit
        self.assertAlmostEqual(line.quantity, 24)
        self.assertAlmostEqual(line.suggested_qty, 12)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            request.line_ids.used_uom_id = self.env.ref("uom.product_uom_meter")

    def test_workshop_responsibilities_are_cumulative_but_mixed_orders_require_branch(self):
        roles = self.env(context=dict(self.env.context, no_reset_password=True))
        manager = new_test_user(roles, login="workshop_scope_tester",
                                groups="work_orders.group_workshop_manager,work_orders.group_work_order_viewer_all")
        shop, second = self.env["car.workshop"].create([{"name": "Workshop A"}, {"name": "Workshop B"}])
        self.service.workshop_id = shop
        other = self.env["product.product"].create({
            "name": "Other workshop service", "detailed_type": "service", "workshop_id": second.id,
        })
        branch = self.env["hr.department"].create({"name": "Other branch", "department_type": "branche"})
        self.env["stock.warehouse"].create({
            "name": "Second test branch", "code": "XWOS", "branch_id": branch.id,
            "company_id": self.env.company.id,
        })
        pure = self._order()
        outside = self._order(branch=branch)
        mixed = self._order(services=self.service | other)
        own = mixed.service_ids.filtered(lambda t: t.workshop_id == shop)
        foreign = mixed.service_ids - own
        scopes = self.env["workshop.access.scope"]
        assignment = scopes.create({
            "user_id": manager.id, "level": "supervisor", "workshop_id": shop.id,
            "branch_ids": [Command.set(self.branch.ids)],
        })
        self.assertFalse(pure.with_user(manager).can_manage_order)
        own.with_user(manager).check_access_rule("write")
        for record in (pure, mixed, outside, foreign, outside.service_ids):
            with self.assertRaises(AccessError):
                record.with_user(manager).check_access_rule("write")
        with self.assertRaises(AccessError):
            assignment.with_user(manager).write({"level": "manager"})
        assignment.write({"level": "manager"})
        pure.with_user(manager).check_access_rule("write")
        with self.assertRaises(AccessError):
            outside.with_user(manager).check_access_rule("write")
        assignment.write({"all_branches": True, "branch_ids": [Command.clear()]})
        outside.with_user(manager).check_access_rule("write")
        self.assertEqual(mixed.with_user(manager).service_ids.ids, own.ids)
        with self.assertRaises(AccessError):
            mixed.with_user(manager).write({"notes": "Not allowed"})
        with self.assertRaises(AccessError):
            mixed.with_user(manager).write({"sole_workshop_id": shop.id})
        branch_scope = scopes.create({
            "user_id": manager.id, "level": "branch", "branch_ids": [Command.set(self.branch.ids)],
        })
        mixed.with_user(manager).check_access_rule("write")
        foreign.with_user(manager).check_access_rule("write")
        branch_scope.unlink()
        with self.assertRaises(AccessError):
            mixed.with_user(manager).check_access_rule("write")
        foreign.workshop_id = False
        self.assertFalse(mixed.sole_workshop_id)
        foreign.workshop_id = shop
        self.assertEqual(mixed.sole_workshop_id, shop)
        mixed.with_user(manager).check_access_rule("write")
        assignment.unlink()
        with self.assertRaises(AccessError):
            pure.with_user(manager).check_access_rule("write")


    def test_warehouse_roles_limit_visibility_to_the_warehouse_and_assignment(self):
        roles = self.env(context=dict(self.env.context, no_reset_password=True))
        manager = new_test_user(roles, login="warehouse_scope_manager", groups="work_orders.group_workshop_manager")
        technician = new_test_user(
            roles, login="warehouse_scope_technician", groups="work_orders.group_workshop_employee",
        )
        self.staff.user_id = technician
        other_branch = self.env["hr.department"].create({
            "name": "Other workshop branch", "department_type": "branche",
        })
        other_warehouse = self.env["stock.warehouse"].create({
            "name": "Other workshop warehouse", "code": "MAT2", "branch_id": other_branch.id,
            "company_id": self.env.company.id,
        })
        self.warehouse.write({
            "warehouse_assignment_ids": [Command.create({
                "user_id": manager.id, "level": "warehouse", "warehouse_access": "both",
            })],
            "work_order_technician_ids": [Command.link(technician.id)],
            "workshop_task_technician_ids": [Command.link(technician.id)],
        })
        assigned = self._order()
        other = self._order(branch=other_branch)
        self.assertEqual(other.warehouse_id, other_warehouse)
        unassigned = self._order()
        another_staff = self.env["hr.employee"].create({
            "name": "Unassigned workshop staff", "is_technician": True, "branch_id": self.branch.id,
        })
        unassigned.service_ids.staff_ids = another_staff
        orders = assigned | unassigned | other
        tasks = orders.service_ids
        for records, expected_manager, expected_technician in (
            (orders, assigned | unassigned, assigned),
            (tasks, (assigned | unassigned).service_ids, assigned.service_ids),
        ):
            domain = [("id", "in", records.ids)]
            self.assertEqual(records.with_user(manager).search(domain), expected_manager)
            self.assertEqual(records.with_user(technician).search(domain), expected_technician)
        with self.assertRaises(AccessError):
            other.with_user(technician).read(["name"])
        self.warehouse.workshop_task_technician_ids = False
        self.assertFalse(tasks.with_user(technician).search([("id", "in", tasks.ids)]))
        self.assertTrue(assigned.with_user(technician).search([("id", "=", assigned.id)]))

        preparer = new_test_user(
            roles, login="warehouse_scope_preparer",
            groups="workorder_service_components.group_workshop_material_preparer",
        )
        self.warehouse.workshop_material_manager_ids = manager
        self.warehouse.workshop_preparer_ids = preparer
        requests = self.env["car.workshop.preparation"].create([
            {
                "workorder_id": order.id,
                "task_id": order.service_ids.id,
                "company_id": order.company_id.id,
                "service_id": self.service.id,
                "user_ids": [Command.link(preparer.id)] if order != unassigned else [],
                "line_ids": [Command.create({"material_line_id": order.product_ids[0].id})],
            }
            for order in (assigned, unassigned, other)
        ])
        for records, expected_manager, expected_preparer in (
            (requests, requests[:2], requests[:1]),
            (requests.line_ids, requests[:2].line_ids, requests[:1].line_ids),
        ):
            domain = [("id", "in", records.ids)]
            self.assertEqual(records.with_user(manager).search(domain), expected_manager)
            self.assertEqual(records.with_user(preparer).search(domain), expected_preparer)

    def test_appointment_preparation_and_role_scoped_execution(self):
        recipe = self._film_recipe()
        recipe.allowed_brand_ids = self.material_brand
        wrong_brand = self.env["car.material.brand"].create({"name": "Different default film brand"})
        self.film.material_brand_id = wrong_brand
        alternate_film = {"detailed_type": "product", "material_brand_id": self.material_brand.id,
                          "categ_id": self.film.categ_id.id, "uom_id": self.film.uom_id.id,
                          "uom_po_id": self.film.uom_id.id, "film_width_in": 60, "roll_length_m": 15}
        alternative, without_stock = self.env["product.product"].create([
            dict(alternate_film, name="Approved available preparation film"),
            dict(alternate_film, name="Approved out of stock film"),
        ])
        self.env["stock.quant"]._update_available_quantity(alternative, self.warehouse.lot_stock_id, 3)
        preparer_group = "workorder_service_components.group_workshop_material_preparer"
        roles = self.env(context=dict(self.env.context, no_reset_password=True))
        preparer = new_test_user(roles, login="flow_material_preparer", groups=preparer_group)
        second_preparer = new_test_user(roles, login="flow_second_preparer", groups=preparer_group)
        other_preparer = new_test_user(roles, login="flow_other_preparer", groups=preparer_group)
        manager = new_test_user(roles, login="flow_workshop_manager", groups="work_orders.group_workshop_manager")
        technician = new_test_user(roles, login="flow_assigned_technician", groups="work_orders.group_workshop_employee")
        second_technician = new_test_user(roles, login="flow_second_technician", groups="work_orders.group_workshop_employee")
        reviewer = new_test_user(roles, login="flow_assigned_reviewer", groups="work_orders.group_quality_officer")
        unrelated_reviewer = new_test_user(roles, login="flow_other_reviewer", groups="work_orders.group_quality_officer")
        self.staff.user_id = technician
        second_staff = self.env["hr.employee"].create({"name": "Second flow technician", "branch_id": self.branch.id,
                                                       "is_technician": True, "user_id": second_technician.id})
        with Form(self.warehouse) as warehouse_form:
            warehouse_form.workshop_preparer_ids.add(preparer)
            warehouse_form.workshop_preparer_ids.add(second_preparer)
        self.warehouse.write({
            "warehouse_assignment_ids": [Command.create({
                "user_id": manager.id, "level": "warehouse", "warehouse_access": "both",
            })],
            "work_order_technician_ids": [Command.set((technician | second_technician).ids)],
            "workshop_task_technician_ids": [Command.set((technician | second_technician).ids)],
            "workshop_material_manager_ids": [Command.link(manager.id)],
        })
        task_check = self.env["qa.check.item"].create({"name": "Check cut edges"})
        final_check = self.env["qa.check.item"].create({"name": "Inspect finished vehicle"})
        workshop = self.env["car.workshop"].create({"name": "Film Workshop",
            "quality_reviewer_ids": [Command.set(reviewer.ids)], "final_check_item_ids": [Command.set(final_check.ids)]})
        self.service.write({"workshop_id": workshop.id, "task_quality_check_item_ids": [Command.set(task_check.ids)]})
        slot = self.env["car.appointment.slot"].create({"date": "2099-01-18", "start_hour": 9,
              "duration": 1, "capacity": 5, "is_available": True})
        simple_service = self.env["product.product"].create({"name": "Workshop service without materials",
                                                             "detailed_type": "service", "workshop_id": workshop.id})
        self.vehicle.partner_id = self.customer
        sale = self.env["sale.order"].create({
            "partner_id": self.customer.id, "vehicle_id": self.vehicle.id,
            "branch_id": self.branch.id, "appointment_slot_id": slot.id, "order_type": "intern",
            "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 1})
                           for product in self.service | simple_service],
        })
        sale.action_confirm()
        appointment = sale.appointment_id
        appointment.action_done()
        order = appointment.car_work_order_id.with_user(manager)
        self.assertFalse(order.product_ids.product_id)
        self.assertFalse(order.material_preparation_ids)
        task = order.service_ids.filtered(lambda record: record.product_id == self.service)
        simple_task = order.service_ids - task
        task.staff_ids = self.staff | second_staff
        simple_task.staff_ids = self.staff
        with self.assertRaises(UserError):
            order.action_confirm()
        appointment.car_checkin_id.write({"otp_code": "123456", "otp_code_input": "123456"})
        appointment.car_checkin_id.action_confirm()
        order.action_confirm()
        request = order.material_preparation_ids
        self.assertEqual(request.user_ids, preparer | second_preparer)
        self.assertFalse(order.material_preparation_ready)
        self.assertFalse(request.with_user(preparer).fields_get(["workorder_id", "task_id"]))
        self.assertFalse(request.with_user(other_preparer).search([("id", "=", request.id)]))
        with self.assertRaises(AccessError):
            order.with_user(preparer).read(["partner_id"])
        values = order.read(["visible_material_preparation_ids"])[0]
        self.assertEqual(values["visible_material_preparation_ids"], request.ids)
        work_order_viewer = self.env.ref("work_orders.group_work_order_viewer_all")
        (preparer | second_preparer | other_preparer).write({"groups_id": [Command.link(work_order_viewer.id)]})
        for user, visible_ids in [(preparer, request.ids), (second_preparer, request.ids), (other_preparer, [])]:
            values = order.with_user(user).read(["visible_material_preparation_ids"])[0]
            self.assertEqual(values["visible_material_preparation_ids"], visible_ids)
        (preparer | second_preparer | other_preparer).write({"groups_id": [Command.unlink(work_order_viewer.id)]})
        action = request.with_user(preparer).action_open_preparation()
        self.assertEqual((action["target"], action["res_id"]), ("new", request.id))
        with self.assertRaises(AccessError):
            request.with_user(other_preparer).action_open_preparation()
        with self.assertRaises(AccessError):
            request.with_user(preparer).write({"user_ids": [Command.link(other_preparer.id)]})
        with self.assertRaises(UserError):
            request.write({"user_ids": [Command.link(technician.id)]})
        self.assertEqual(request.user_ids, preparer | second_preparer)
        with self.assertRaises(UserError):
            order.action_progress()
        line = request.with_user(preparer).line_ids
        line.write({"material_brand_id": self.material_brand.id, "product_id": without_stock.id})
        with self.assertRaises(UserError):
            request.with_user(preparer).action_mark_prepared()
        half_stock_unit = self.env["uom.uom"].create({
            "name": "Half film stock unit", "category_id": alternative.uom_id.category_id.id,
            "uom_type": "smaller", "factor": 2, "rounding": .0002,
        })
        with Form(request.with_user(preparer), view="workorder_service_components.workshop_material_preparation_form") as form:
            with form.line_ids.edit(0) as part:
                part.product_id = alternative
                part.actual_length_in = 16
                part.used_uom_id = half_stock_unit
        self.assertEqual(line.actual_length_in, 16)
        self.assertEqual(line.used_uom_id, half_stock_unit)
        self.assertAlmostEqual(line.branch_available_qty, 6)
        self.env["stock.quant"]._update_available_quantity(alternative, self.warehouse.lot_stock_id, -3)
        self.warehouse.workshop_stock_warning_only = True
        request.with_user(second_preparer).action_mark_prepared()
        with self.assertRaises(UserError):
            line.used_uom_id = alternative.uom_id
        self.assertTrue(order.material_preparation_ready)
        self.assertTrue(line.material_stock_warning)
        self.assertIsNone(order.product_ids._onchange_warn_branch_stock())
        self.assertEqual(self._available(alternative), 0)
        order.action_progress()
        self.assertEqual(task.state, "ready")
        self.assertIn(second_technician, task.staff_ids.user_id)
        visible_to_second = task.with_user(second_technician)
        visible_tasks = visible_to_second.search([("id", "=", task.id), ("staff_ids.user_id", "=", second_technician.id)])
        self.assertIn(task.id, visible_tasks.ids)
        task.with_user(technician).action_start()
        with self.assertRaisesRegex(UserError, "Insufficient available stock"):
            task.with_user(technician).action_finish()
        self.assertEqual(task.state, "progress")
        self.assertFalse(order.sudo().material_picking_ids)
        self.warehouse.workshop_allow_stock_shortage_issue = True
        task.with_user(technician).action_finish()
        self.assertEqual(task.state, "quality")
        picking = order.sudo().material_picking_ids
        self.assertEqual(picking.state, "done")
        self.assertAlmostEqual(picking.move_ids.quantity, line.quantity, places=6)
        balance = self.env["stock.quant"]._get_available_quantity(
            alternative, self.warehouse.lot_stock_id, allow_negative=True,
        )
        self.assertEqual(picking.move_ids.product_uom, half_stock_unit)
        issued_stock_qty = half_stock_unit._compute_quantity(line.quantity, alternative.uom_id)
        self.assertAlmostEqual(balance, -issued_stock_qty, places=6)
        self.env["stock.quant"]._update_available_quantity(alternative, self.warehouse.lot_stock_id, 3)
        simple_task.with_user(technician).action_start()
        simple_task.with_user(technician).action_finish()
        self.assertEqual(simple_task.state, "done")
        self.assertAlmostEqual(self._available(alternative), 3 - issued_stock_qty, places=6)
        self.assertFalse(task.with_user(unrelated_reviewer).search([("id", "=", task.id)]))
        check = task.with_user(reviewer).qa_check_item_ids
        self.assertEqual(check.name, task_check.name)
        with self.assertRaises(UserError):
            order.action_quality()
        check.checked = True
        task.with_user(reviewer).action_confirm_quality()
        order.action_quality()
        self.assertEqual(order.qa_check_item_ids.qa_check_item_id, final_check)
        with self.assertRaises(UserError):
            order.action_confirm_quality()
        order.qa_check_item_ids.checked = True
        order.action_confirm_quality()
        order.action_done()
        self.assertEqual(order.state, "done")

    def test_video_template_film_metadata_edit_and_variants_independent(self):
        with Form(self.env["product.template"], view="product.product_template_only_form_view") as form:
            form.name = "Raw film template test"
            form.detailed_type = "product"
            form.film_width_in = 60
            form.roll_length_m = 15
        self.assertEqual(form.record.product_variant_id.film_width_in, 60)
        self.assertEqual(form.record.product_variant_id.roll_length_m, 15)
        template = self._batch_template()
        variants = template.product_variant_ids
        variants[0].material_total_length_in = 50
        variants[1].material_total_length_in = 100
        self.assertEqual(variants[0].material_total_length_in, 50)
        self.assertEqual(variants[1].material_total_length_in, 100)

    def test_warehouse_stock_manager_can_maintain_brands(self):
        manager = new_test_user(self.env, login='material_stock_manager', groups='base.group_user,stock.group_stock_manager')
        staff = new_test_user(self.env, login='material_readonly_user', groups='base.group_user')
        brand = self.env['car.material.brand'].with_user(manager).create({'name': 'Warehouse manufacturer'})
        brand.with_user(manager).write({'name': 'Warehouse manufacturer updated'})
        self.assertEqual(brand.name, 'Warehouse manufacturer updated')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['car.material.brand'].with_user(staff).create({'name': 'Not permitted'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            brand.with_user(manager).unlink()

    def test_warehouse_part_tolerance_blocks_both_dimensions_at_boundary(self):
        self._film_recipe()
        line = self._order().product_ids
        line.write({'actual_length_in': 20, 'actual_width_in': 25})
        for values in ({'actual_length_in': 20.0001}, {'actual_width_in': 25.0001}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                line.write(values)
        self.assertEqual(line.actual_length_in, 20)
        self.service.material_tolerance_in = 0
        line = self._order().product_ids
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.actual_length_in = 15.0001

    def test_warehouse_legacy_oversize_is_blocked_before_stock_issue(self):
        self._film_recipe()
        order = self._order()
        self._start(order)
        line = order.product_ids
        self.env.cr.execute('UPDATE car_workorder_product SET actual_length_in=21 WHERE id=%s', (line.id,))
        line.invalidate_recordset(['actual_length_in'])
        before = self._available(self.film)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            order.action_finish_materials()
        self.assertFalse(order.material_picking_ids)
        self.assertEqual(self._available(self.film), before)

    def test_warehouse_brand_required_before_category_product(self):
        self._film_recipe(category_only=True)
        line = self._order().product_ids
        self.assertFalse(line.material_brand_id)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.product_id = self.film
        line.material_brand_id = self.material_brand
        line.product_id = self.film
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.material_brand_id = False
        self.assertEqual(line.quantity, .0085)
        arch = etree.fromstring(self.env.ref('workorder_service_components.car_work_order_form_service_components').arch_db.encode())
        for tree in arch.xpath(".//field[@name='product_ids']/tree"):
            names = [f.get('name') for f in tree.findall('field')]
            self.assertLess(names.index('material_brand_id'), names.index('product_id'))
            self.assertIn('not material_brand_id', tree.xpath("./field[@name='product_id']")[0].get('readonly'))

    def test_warehouse_totals_are_sum_of_cuts_not_bounding_rectangle(self):
        recipe = self._film_recipe()
        recipe.copy({'service_part_id': self.left_config.id})
        self.service.write({'material_total_length_in': 30, 'material_total_width_in': 40})
        order = self._order()
        order.product_ids.filtered(lambda r: r.part_id == self.right).actual_length_in = 18
        self.assertAlmostEqual(order.material_used_length_m, sum(order.product_ids.mapped("quantity")) * 15)
        self.assertAlmostEqual(order.material_used_width_m, 40 * .0254)
        self.assertAlmostEqual(order.material_used_area_m2, (18*20 + 15*20) * .0254**2, places=4)
        self.assertNotAlmostEqual(order.material_used_area_m2, order.material_used_length_m * order.material_used_width_m)
        self.assertTrue(order.service_ids.material_budget_warning)
        self.assertEqual(sorted(order.product_ids.mapped('quantity')), [.0085, .0102])

    def test_warehouse_four_decimals_consumed_from_stock(self):
        self._film_recipe()
        order = self._order()
        self._start(order)
        before = self._available(self.film)
        self.assertEqual(order.product_ids.quantity, .0085)
        order.action_finish_materials()
        self.assertAlmostEqual(before - self._available(self.film), .0085, places=6)
        self.assertEqual(self.env['car.workorder.product'].fields_get(['quantity'])['quantity']['digits'], (16, 4))

    def test_warehouse_nonroll_litres_need_no_film_metadata(self):
        self.service.service_part_ids.unlink()
        litre = self.env.ref('uom.product_uom_litre')
        litre.rounding = .0001
        self.liquid.write({'uom_id': litre.id, 'uom_po_id': litre.id})
        self.env['car.service.part'].create({'service_id': self.service.id,
            'component_ids': [Command.create({'product_id': self.liquid.id, 'quantity': .3754})]})
        order = self._order()
        self.assertFalse(order.product_ids.part_id)
        self.assertEqual(order.product_ids.usage_mode, 'quantity')
        self.assertFalse(self.liquid.film_width_in or self.liquid.roll_length_m)
        self._start(order)
        before = self._available(self.liquid)
        order.action_finish_materials()
        self.assertAlmostEqual(before-self._available(self.liquid), .3754, places=6)

    def test_warehouse_precision_setup_preserves_balances_and_whole_units(self):
        self._film_recipe()
        self.film.uom_id.rounding = .01
        before = self._available(self.film)
        whole = self.env['uom.uom'].create({'name': 'Whole stock unit', 'category_id': self.unit.category_id.id,
            'uom_type': 'smaller', 'factor': 1, 'rounding': 1})
        self.env['product.product'].create({'name': 'Whole-unit metadata only', 'detailed_type': 'product',
            'uom_id': whole.id, 'uom_po_id': whole.id, 'film_width_in': 60, 'roll_length_m': 15})
        self.env['car.workorder.product']._apply_material_precision()
        self.assertEqual(self.film.uom_id.rounding, .0001)
        self.assertEqual(whole.rounding, 1)
        self.assertEqual(self._available(self.film), before)

    def test_warehouse_finish_recomputes_unissued_legacy_rounding(self):
        self._film_recipe()
        order = self._order()
        self._start(order)
        line = order.product_ids
        self.env.cr.execute('UPDATE car_workorder_product SET quantity=.01, suggested_qty=.01 WHERE id=%s', (line.id,))
        line.invalidate_recordset(['quantity', 'suggested_qty'])
        before = self._available(self.film)
        order.action_finish_materials()
        self.assertEqual(line.quantity, .0085)
        self.assertAlmostEqual(before-self._available(self.film), .0085, places=6)

    def test_warehouse_new_coarse_film_unit_is_rejected(self):
        self._film_recipe()
        self.film.uom_id.rounding = .001
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._order()

    def test_warehouse_car_area_does_not_sum_rounded_service_areas(self):
        self._film_recipe()
        order = self._order(services=[self.service, self.service])
        self.assertEqual(len(order.product_ids), 2)
        self.assertEqual(order.material_used_area_m2, .3871)
        self.assertAlmostEqual(order.material_used_length_m, sum(order.product_ids.mapped("quantity")) * 15)
        self.assertEqual(order.material_used_width_m, 1.0160)
