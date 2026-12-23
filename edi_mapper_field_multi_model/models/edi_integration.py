# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    mapping_model_ids = fields.One2many(
        "edi.field.mapping.model",
        "integration_id",
        string="Linked By",
        copy=True,
        help="How the records of each model of the field mapping are linked. A model not listed is linked to the"
        " external ID of the received record, in the remote object of the integration.",
    )

    @api.constrains("field_ids", "mapping_model_ids", "object_id")
    def _check_mapping_models(self):
        for integration in self.filtered(lambda integration: integration.mapper == "field_mapping"):
            targets = [(edi_object, path) for _model, _lines, edi_object, path in integration._edi_mapping_groups()]
            if len(set(targets)) < len(targets):
                raise ValidationError(
                    self.env._(
                        "The models of the field mapping of integration %s must be linked in different remote objects"
                        " or by different external ID paths (tab Mapping, Linked By).",
                        integration.display_name,
                    )
                )

    def _edi_field_mapping_ready(self):
        # each line has its model: the integration needs none
        self.ensure_one()
        return self.direction == "in"

    def _edi_mapping_groups(self):
        """One group per model of the lines, in the order of their first line, linked as set in Linked By."""
        self.ensure_one()
        groups = []
        for model in dict.fromkeys(self.field_ids.mapped("model_id")):
            row = self.mapping_model_ids.filtered(lambda row, model=model: row.model_id == model)[:1]
            groups.append(
                (
                    model.model,
                    self.field_ids.filtered(lambda line, model=model: line.model_id == model),
                    row.object_id or self.object_id,
                    row.external_id_path or False,
                )
            )
        return groups
