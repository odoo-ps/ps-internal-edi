# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import ValidationError


class IrCron(models.Model):
    """The scheduled actions of an integration: each one queues a collect of the integration, with its options."""

    _inherit = "ir.cron"

    edi_integration_id = fields.Many2one(
        "edi.integration", string="EDI Integration", index="btree_not_null", ondelete="cascade"
    )
    trigger_options = fields.Json(help="Options given to the synchronizations it queues (a JSON object).")
    trigger_options_text = fields.Text(
        string="Options",
        compute="_compute_trigger_options_text",
        inverse="_inverse_trigger_options_text",
        help='Options given to the synchronizations it queues, as a JSON object, e.g. {"since_days": 1}.',
    )

    @api.depends("trigger_options")
    def _compute_trigger_options_text(self):
        for cron in self:
            cron.trigger_options_text = json.dumps(cron.trigger_options) if cron.trigger_options else False

    def _inverse_trigger_options_text(self):
        for cron in self:
            text = (cron.trigger_options_text or "").strip()
            if not text:
                cron.trigger_options = None
                continue
            try:
                options = json.loads(text)
            except ValueError as e:
                raise ValidationError(self.env._("The options must be JSON: %s", e)) from e
            if not isinstance(options, dict):
                raise ValidationError(self.env._('The options must be a JSON object, e.g. {"since_days": 1}.'))
            cron.trigger_options = options

    @api.model_create_multi
    def create(self, vals_list):
        model = self.env["ir.model"]._get("edi.integration")
        for vals in vals_list:
            if integration_id := vals.get("edi_integration_id"):
                integration = self.env["edi.integration"].browse(integration_id)
                vals.setdefault("name", integration._edi_cron_name())
                vals.setdefault("user_id", SUPERUSER_ID)
                vals.update(model_id=model.id, state="code", code=f"model.browse({integration_id})._edi_cron_trigger()")
        return super().create(vals_list)
