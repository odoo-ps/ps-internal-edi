# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.edi_base.tools import EdiTodo


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    mapper = fields.Selection(
        selection_add=[("server_action", "Server Action")],
        ondelete={"server_action": "set default"},
    )
    server_action_id = fields.Many2one(
        "ir.actions.server",
        domain="model_id and [('model_id', '=', model_id), ('state', '=', 'code')] or [('state', '=', 'code')]",
        ondelete="restrict",
        help="Incoming: run once per batch, with env.context['edi_content'] ({external_id: {'operation': ...,"
        " 'values': {...}}}), env.context['edi_linked'] ({external_id: record id}) and"
        " env.context['edi_trigger_options']; set action to the todo,"
        " {external_id: (Command.CREATE, {values}) or (Command.UPDATE, ids, {values}) or (Command.UNLINK, ids)"
        " or ('method', ids, {arguments})}.\n"
        "Outgoing: run on the records of the batch; set action to a list of dicts, one per record.",
    )

    @api.constrains("mapper", "server_action_id", "model_id")
    def _check_server_action(self):
        for integration in self:
            if integration.mapper != "server_action":
                continue
            if not integration.server_action_id:
                raise ValidationError(
                    self.env._(
                        "Integration %s needs a server action.",
                        integration.display_name,
                    )
                )
            if integration.server_action_id.state != "code" or (
                integration.model_id
                and integration.server_action_id.model_id != integration.model_id
            ):
                raise ValidationError(
                    self.env._(
                        "The server action of integration %(integration)s must execute code on model %(model)s.",
                        integration=integration.display_name,
                        model=integration.model,
                    )
                )

    @api.onchange("model_id")
    def _onchange_model_id(self):
        if (
            self.model_id
            and self.server_action_id
            and self.server_action_id.model_id != self.model_id
        ):
            self.server_action_id = False

    def _edi_map_content(self, content):
        """Run the server action once per batch: its ``action`` is the todo."""
        if self.mapper != "server_action":
            return super()._edi_map_content(content)
        links = self.object_id._get_records(list(content))
        linked = {
            key: record for key, record in links.items() if record._name == self.model
        }
        todo = self.server_action_id.with_context(
            active_model=self.model or self.server_action_id.model_id.model,
            active_ids=[record.id for record in linked.values()],
            edi_integration_id=self.id,
            edi_content=content,
            edi_linked={key: record.id for key, record in linked.items()},
            edi_links={key: [record._name, record.id] for key, record in links.items()},
            edi_trigger_options=self.env.context.get("edi_trigger_options") or {},
        ).run()
        return EdiTodo(todo or {})

    def _edi_map_out(self, records):
        """Run the server action on the records of the batch: its ``action`` is the list of their data."""
        if self.mapper != "server_action":
            return super()._edi_map_out(records)
        result = self.server_action_id.with_context(
            active_model=self.model,
            active_id=records[:1].id,
            active_ids=records.ids,
            edi_integration_id=self.id,
        ).run()
        if (
            not isinstance(result, list)
            or len(result) != len(records)
            or not all(
                isinstance(item, dict)
                or (isinstance(item, (list, tuple)) and len(item) == 2)
                for item in result
            )
        ):
            raise UserError(
                self.env._(
                    "The server action of integration %s must set action to a list of dicts, one per record.",
                    self.display_name,
                )
            )
        return result
