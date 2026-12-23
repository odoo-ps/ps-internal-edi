# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import fields, models


class EdiFieldMappingModel(models.Model):
    _name = "edi.field.mapping.model"
    _description = "EDI Mapped Model"
    _order = "id"

    integration_id = fields.Many2one("edi.integration", required=True, index=True, ondelete="cascade")
    model_id = fields.Many2one(
        "ir.model", string="Odoo Model", required=True, ondelete="cascade", domain=[("transient", "=", False)]
    )
    object_id = fields.Many2one(
        "edi.object",
        string="Remote Object",
        required=True,
        ondelete="cascade",
        help="The records of the model are linked to external IDs of this remote object.",
    )
    external_id_path = fields.Char(
        string="External ID Path",
        help="Dotted path of the external ID in the received record, e.g. customer.id. Empty: the external ID of"
        " the received record.",
    )

    _model_uniq = models.UniqueIndex("(integration_id, model_id)", "A model is linked once per integration.")
