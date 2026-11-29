import json
import socket

from lxml import etree

from odoo import tools
from odoo.modules.module import get_manifest
from odoo.tests import loader

assert env.cr.dbname == "autochapeau_prod_test"
addon = "workorder_service_components"
module = env["ir.module.module"].search([("name", "=", addon)], limit=1)
assert module.state == "installed" and module.latest_version == get_manifest(addon)["version"] == "17.0.5.0.6"

for model, view, field in (
    ("stock.warehouse", "stock.view_warehouse", "workshop_preparer_ids"),
    ("car.workshop.preparation", f"{addon}.workshop_material_preparation_form", "user_ids"),
):
    arch = etree.fromstring(env[model].get_view(env.ref(view).id, "form")["arch"])
    assert arch.xpath(f"//field[@name='{field}'][@widget='many2many_tags']"), field

env.cr.rollback()
tools.config["test_tags"] = f"/{addon}:TestServiceMaterials.test_appointment_preparation_and_role_scoped_execution"
suite = loader.make_suite([addon], position="post_install")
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
assert summary == {"tests": 1, "failures": 0, "errors": 0, "skipped": 0}, summary
print("TEST_WORKSHOP_PREPARERS_REGRESSION=" + json.dumps(summary, sort_keys=True), flush=True)
