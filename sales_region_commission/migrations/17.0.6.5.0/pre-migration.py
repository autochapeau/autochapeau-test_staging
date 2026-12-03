def migrate(cr, version):
    # Existing rules may already encode 25% / 50% in their final tier rates.
    # Preserve all of them; only newly created rules default to automatic bonus.
    cr.execute("ALTER TABLE sales_commission_rule ADD COLUMN IF NOT EXISTS apply_target_bonus boolean")
    cr.execute("UPDATE sales_commission_rule SET apply_target_bonus = false WHERE apply_target_bonus IS NULL")
