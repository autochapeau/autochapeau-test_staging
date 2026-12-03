"""Rollback-only checks for film length, preparation and category brand filtering."""
import importlib.util
from pathlib import Path
import socket
import sys

from odoo.modules.module import get_module_path
from odoo.tests import loader
from odoo.tests.suite import OdooSuite

assert env.cr.dbname == "autochapeau_prod_test"
for addon, version in (("sales_region_commission", "17.0.6.5.0"), ("workorder_service_components", "17.0.5.1.0")):
    installed = env["ir.module.module"].search([("name", "=", addon)])
    assert installed.state == "installed" and installed.latest_version == version, (addon, installed.latest_version)
source = Path(get_module_path("workorder_service_components")) / "tests/test_service_materials.py"
name = "odoo.addons.workorder_service_components.tests.test_service_materials"
spec = importlib.util.spec_from_file_location(name, source)
module = importlib.util.module_from_spec(spec)
sys.modules[name] = module
spec.loader.exec_module(module)
cls = module.TestServiceMaterials
cases = [cls(name) for name in cls.__dict__ if name.startswith("test_") and callable(getattr(cls, name))]
original_connect, original_connect_ex = socket.socket.connect, socket.socket.connect_ex

def no_external_material_network(*args, **kwargs):
    raise RuntimeError("External networking is disabled during material verification")

socket.socket.connect = socket.socket.connect_ex = no_external_material_network
try:
    result = loader.run_suite(OdooSuite(cases))
    print("TINTING_MATERIAL_TESTS", result.testsRun, result.failures_count, result.errors_count, result.skipped)
    assert result.testsRun >= 92 and result.failures_count == result.errors_count == result.skipped == 0
finally:
    socket.socket.connect, socket.socket.connect_ex = original_connect, original_connect_ex
    env.cr.rollback()
