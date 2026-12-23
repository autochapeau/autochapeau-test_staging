def migrate(cr, version):
    # Snapshot the old M2M links before Odoo reconciles the model fields.
    cr.execute("""
        CREATE TEMP TABLE old_workshop_links ON COMMIT DROP AS
        SELECT stock_warehouse_id AS warehouse_id, res_users_id AS user_id,
               CASE WHEN bool_and(orders) THEN 'orders'
                    WHEN bool_or(orders) THEN 'both' ELSE 'tasks' END AS access
        FROM (
            SELECT stock_warehouse_id, res_users_id, TRUE AS orders FROM stock_warehouse_work_order_manager_rel
            UNION ALL
            SELECT stock_warehouse_id, res_users_id, FALSE AS orders FROM stock_warehouse_workshop_task_manager_rel
        ) links
        GROUP BY stock_warehouse_id, res_users_id
    """)
