def migrate(cr, version):
    # Historical amounts already include the applicable adjustment. The original components are unavailable.
    cr.execute("""
        UPDATE sales_commission_entry
           SET commission_base_amount = amount
         WHERE entry_kind = 'sale'
    """)
