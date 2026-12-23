def migrate(cr, version):
    # Explicit assignments already superseded ALL warehouse links for their users.
    cr.execute("""
        INSERT INTO workshop_access_scope
            (company_id, user_id, level, warehouse_id, warehouse_access, all_branches,
             create_uid, create_date, write_uid, write_date)
        SELECT w.company_id, l.user_id, 'warehouse', w.id, l.access, false,
               1, now() AT TIME ZONE 'UTC', 1, now() AT TIME ZONE 'UTC'
        FROM old_workshop_links l JOIN stock_warehouse w ON w.id = l.warehouse_id
        WHERE NOT EXISTS (SELECT 1 FROM workshop_access_scope s WHERE s.user_id = l.user_id)
    """)
