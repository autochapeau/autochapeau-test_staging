def migrate(cr, version):
    cr.execute("ALTER TABLE sale_order ADD COLUMN IF NOT EXISTS commission_discount_target_mode varchar")
    cr.execute("""
        UPDATE sale_order
           SET commission_discount_target_mode = 'excess'
         WHERE commission_discount_target_mode IS NULL
           AND discount_approved AND commission_discount_limit_saved
           AND commission_discount_target_amount > 0
    """)
