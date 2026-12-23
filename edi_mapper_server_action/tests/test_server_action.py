# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon

# the todo of the content: create or update the partners
SERVER_ACTION_IN = """
todo = {}
linked = env.context["edi_linked"]
for external_id, entry in env.context["edi_content"].items():
    vals = {"name": env.context["edi_trigger_options"].get("prefix", "") + entry["values"]["name"]}
    if external_id in linked:
        todo[external_id] = (1, [linked[external_id]], vals)
    else:
        todo[external_id] = (0, vals)
action = todo
"""

SERVER_ACTION_OUT = """
action = [{"id": record.ref, "name": record.name} for record in records]
"""


@tagged("post_install", "-at_install")
class TestEdiServerAction(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.action_in, cls.action_out = cls.env["ir.actions.server"].create([
            {
                "name": "Import Customer",
                "model_id": cls.partner_model.id,
                "state": "code",
                "code": SERVER_ACTION_IN,
            },
            {
                "name": "Export Customers",
                "model_id": cls.partner_model.id,
                "state": "code",
                "code": SERVER_ACTION_OUT,
            },
        ])
        cls.integration_in.write({
            "mapper": "server_action",
            "server_action_id": cls.action_in.id,
        })
        cls.integration_out.write({
            "mapper": "server_action",
            "server_action_id": cls.action_out.id,
            "domain": "[('ref', '=', 'TEST000')]",
        })
        cls.partner = cls.env["res.partner"].create({
            "name": "Partner 0",
            "ref": "TEST000",
        })

    def test_in(self):
        """The server action gets the content, the linked records and the trigger options; its action is the todo."""
        received = [self.message(json.dumps({"data": [{"id": 1, "name": "Alice"}]}))]
        self.patch_transport(received)
        self.collect(self.integration_in, options={"prefix": "Ms "})
        alice = self.customer._get_records(["1"])["1"]
        self.assertEqual(alice.name, "Ms Alice")
        self.patch_transport([
            self.message(json.dumps({"data": [{"id": 1, "name": "Alicia"}]}))
        ])
        self.collect(self.integration_in)
        self.assertEqual(
            self.customer._get_records(["1"])["1"],
            alice,
            "the linked record is updated",
        )
        self.assertEqual(alice.name, "Alicia")

    def test_out(self):
        sent = self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(
            [json.loads(content) for _path, content, _name in sent],
            [[{"id": "TEST000", "name": "Partner 0"}]],
        )

        self.action_out.code = "action = {'name': 'not a list'}"
        self.integration_out.max_attempts = 1
        self.collect(self.integration_out)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            self.dispatch()
        failed = self.syncs(self.integration_out, state="error", step="process")
        self.assertIn("list of dicts", failed.error)

    def test_checks(self):
        with self.assertRaisesRegex(ValidationError, "needs a server action"):
            self.integration_in.server_action_id = False
        other = self.action_in.copy({
            "model_id": self.env["ir.model"]._get("res.users").id
        })
        with self.assertRaisesRegex(
            ValidationError, "must execute code on model res.partner"
        ):
            self.integration_in.server_action_id = other
