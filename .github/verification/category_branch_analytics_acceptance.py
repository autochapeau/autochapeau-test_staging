import json
import socket

from lxml import etree

from odoo import tools
from odoo.modules.module import get_manifest
from odoo.tests import loader

assert env.cr.dbname == "autochapeau_prod_test"
addons = ["partner_management"]
modules = env["ir.module.module"].search([("name", "in", addons)])
assert len(modules) == len(addons)
for module in modules:
    assert module.state == "installed" and module.latest_version == get_manifest(module.name)["version"] == "17.0.1.6.13"

for model, view, xpath in (
    ("res.users", "base.view_users_form", "//page[@name='preferences']//field[@name='sales_analytic_account_id']"),
    ("product.category", "product.product_category_form_view",
     "//page[@name='sales_analytics']//button[@name='action_configure_branch_analytics']"),
    ("product.category", "product.product_category_form_view",
     "//group[@name='category_default']/field[@name='sales_analytic_account_id']"),
    ("category.branch.analytic.wizard", "partner_management.category_branch_analytic_wizard_form",
     "//field[@name='line_ids']/tree[@editable='bottom']/field[@name='account_id']"),
):
    arch = etree.fromstring(env[model].get_view(env.ref(view).id, "form")["arch"])
    assert arch.xpath(xpath), (model, xpath)

env.cr.rollback()
tools.config["test_tags"] = "/partner_management:TestSalesAnalyticPriority"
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
assert summary == {"tests": 1, "failures": 0, "errors": 0, "skipped": 0}, summary
print("TEST_CATEGORY_BRANCH_ANALYTICS_REGRESSION=" + json.dumps(summary, sort_keys=True), flush=True)
