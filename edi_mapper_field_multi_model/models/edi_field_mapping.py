# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models


class EdiFieldMapping(models.Model):
    _inherit = "edi.field.mapping"

    model_id = fields.Many2one(
        "ir.model",
        string="Odoo Model",
        ondelete="cascade",
        domain=[("transient", "=", False)],
        help="The model written by the line. A new line takes the model of the last line changed.",
    )
    model = fields.Char(related="model_id.model")

    @api.constrains("model_id")
    def _check_model(self):
        self._check_field()

    @api.onchange("integration_id")
    def _onchange_integration_id(self):
        if not self.model_id:
            self.model_id = self._edi_default_model(self.integration_id, exclude=self)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("model_id") and vals.get("integration_id"):
                integration = self.env["edi.integration"].browse(vals["integration_id"])
                vals["model_id"] = self._edi_default_model(integration).id
        return super().create(vals_list)

    @api.model
    def _edi_default_model(self, integration, exclude=None):
        """The model of the last line changed of ``integration`` (the lines being edited first), else the model of
        the integration."""
        lines = integration.field_ids.filtered("model_id") - (exclude or self.browse())
        if lines:
            return max(lines, key=lambda line: (not line._origin, line.write_date or fields.Datetime.now())).model_id
        return integration.model_id
