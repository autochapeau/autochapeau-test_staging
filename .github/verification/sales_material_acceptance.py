import json
import socket

from lxml import etree

from odoo import tools
from odoo.modules.module import get_manifest
from odoo.tests import loader

assert env.cr.dbname == "autochapeau_prod_test"
addons = ["partner_management", "workorder_service_components"]
modules = env["ir.module.module"].search([("name", "in", addons)])
assert len(modules) == len(addons)
for module in modules:
    assert module.state == "installed" and module.latest_version == get_manifest(module.name)["version"]

for model, view, xpath in (
    ("res.users", "base.view_users_form", "//page[@name='preferences']//field[@name='sales_analytic_account_id']"),
    ("product.category", "product.product_category_form_view", "//field[@name='sales_analytic_account_id']"),
    ("car.workshop.preparation", "workorder_service_components.workshop_material_preparation_form",
     "//field[@name='line_ids']//field[@name='used_uom_id'][@domain]"),
):
    arch = etree.fromstring(env[model].get_view(env.ref(view).id, "form")["arch"])
    assert arch.xpath(xpath), (model, xpath)

tools.config["test_tags"] = ",".join((
    "/partner_management:TestSalesAnalyticPriority",
    "/workorder_service_components:TestServiceMaterials.test_preparation_quantity_unit_preserves_usage_and_suggestion",
    "/workorder_service_components:TestServiceMaterials.test_appointment_preparation_and_role_scoped_execution",
))
suite = loader.make_suite(addons, position="post_install")
connect, connect_ex = socket.socket.connect, socket.socket.connect_ex


def deny_network(sock, address):
    raise RuntimeError("External network disabled during TEST regression")


socket.socket.connect = socket.socket.connect_ex = deny_network
try:
    result = loader.run_suite(suite)
finally:
    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    env.cr.rollback()

summary = {
    "tests": result.testsRun, "failures": result.failures_count,
    "errors": result.errors_count, "skipped": result.skipped,
}
assert summary == {"tests": 3, "failures": 0, "errors": 0, "skipped": 0}, summary
print("TEST_SALES_MATERIAL_REGRESSION=" + json.dumps(summary, sort_keys=True), flush=True)
