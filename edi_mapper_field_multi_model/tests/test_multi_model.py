# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json

from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon
from odoo.addons.edi_mapper_field_multi_model import _post_init_hook


@tagged("post_install", "-at_install")
class TestMultiModel(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tag = cls.env["edi.object"].create({"name": "Tag", "connection_id": cls.connection.id})
        cls.category_model = cls.env["ir.model"]._get("res.partner.category")
        cls.integration_in.write(
            {
                "mapper": "field_mapping",
                "max_attempts": 1,
                "field_ids": [
                    cls._line("res.partner", "name", "name"),
                    cls._line("res.partner", "ref", "code", use_as_key=True),
                    cls._line("res.partner.category", "name", "tag.label"),
                ],
                "mapping_model_ids": [
                    (0, 0, {"model_id": cls.category_model.id, "object_id": cls.tag.id, "external_id_path": "tag.id"})
                ],
            }
        )

    @classmethod
    def _line(cls, model, field_name, remote_path, **vals):
        field = cls.env["ir.model.fields"]._get(model, field_name)
        return (0, 0, {"model_id": field.model_id.id, "field_id": field.id, "remote_path": remote_path, **vals})

    def _receive(self, *customers):
        self.patch_transport([self.message(json.dumps({"data": list(customers)}))])
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            return self.collect(self.integration_in)

    def test_two_models(self):
        """One received record writes a partner and a tag, each linked in its own remote object."""
        sync = self._receive(
            {"id": 1, "name": "Alice", "code": "A", "tag": {"id": "T1", "label": "VIP"}},
            {"id": 2, "name": "Bob", "code": "B"},
        )
        self.assertEqual(sync.state, "done")
        alice = self.customer._get_records(["1"])["1"]
        vip = self.tag._get_records(["T1"])["T1"]
        self.assertEqual((alice._name, alice.name), ("res.partner", "Alice"))
        self.assertEqual((vip._name, vip.name), ("res.partner.category", "VIP"))
        self.assertTrue(self.customer._get_records(["2"]), "no tag ID: only the partner")

        sync = self._receive({"id": 3, "name": "Carol", "code": "C", "tag": {"id": "T1", "label": "Gold"}})
        self.assertEqual(sync.state, "done")
        self.assertEqual(vip.name, "Gold", "the linked tag is updated, not created again")
        self.assertEqual(self.env["res.partner.category"].search_count([("name", "in", ("VIP", "Gold"))]), 1)

    def test_model_defaults(self):
        """A new line takes the model of the last line changed, then the one of the integration."""
        lines = self.integration_in.field_ids
        field = self.env["ir.model.fields"]._get("res.partner", "email")
        lines.filtered(lambda line: line.model == "res.partner")[:1].remote_path = "full_name"
        line = self.env["edi.field.mapping"].create(
            {"integration_id": self.integration_in.id, "field_id": field.id, "remote_path": "email"}
        )
        self.assertEqual(line.model, "res.partner")

        # lines made before the module was installed: of the model of the integration
        partner_lines = lines.filtered(lambda line: line.model == "res.partner")
        self.env.cr.execute("UPDATE edi_field_mapping SET model_id = NULL WHERE id IN %s", [tuple(partner_lines.ids)])
        partner_lines.invalidate_recordset(["model_id"])
        _post_init_hook(self.env)
        self.assertEqual(set(partner_lines.mapped("model")), {"res.partner"}, "the model of the integration")

    def test_checks(self):
        with self.assertRaisesRegex(ValidationError, "different remote objects"):
            self.integration_in.mapping_model_ids = [Command.clear()]
        self.integration_in.model_id = False  # not needed: each line has its model
