# Part of Odoo. See LICENSE file for full copyright and licensing details.
import contextlib
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError

from odoo.addons.base.tests.common import BaseCommon
from odoo.addons.edi_base.tools import EdiMessage


class EdiIntegrationCommon(BaseCommon):
    _test_user_groups = ("base.group_system",)  # integrations are managed by administrators only

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.connection = cls.env["edi.connection"].create(
            {"name": "ACME", "transport": "http", "url": "https://api.example.com/v1"}
        )
        partner_model = cls.partner_model = cls.env["ir.model"]._get("res.partner")
        cls.customer = cls.env["edi.object"].create({"name": "Customer", "connection_id": cls.connection.id})
        cls.integration_in = cls.env["edi.integration"].create(
            {
                "name": "Import Customers",
                "direction": "in",
                "connection_id": cls.connection.id,
                "object_id": cls.customer.id,
                "model_id": partner_model.id,
                "path": "customers",
                "items_path": "data",
                "external_id_path": "id",
                "retry_delay": 0,
            }
        )
        cls.integration_out = cls.env["edi.integration"].create(
            {
                "name": "Export Customers",
                "direction": "out",
                "connection_id": cls.connection.id,
                "object_id": cls.customer.id,
                "model_id": partner_model.id,
                "path": "customers",
                "external_id_path": "id",
                "domain": "[('ref', '=like', 'TEST%')]",
                "retry_delay": 0,
            }
        )

    def setUp(self):
        super().setUp()
        # the mapper Custom of the integrations: map_in and map_out, that a test can replace
        Object, Integration = self.registry["edi.object"], self.registry["edi.integration"]
        mapper, map_out = Object._edi_mapper, Integration._edi_map_out

        def edi_mapper(edi_object, integration, content):
            if integration.mapper != "custom":
                return mapper(edi_object, integration, content)
            return self.map_in(integration, content)

        def edi_map_out(integration, records):
            if integration.mapper != "custom":
                return map_out(integration, records)
            return self.map_out(integration, records)

        self.patch(Object, "_edi_mapper", edi_mapper)
        self.patch(Integration, "_edi_map_out", edi_map_out)

    @staticmethod
    def map_in(integration, content):
        """The todo of the content: create or update the partners; "fail" updates a record that does not exist."""
        linked = integration.object_id._get_records(list(content), model=integration.model)
        todo = {}
        for external_id, entry in content.items():
            values = entry["values"]
            vals = {"name": values["name"], "email": values.get("email")}
            if values.get("fail"):
                todo[external_id] = (1, [999999999], vals)
            elif external_id in linked:
                todo[external_id] = (1, linked[external_id].ids, vals)
            else:
                todo[external_id] = (0, vals)
        return todo

    @staticmethod
    def map_out(integration, records):
        if any(record.name == "Broken" for record in records):
            raise UserError("Cannot send Broken")
        return [{"id": record.ref, "name": record.name} for record in records]

    def patch_transport(self, received=(), send_errors=None, acknowledge_errors=None):
        """Replace the transport of the connections.

        :param received: messages (or a function of the path returning them) given by ``_edi_receive``
        :param send_errors: function of the sent content returning an exception to raise, if any
        :param acknowledge_errors: function of the message name returning an exception to raise, if any
        :return: the list of the calls to ``_edi_send``, as ``(path, content, name)``
        """
        sent = []
        acknowledged = []
        Connection = self.registry["edi.connection"]

        def receive(connection, session, path, **kwargs):
            return list(received(path) if callable(received) else received)

        def send(connection, session, path, content, *, name=None, **kwargs):
            if send_errors and (error := send_errors(path, content)):
                raise error
            sent.append((path, content, name))

        def acknowledge(connection, session, message, success):
            if acknowledge_errors and (error := acknowledge_errors(message.name)):
                raise error
            acknowledged.append((message.name, success))

        for name, function in [
            ("_edi_connect", lambda connection: contextlib.nullcontext()),
            ("_edi_receive", receive),
            ("_edi_send", send),
            ("_edi_acknowledge", acknowledge),
        ]:
            self.startPatcher(patch.object(Connection, name, function))
        self.acknowledged = acknowledged
        return sent

    def dispatch(self):
        """Run the queue manager, without committing.

        :return: the work units committed (one per synchronization run)
        """
        commits = []

        def commit_progress(cron, processed=0, *, remaining=None, deactivate=False):
            commits.append(processed)
            return 1000

        with patch.object(self.registry["ir.cron"], "_commit_progress", commit_progress):
            self.env["edi.integration"]._cron_manage_queue()
        return commits

    def collect(self, integration, trigger="manual", options=None):
        """Queue a collect of ``integration`` and run it (only it, not what it queues).

        :return: the collect synchronization
        """
        sync = integration._edi_request_collect(trigger, options=options)
        sync.write({"state": "running", "start_date": fields.Datetime.now()})
        integration._edi_run(sync)
        return sync

    @staticmethod
    def syncs(integration, **values):
        """The synchronizations of ``integration`` matching ``values`` (e.g. ``state="pending"``), oldest first."""
        return integration.synchronization_ids.filtered(
            lambda sync: all(sync[name] == value for name, value in values.items())
        ).sorted("id")

    def queued(self, integration):
        """The records queued for ``integration``: external IDs (incoming) or record IDs (outgoing), in order."""
        return [
            key
            for sync in self.syncs(integration, state="pending", step="process")
            for key in (sync.content or sync.res_ids or [])
        ]

    @staticmethod
    def message(content, name="customers"):
        return EdiMessage(name=name, raw=content.encode() if isinstance(content, str) else content, ref=name)
