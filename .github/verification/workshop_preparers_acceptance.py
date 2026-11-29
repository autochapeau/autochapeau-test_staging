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

warehouse_view = env["stock.warehouse"].get_view(env.ref("stock.view_warehouse").id, "form")
assert etree.fromstring(warehouse_view["arch"]).xpath(
    "//field[@name='workshop_preparer_ids'][@widget='many2many_tags']"
)
preparation_form = env.ref(f"{addon}.workshop_material_preparation_form")
assert preparation_form._get_combined_arch().xpath(
    "//field[@name='user_ids'][@widget='many2many_tags'][@groups='work_orders.group_workshop_manager']"
)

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
