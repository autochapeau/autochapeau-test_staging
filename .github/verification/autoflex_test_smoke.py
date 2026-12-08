"""Verify the deployed Autoflex release without committing test records."""
import json
import os
import socket

from odoo.addons.workorder_service_components.models.regional_stock import AUTOFLEX_WAREHOUSE_CODES
from odoo.addons.workorder_service_components.tests.test_service_materials import TestServiceMaterials
from odoo.exceptions import UserError
from odoo.tests import loader
from odoo.tests.suite import OdooSuite

assert env.cr.dbname == "autochapeau_prod_test", env.cr.dbname
module = env["ir.module.module"].sudo().search([("name", "=", "workorder_service_components")])
assert (module.state, module.latest_version) == ("installed", "17.0.5.2.0")
env["car.checkin"].get_view(env.ref("cars_management.car_checkin_view_form").id, "form")

Warehouse = env["stock.warehouse"].sudo()
routes = {}
for code in AUTOFLEX_WAREHOUSE_CODES:
    sources = Warehouse.search([("code", "=", code)])
    resolved = set()
    for source in sources:
        try:
            resolved.add(source._get_autoflex_warehouse().code)
        except UserError:
            resolved.add("unconfigured")
    routes[code] = sorted(resolved)
category = env["product.category"].sudo().with_context(lang="en_US").search([
    ("name", "=", "Body Kits & Accessories Parts"),
])
Product = env["product.product"].sudo()
accessories = Product.search_count([
    ("categ_id", "child_of", category.ids), ("type", "in", ["product", "consu"]),
]) if category else 0
workshops = env["car.workshop"].sudo().search([
    "|", ("code", "=", "autoflex"), "&", ("code", "=", False), ("name", "ilike", "autoflex"),
])
services = Product.search([("type", "=", "service"), ("workshop_id", "in", workshops.ids)])
print("AUTOFLEX_TEST_CONFIGURATION=" + json.dumps({
    "version": module.latest_version,
    "warehouse_routes": routes,
    "accessory_products": accessories,
    "services_with_configured_components": len(services.filtered(
        lambda service: service.service_part_ids.component_ids
    )),
}, sort_keys=True), flush=True)

if os.environ.get("AUTOFLEX_CATALOG_ONLY") == "1":
    Catalog = Product.with_context(active_test=False)
    categories = env["product.category"].sudo().with_context(lang="en_US").search([
        "|", "|", ("name", "ilike", "body kit"), ("name", "ilike", "accessor"),
        ("name", "ilike", "اكسسوار"),
    ], limit=40)
    target_warehouses = Warehouse.search([("code", "in", list(AUTOFLEX_WAREHOUSE_CODES.values()))])
    regional_products = env["stock.quant"].sudo().search([
        ("location_id", "child_of", target_warehouses.lot_stock_id.ids), ("quantity", ">", 0),
    ]).product_id
    catalog_workshops = env["car.workshop"].sudo().search([], limit=40)
    print("AUTOFLEX_TEST_CATALOG=" + json.dumps({
        "category_candidates": [{
            "name": item.complete_name,
            "active_stock_products": Product.search_count([
                ("categ_id", "child_of", item.id), ("type", "in", ["product", "consu"]),
            ]),
            "variants_including_archived": Catalog.search_count([("categ_id", "child_of", item.id)]),
        } for item in categories],
        "products_with_positive_regional_stock": len(regional_products),
        "regional_stock_categories": sorted(set(regional_products.categ_id.mapped("complete_name"))),
        "workshops": [{
            "name": workshop.name,
            "code": workshop.code,
            "active_services": Product.search_count([("type", "=", "service"), ("workshop_id", "=", workshop.id)]),
            "part_components": len(Catalog.search([
                ("type", "=", "service"), ("workshop_id", "=", workshop.id),
            ]).service_part_ids.component_ids),
            "ungrouped_components": len(Catalog.search([
                ("type", "=", "service"), ("workshop_id", "=", workshop.id),
            ]).ungrouped_component_ids),
        } for workshop in catalog_workshops],
    }, sort_keys=True, ensure_ascii=False), flush=True)
    env.cr.rollback()
    raise SystemExit(0)

def no_external_network(sock, address):
    raise RuntimeError("External network disabled during verification")

original_connect = socket.socket.connect
socket.socket.connect = no_external_network
try:
    result = loader.run_suite(OdooSuite([
        TestServiceMaterials("test_autoflex_regional_warehouse_map"),
        TestServiceMaterials("test_riyadh_autoflex_mixed_sale_and_service_issue"),
    ]))
finally:
    socket.socket.connect = original_connect
    env.cr.rollback()
summary = {
    "tests": result.testsRun, "failures": result.failures_count,
    "errors": result.errors_count, "skipped": result.skipped,
}
print("AUTOFLEX_TEST_SCENARIOS=" + json.dumps(summary, sort_keys=True), flush=True)
assert result.testsRun == 2 and result.failures_count == result.errors_count == result.skipped == 0
