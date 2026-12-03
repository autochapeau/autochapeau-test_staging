import importlib.util
from pathlib import Path

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.modules.module import get_module_path

from .test_target_tiers import TestTargetTiers


class TestTargetBonus(TestTargetTiers):
    def bonus_rule(self, **values):
        self._archive_rates()
        self.target(amount=10000).action_distribute_members()
        return self._shared_rule(apply_target_bonus=True, **values)

    def post(self, price, discount=0):
        move = self.invoice(price=price, discount=discount)
        move.action_post()
        return move, self.entries(move)

    def test_exact_bonus_boundaries_and_existing_snapshots(self):
        self.bonus_rule()
        snapshots = []
        for price, achievement, rate in ((13499, 134.99, 4), (1, 135, 5),
                                         (1500, 150, 5), (1, 150.01, 6)):
            move, entry = self.post(price)
            self.assertAlmostEqual(entry.achievement_percent, achievement)
            self.assertAlmostEqual(entry.rate, rate)
            self.assertAlmostEqual(entry.amount, price * rate / 100)
            snapshots.append((entry, rate))
            for old, old_rate in snapshots:
                self.assertAlmostEqual(old.rate, old_rate)
        move._snapshot_commissions()
        self.assertEqual(len(self.entries(move)), 1)

    def test_35_and_50_percent_achievement_do_not_mean_excess_target(self):
        self.bonus_rule()
        _, first = self.post(3500)
        _, second = self.post(1500)
        self.assertEqual(first.rate, 4)
        self.assertEqual(second.achievement_percent, 50)
        self.assertEqual(second.rate, 4)

    def test_discount_penalty_combines_with_target_bonus(self):
        self.bonus_rule(apply_discount_adjustment=True)
        _, entry = self.post(18000, discount=25)
        self.assertEqual(entry.achievement_percent, 135)
        self.assertAlmostEqual(entry.rate, 4 * 1.25 * .75)
        self.assertAlmostEqual(entry.base, 13500)

    def test_no_discount_reward_combines_with_target_bonus(self):
        self.bonus_rule(apply_discount_adjustment=True)
        _, entry = self.post(13500)
        self.assertAlmostEqual(entry.rate, 4 * 1.25 * 1.2)

    def test_manual_bonus_tiers_are_not_increased_again(self):
        self._archive_rates()
        self.target(amount=10000).action_distribute_members()
        self._shared_rule(apply_target_bonus=False, tier_ids=[Command.create({
            'kind': 'product', 'category_id': self.category.id,
            'achievement_from': 135, 'achievement_to': 150, 'rate': 5,
        })])
        _, entry = self.post(14000)
        self.assertEqual(entry.rate, 5)

    def test_automatic_bonus_rejects_explicit_bonus_tiers(self):
        rule = self.bonus_rule()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rule.tier_ids.achievement_from = 135
        rule.apply_target_bonus = False
        rule.tier_ids.achievement_from = 135
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rule.apply_target_bonus = True

    def test_fixed_percentage_does_not_require_target_or_add_bonus(self):
        self._archive_rates()
        rule = self.env['sales.commission.rule'].create({
            'name': 'Fixed base remains fixed', 'user_ids': [Command.set(self.alice.ids)],
            'category_id': self.category.id, 'rate': 4, 'date_from': '2026-11-01',
            'apply_target_bonus': True,
        })
        self.assertEqual(rule.calculation_method, 'fixed')
        _, entry = self.post(20000)
        self.assertEqual(entry.rate, 4)

    def test_upgrade_preserves_manual_rules_and_is_idempotent(self):
        rule = self.bonus_rule()
        self.env.flush_all()
        self.cr.execute('UPDATE sales_commission_rule SET apply_target_bonus=NULL WHERE id=%s', [rule.id])
        path = Path(get_module_path('sales_region_commission')) / 'migrations/17.0.6.5.0/pre-migration.py'
        spec = importlib.util.spec_from_file_location('target_bonus_pre_migration', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.cr, '17.0.6.4.0')
        rule.invalidate_recordset(['apply_target_bonus'])
        self.assertFalse(rule.apply_target_bonus)
        rule.apply_target_bonus = True
        self.env.flush_all()
        migration.migrate(self.cr, '17.0.6.4.0')
        rule.invalidate_recordset(['apply_target_bonus'])
        self.assertTrue(rule.apply_target_bonus)
