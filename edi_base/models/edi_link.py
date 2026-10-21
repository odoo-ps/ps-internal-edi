# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models
from odoo.tools import SQL


class EdiLink(models.Model):
    """The identifier of an Odoo record in a remote system, within a remote object: the
    ``ir.model.data`` of a remote system, ``(object, external_id)`` for ``(module, name)``.

    Used to update a record instead of creating it again, and to resolve the relations between
    records. Unique both ways within an object: one record (of any model) per identifier, one
    identifier per record.
    """

    _name = "edi.link"
    _description = "EDI Link"
    _order = "object_id, id desc"
    _rec_name = "external_id"

    object_id = fields.Many2one("edi.object", string="Remote Object", required=True, index=True, ondelete="cascade")
    connection_id = fields.Many2one(related="object_id.connection_id")
    model = fields.Char(string="Model", required=True, index=True)
    res_id = fields.Many2oneReference(model_field="model", required=True, string="Record ID")
    res_name = fields.Char(compute="_compute_res_name", string="Record")
    external_id = fields.Char(required=True, string="External ID")
    last_sync_date = fields.Datetime(readonly=True)

    _external_id_uniq = models.UniqueIndex(
        "(object_id, external_id)", "An external ID can only be linked to one record of a remote object."
    )
    _res_id_uniq = models.UniqueIndex(
        "(object_id, model, res_id)", "A record can only have one external ID per remote object."
    )

    @api.depends("model", "res_id")
    def _compute_res_name(self):
        for link in self:
            record = self.env[link.model].browse(link.res_id).exists() if link.model in self.env else None
            link.res_name = record.display_name if record else False

    def action_open_record(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": self.model,
            "res_id": self.res_id,
            "view_mode": "form",
        }

    @api.autovacuum
    def _gc_links(self):
        """Remove the links of the records that do not exist anymore."""
        for [model] in self.env.execute_query(SQL("SELECT DISTINCT model FROM edi_link")):
            if model not in self.env:
                continue
            self.env.cr.execute(
                SQL(
                    "DELETE FROM edi_link WHERE model = %s AND NOT EXISTS (SELECT FROM %s r WHERE r.id = edi_link.res_id)",
                    model,
                    SQL.identifier(self.env[model]._table),
                )
            )
