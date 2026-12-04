"""Rollback-only checks for the approved daily release, inside maintenance."""
import importlib.util
import os
from pathlib import Path
import socket
import sys
import types

from odoo.tests import loader
from odoo.tests.suite import OdooSuite

assert env.cr.dbname == os.environ["DAILY_RELEASE_DB"]
assert env.cr.dbname in ("autochapeau_prod_test", "autochapeau")
root = Path("/mnt/extra-addons/.github/verification")
original_connect = socket.socket.connect
def local_tests_only(sock, address):
    raise RuntimeError("External Python networking is disabled during release tests")
socket.socket.connect = local_tests_only
try:
    settings_source = (root / "requested_settings_checks.py").read_text(encoding="utf-8")
    settings_source = settings_source.replace(
        'assert env.cr.dbname == "autochapeau_prod_test"',
        'assert env.cr.dbname == os.environ["DAILY_RELEASE_DB"]',
    )
    exec(compile(settings_source, str(root / "requested_settings_checks.py"), "exec"), {"env": env, "os": os})
    package_name = "odoo.addons.sales_region_commission.tests"
    package = types.ModuleType(package_name)
    package.__path__ = [str(root / "addon_tests/sales_region_commission")]
    sys.modules[package_name] = package
    modules = {}
    for leaf in ("test_commission", "test_target_tiers", "test_discount_target", "test_target_bonus", "test_accounting", "test_ledger_review"):
        name = package_name + "." + leaf
        source = root / "addon_tests/sales_region_commission" / (leaf + ".py")
        spec = importlib.util.spec_from_file_location(name, source)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        modules[leaf] = module
    cls = modules["test_discount_target"].TestDiscountTarget
    cases = [cls(name) for name in cls.__dict__
             if name.startswith("test_") and callable(getattr(cls, name))]
    for name in ("test_discount_adjustment_uses_approved_meaning",
                 "test_shared_rule_uses_each_invoice_salespersons_target"):
        cases.append(modules["test_target_tiers"].TestTargetTiers(name))
    bonus_cls = modules["test_target_bonus"].TestTargetBonus
    cases.extend(bonus_cls(name) for name in bonus_cls.__dict__
                 if name.startswith("test_") and callable(getattr(bonus_cls, name)))
    for leaf, class_name in [('test_commission', 'TestCommissionStudio'), ('test_accounting', 'TestCommissionAccrual'), ('test_ledger_review', 'TestLedgerReview')]:
        cls = getattr(modules[leaf], class_name)
        cases.extend(cls(name) for name in cls.__dict__ if name.startswith('test_') and callable(getattr(cls, name)))
    result = loader.run_suite(OdooSuite(cases))
    print("DAILY_DISCOUNT_TARGET_TESTS", result.testsRun,
          result.failures_count, result.errors_count, result.skipped)
    assert result.testsRun >= 68 and result.failures_count == result.errors_count == result.skipped == 0
finally:
    socket.socket.connect = original_connect
    env.cr.rollback()
