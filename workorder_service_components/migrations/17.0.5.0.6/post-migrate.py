def migrate(cr, version):
    cr.execute("""
        INSERT INTO workshop_warehouse_preparer_rel (warehouse_id, user_id)
        SELECT id, workshop_preparer_id
          FROM stock_warehouse
         WHERE workshop_preparer_id IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    cr.execute("""
        INSERT INTO workshop_preparation_user_rel (preparation_id, user_id)
        SELECT id, user_id
          FROM car_workshop_preparation
         WHERE user_id IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
