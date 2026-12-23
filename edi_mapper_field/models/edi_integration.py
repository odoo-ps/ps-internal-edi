# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.edi_base.tools import EdiTodo, get_path, is_empty


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    mapper = fields.Selection(
        selection_add=[("field_mapping", "Field Mapping")],
        ondelete={"field_mapping": "set default"},
    )
    field_ids = fields.One2many("edi.field.mapping", "integration_id", string="Field Mapping", copy=True)

    @api.constrains("mapper", "model_id", "direction")
    def _check_field_mapping(self):
        for integration in self:
            if integration.mapper == "field_mapping" and not integration._edi_field_mapping_ready():
                raise ValidationError(
                    self.env._(
                        "The field mapping of integration %s needs an incoming integration with a model.",
                        integration.display_name,
                    )
                )

    def _edi_field_mapping_ready(self):
        """Whether the field mapping can be used: an incoming integration with a model."""
        self.ensure_one()
        return self.direction == "in" and bool(self.model_id)

    def _edi_map_content(self, content):
        if self.mapper == "field_mapping":
            return self._edi_map_fields(content)
        return super()._edi_map_content(content)

    def _edi_mapping_groups(self):
        """The field mapping lines by model, with how the records of each model are linked.

        One group, the model of the integration, linked to the external IDs of the content in the remote object
        of the integration. ``edi_multi_model`` maps several models, each linked in its own remote object.

        :return: a list of ``(model name, lines, edi.object, external ID path)``, the path being ``False`` for the
            external ID of the received record

        :edi-hook: framework
        """
        self.ensure_one()
        return [(self.model, self.field_ids, self.object_id, False)]

    def _edi_map_fields(self, content):
        """The todo of received content, with the field mapping of the integration, model by model
        (``_edi_mapping_groups``): create the records not linked yet (or link the existing record that has the
        values of the key fields), update the linked ones (only the fields whose value changes). ``unlink`` and
        ``command`` operations apply to the record of the first model: delete it, or call a method. A record
        whose values cannot be read fails alone.

        :param EdiContent content: the records of the batch
        :rtype: EdiTodo
        """
        self.ensure_one()
        todo = EdiTodo()
        for index, (model, lines, edi_object, path) in enumerate(
            self._edi_mapping_groups()
        ):
            # the external ID of each received record in the remote object of the model
            external_ids = {
                key: key
                if not path
                else _external_id(get_path(entry.get("values") or {}, path))
                for key, entry in content.items()
            }
            linked = edi_object._get_records(
                [eid for eid in external_ids.values() if eid], model=model
            )
            # the records that cannot be matched by the key fields: already linked, or matched by another record
            taken = None
            # the operations name the model only when it is not the one of the integration
            op_model = None if model == self.model else model
            for key, entry in content.items():
                external_id = external_ids[key]
                if todo.error(key) or not external_id:
                    continue
                record = linked.get(external_id)
                values = entry.get("values") or {}
                if entry["operation"] != "write":
                    if index:
                        continue
                    if entry["operation"] == "unlink":
                        if record:
                            todo.unlink(key, record.ids, model=op_model)
                    elif record:
                        todo.call(
                            key, entry["command"], record.ids, values, model=op_model
                        )
                    else:
                        todo.fail(
                            key,
                            UserError(
                                self.env._(
                                    "No record linked to %s: nothing to call.", key
                                )
                            ),
                        )
                    continue
                try:
                    if not record and lines.filtered("use_as_key"):
                        if taken is None:
                            taken = set(
                                self
                                .env["edi.link"]
                                .search([
                                    ("object_id", "=", edi_object.id),
                                    ("model", "=", model),
                                ])
                                .mapped("res_id")
                            )
                        if record := lines._edi_match(values, taken):
                            taken.add(record.id)
                            # written even without change, to link it
                            todo.update(
                                key,
                                record.ids,
                                lines._edi_changed(
                                    record, lines._edi_values(values, create=False)
                                ),
                                model=op_model,
                            )
                            continue
                    if record:
                        if changed := lines._edi_changed(
                            record, lines._edi_values(values, create=False)
                        ):
                            todo.update(key, record.ids, changed, model=op_model)
                    else:
                        todo.create(
                            key, lines._edi_values(values, create=True), model=op_model
                        )
                except UserError as e:
                    todo.fail(key, e)
        return todo

    def _edi_link_executed(self, pairs, content):
        """Link the records written by the todo to their external ID.

        With the field mapping, each record is linked in the remote object of its model (``_edi_mapping_groups``).

        :param list pairs: ``(external ID of the content, record)``, in the order they were written
        :param EdiContent content: the content of the batch
        """
        if self.mapper != "field_mapping":
            return super()._edi_link_executed(pairs, content)
        groups = {
            model: (edi_object, path)
            for model, _lines, edi_object, path in self._edi_mapping_groups()
        }
        by_object = {}
        for key, record in pairs:
            edi_object, path = groups.get(record._name, (self.object_id, False))
            values = (content.get(key) or {}).get("values") or {}
            if external_id := key if not path else _external_id(get_path(values, path)):
                by_object.setdefault(edi_object, []).append((record, external_id))
        for edi_object, object_pairs in by_object.items():
            edi_object._link(object_pairs)


def _external_id(value):
    """An external ID read in received values, as text (``None`` when empty)."""
    return None if is_empty(value) else str(value)
