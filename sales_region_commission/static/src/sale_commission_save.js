/** @odoo-module **/

import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { x2ManyCommands } from "@web/core/orm_service";
import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";

patch(FormController.prototype, {
    async save(params) {
        const record = this.model.root;
        if (this.props.resModel !== "sale.order" || !record.data.order_line) {
            return super.save(params);
        }
        if (this.commissionSavePending) {
            return false;
        }
        this.commissionSavePending = true;
        try {
            if (await record.isDirty() && !(await this.confirmCommissionSave(record))) {
                return false;
            }
            return await super.save(params);
        } finally {
            this.commissionSavePending = false;
        }
    },

    async confirmCommissionSave(record) {
        const { company_id: company, order_line: lines, state, user_id: salesperson } = record.data;
        if (!company || salesperson?.[0] !== this.user.userId || state === "cancel") {
            return true;
        }

        // Use the same commands as Save so edits made on other pages count too.
        const changes = new Map();
        for (const [operation, id, values] of lines._getCommands({ withReadonly: true })) {
            if (operation === x2ManyCommands.CREATE || operation === x2ManyCommands.UPDATE) {
                changes.set(id, { ...changes.get(id), ...values });
            }
        }
        const productIds = new Set();
        const lineIds = [];
        for (const id of lines.currentIds) {
            const values = changes.get(id) || {};
            if (values.display_type || values.is_downpayment) {
                continue;
            }
            if (values.product_id) {
                productIds.add(values.product_id);
            } else if (!("product_id" in values) && Number.isInteger(id)) {
                lineIds.push(id);
            }
        }
        if (!productIds.size && !lineIds.length) {
            return true;
        }
        const body = await this.orm.call("sale.order", "get_commission_save_summary", [
            company[0], [...productIds], record.resId || false, lineIds,
        ], { context: record.context });
        if (!body) {
            return true;
        }

        return new Promise((resolve) => {
            let confirmed = false;
            this.dialogService.add(ConfirmationDialog, {
                title: _t("Your net commission this month"),
                body: record.data.service_commission_preview
                    ? [_t("Service commission (estimate at the 100% tier)"),
                       record.data.service_commission_preview, "", body].join("\n")
                    : body,
                confirmLabel: _t("Continue saving"),
                cancelLabel: _t("Back to editing"),
                confirm: () => { confirmed = true; },
                cancel: () => {},
            }, { onClose: () => resolve(confirmed) });
        });
    },
});
