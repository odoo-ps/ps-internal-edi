# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo import fields, models
from odoo.exceptions import UserError, ValidationError

from ..tools import is_empty


class EdiObject(models.Model):
    """A type of data of a remote system (customer, invoice, case, ...).

    The remote identifiers are only unique within a type of data, so the links between remote
    identifiers and Odoo records belong to it: the integrations of one object (import and export of
    customers) share them. Objects and Odoo models are not one to one, each link has its model:

    - several objects for one model: companies and persons (both ``res.partner``), bills and invoices
      (both ``account.move``), whose identifiers never mix;
    - several models for one object: a remote case linked to a lead (``crm.lead``) or to a partner
      (``res.partner``), each integration of the object writing in its own model.
    """

    _name = "edi.object"
    _description = "EDI Remote Object"
    _order = "connection_id, name, id"

    name = fields.Char(
        required=True,
        translate=False,
        help="Name of this type of data in the remote system, e.g. Customer. It cannot be changed once created: a"
        " custom mapper may be bound to it.",
    )
    active = fields.Boolean(default=True)
    connection_id = fields.Many2one("edi.connection", required=True, index=True, ondelete="cascade")
    company_id = fields.Many2one(related="connection_id.company_id", store=True)
    link_ids = fields.One2many("edi.link", "object_id")
    link_count = fields.Integer(compute="_compute_link_count")
    integration_ids = fields.One2many("edi.integration", "object_id")
    integration_count = fields.Integer(compute="_compute_integration_count")

    _name_uniq = models.UniqueIndex("(connection_id, name)", "A connection cannot have two objects with the same name.")

    def _compute_link_count(self):
        counts = dict(self.env["edi.link"]._read_group([("object_id", "in", self.ids)], ["object_id"], ["__count"]))
        for edi_object in self:
            edi_object.link_count = counts.get(edi_object, 0)

    def _compute_integration_count(self):
        counts = dict(
            self.env["edi.integration"]._read_group([("object_id", "in", self.ids)], ["object_id"], ["__count"])
        )
        for edi_object in self:
            edi_object.integration_count = counts.get(edi_object, 0)

    def write(self, vals):
        if "name" in vals and any(edi_object.name != vals["name"] for edi_object in self):
            raise UserError(
                self.env._("The name of a remote object cannot be changed: a custom mapper may be bound to it.")
            )
        return super().write(vals)

    def action_open_links(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Links of %s", self.display_name),
            "res_model": "edi.link",
            "view_mode": "list,form",
            "domain": [("object_id", "=", self.id)],
            "context": {"default_object_id": self.id},
        }

    def action_open_integrations(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Integrations of %s", self.display_name),
            "res_model": "edi.integration",
            "view_mode": "list,form",
            "domain": [("object_id", "=", self.id)],
            "context": {"default_object_id": self.id},
        }

    # ------------------------------------------------------------
    # Mapper
    # ------------------------------------------------------------

    def _edi_mapper(self, integration, content):
        """The todo of content received by ``integration``: what to do in Odoo for each record of a batch.

        By default, the mapper of the integration (``mapper``, e.g. a server action or a field mapping, added by
        their modules). A client module implements here what the configuration cannot express, for its remote
        object (with the mapper Custom), calling ``super()`` for the others::

            def _edi_mapper(self, integration, content):
                if self.name != "ACME Order":
                    return super()._edi_mapper(integration, content)
                linked = self._get_records(list(content), model=integration.model)
                todo = EdiTodo()
                for external_id, entry in content.items():
                    vals = {"client_order_ref": entry["values"]["ref"], ...}
                    if order := linked.get(external_id):
                        todo.update(external_id, order.ids, vals)
                    else:
                        todo.create(external_id, vals)
                return todo

        :edi-hook: client
        :param edi.integration integration: the incoming integration
        :param EdiContent content: the records of the batch,
            ``{external_id: {"operation": "write" | "unlink" | "command", "values": {...}}}``
        :return: the todo, an ``EdiTodo`` (or a plain dict of the same shape): ``{external_id: operation}``
            (or a list of operations), an operation being ``(Command.CREATE, {values})``, ``(Command.UPDATE, ids, {values})``, ``(Command.UNLINK, ids)``
            or ``("method_name", ids, {arguments})`` (a public method of the model). The records created or
            updated are linked to the external ID. A record of the content left out has nothing to do.
        """
        self.ensure_one()
        return integration._edi_map_content(content)

    # ------------------------------------------------------------
    # Links
    # ------------------------------------------------------------

    def _get_records(self, external_ids, model=None):
        """Odoo records linked to ``external_ids``, archived ones included.

        :param list[str] external_ids: remote identifiers
        :param str model: only the records of this model (the links to other models are left out)
        :return: ``{external_id: record}``, without the identifiers that have no link; the records can be of
            several models when ``model`` is not given
        :rtype: dict
        """
        self.ensure_one()
        external_ids = [str(external_id) for external_id in external_ids if not is_empty(external_id)]
        if not external_ids:
            return {}
        domain = [("object_id", "=", self.id), ("external_id", "in", external_ids)]
        if model:
            domain.append(("model", "=", model))
        links = self.env["edi.link"].search_fetch(domain, ["external_id", "model", "res_id"])
        result = {}
        for link_model in set(links.mapped("model")):
            if link_model not in self.env:
                continue
            model_links = links.filtered(lambda link, link_model=link_model: link.model == link_model)
            records = self.env[link_model].browse(model_links.mapped("res_id")).exists()
            result |= {
                link.external_id: records.browse(link.res_id) for link in model_links if link.res_id in records._ids
            }
        return result

    def _get_external_ids(self, records):
        """Remote identifiers of ``records``.

        :return: ``{record id: external_id}``, without the records that have no link
        :rtype: dict
        """
        self.ensure_one()
        if not records:
            return {}
        links = self.env["edi.link"].search_fetch(
            [("object_id", "=", self.id), ("model", "=", records._name), ("res_id", "in", records.ids)],
            ["external_id", "res_id"],
        )
        return {link.res_id: link.external_id for link in links}

    def _link(self, pairs):
        """Link records to remote identifiers, creating or updating the links.

        A record linked to another identifier gets the new one (the remote system changed it). An
        identifier linked to another record is an error: it would silently move data to another
        record.

        :param pairs: ``(record, external_id)`` pairs
        :raise ValidationError: if an identifier is already linked to another record
        :rtype: edi.link
        """
        self.ensure_one()
        # the same record or identifier twice: the last pair wins
        by_record_key = {
            (record._name, record.id): (record, str(external_id))
            for record, external_id in pairs
            if record and not is_empty(external_id)
        }
        pairs = list({external_id: (record, external_id) for record, external_id in by_record_key.values()}.values())
        if not pairs:
            return self.env["edi.link"]
        Link = self.env["edi.link"]
        links = Link.search(
            [
                ("object_id", "=", self.id),
                "|",
                ("res_id", "in", [record.id for record, _external_id in pairs]),
                ("external_id", "in", [external_id for _record, external_id in pairs]),
            ]
        )
        by_record = {(link.model, link.res_id): link for link in links}
        by_external_id = {link.external_id: link for link in links}
        now = fields.Datetime.now()
        result = Link
        to_create = []
        for record, external_id in pairs:
            link = by_external_id.get(external_id)
            if link and (link.model, link.res_id) != (record._name, record.id):
                raise ValidationError(
                    self.env._(
                        "%(external_id)s is already linked to %(record)s in %(object)s.",
                        external_id=external_id,
                        record=link.res_name or link.res_id,
                        object=self.display_name,
                    )
                )
            link = link or by_record.get((record._name, record.id))
            if link:
                link.write({"external_id": external_id, "last_sync_date": now})
                result |= link
            else:
                to_create.append(
                    {"object_id": self.id, "model": record._name, "res_id": record.id, "external_id": external_id}
                )
        if to_create:
            result |= Link.create([dict(vals, last_sync_date=now) for vals in to_create])
        return result
