# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json
from datetime import date, datetime
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon


def _customers(*customers):
    return json.dumps({"data": list(customers)})


@tagged("post_install", "-at_install")
class TestEdiFieldMapping(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.integration_in.write({
            "mapper": "field_mapping",
            "max_attempts": 1,
            "field_ids": [
                cls._line("name", "name", required=True),
                cls._line("ref", "code", transform="upper"),
                cls._line("email", "contact.email", transform="strip"),
                cls._line("employee", "staff"),
                cls._line("color", "color"),
                cls._line("partner_latitude", "geo.lat", transform="round", digits=2),
                cls._line("type", "kind", default_value="contact"),
                cls._line("comment", "notes"),
            ],
        })

    @classmethod
    def _line(cls, field_name, remote_path, **vals):
        field = cls.env["ir.model.fields"]._get("res.partner", field_name)
        return (0, 0, {"field_id": field.id, "remote_path": remote_path, **vals})

    def _receive(self, *customers):
        self.patch_transport([self.message(_customers(*customers))])
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            return self.collect(self.integration_in)

    def _partner(self, external_id):
        return self.customer._get_records([external_id]).get(external_id)

    def test_create(self):
        sync = self._receive({
            "id": 1,
            "name": "Alice",
            "code": "a-1",
            "contact": {"email": "  alice@example.com "},
            "staff": "yes",
            "color": "3",
            "geo": {"lat": "50.4567"},
            "notes": "<p>VIP</p>",
        })
        self.assertEqual(sync.state, "done")
        partner = self._partner("1")
        self.assertRecordValues(
            partner,
            [
                {
                    "name": "Alice",
                    "ref": "A-1",
                    "email": "alice@example.com",
                    "employee": True,
                    "color": 3,
                    "partner_latitude": 50.46,
                    "type": "contact",
                }
            ],
        )
        self.assertIn("VIP", partner.comment)

    def test_update_only_changes(self):
        self._receive({"id": 1, "name": "Alice", "code": "a", "staff": False})
        partner = self._partner("1")
        Partner = self.registry["res.partner"]
        written = []
        write = Partner.write

        def spy(records, vals):
            if records == partner:
                written.append(dict(vals))
            return write(records, vals)

        with patch.object(Partner, "write", spy):
            self._receive({"id": 1, "name": "Alice", "code": "a", "staff": False})
            self.assertEqual(written, [], "nothing changed: nothing written")
            self._receive({"id": 1, "name": "Alice B.", "code": "a", "staff": False})
        self.assertEqual(written, [{"name": "Alice B."}], "only the changed field")
        self.assertEqual(partner.name, "Alice B.")

    def test_missing_and_empty_values(self):
        self._receive({
            "id": 1,
            "name": "Alice",
            "code": "a",
            "kind": "invoice",
            "color": 4,
        })
        partner = self._partner("1")
        self.assertEqual((partner.type, partner.color), ("invoice", 4))
        # missing: left as is on update; empty: cleared, or the default value
        self._receive({"id": 1, "name": "Alice", "code": None, "kind": ""})
        self.assertEqual(
            (partner.ref, partner.color, partner.type), (False, 4, "contact")
        )

    def test_record_errors(self):
        """A record that cannot be read fails alone, with the field and the path in its error."""
        sync = self._receive(
            {"id": 1, "name": "Alice"},
            {"id": 2, "code": "b"},
            {"id": 3, "name": "Carol", "color": "blue"},
            {"id": 4, "name": "Dan", "kind": "partner"},
            {"id": 5, "name": "Eve", "staff": "maybe"},
        )
        self.assertTrue(self._partner("1"))
        self.assertEqual(sync.state, "partial")
        failed = self.syncs(self.integration_in, state="error")
        self.assertEqual(list(failed.content), ["2", "3", "4", "5"])
        self.assertFalse(failed.todo, "no todo for records failed by the mapper")
        logs = "\n".join(filter(None, (sync | failed).log_ids.mapped("details")))
        self.assertIn("is required, no value at name", logs)
        self.assertIn("'blue' (at color) cannot be read", logs)
        self.assertIn("not one of contact", logs)
        self.assertIn("not a boolean", logs)

    def test_unlink(self):
        self._receive({"id": 1, "name": "Alice"})
        partner = self._partner("1")
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        with patch.object(
            type(self.integration_in),
            "_edi_parse",
            lambda integration, raw: {
                "1": {"operation": "unlink", "values": None},
                "2": {"operation": "unlink"},
            },
        ):
            sync = self.collect(self.integration_in)
        self.assertEqual(
            sync.state, "done", "a record never linked has nothing to delete"
        )
        self.assertFalse(partner.exists())

    def test_checks(self):
        with self.assertRaisesRegex(ValidationError, "simple type"):
            self.integration_in.field_ids = [self._line("parent_id", "parent")]
        with self.assertRaisesRegex(ValidationError, "needs a format"):
            self.integration_in.field_ids[0].transform = "date"
        with self.assertRaisesRegex(
            ValidationError, "incoming integration with a model"
        ):
            self.integration_out.mapper = "field_mapping"

    def test_conversions(self):
        """The types without a field on partners: dates and datetimes."""
        Line = self.env["edi.field.mapping"]
        cron = self.env["edi.integration"].new({
            "model_id": self.env["ir.model"]._get("ir.cron").id
        })
        rate = self.env["edi.integration"].new({
            "model_id": self.env["ir.model"]._get("res.currency.rate").id
        })

        def line(integration, model, field_name, **vals):
            field = self.env["ir.model.fields"]._get(model, field_name)
            return Line.new({
                "integration_id": integration.id,
                "field_id": field.id,
                "remote_path": "x",
                **vals,
            })

        day = line(rate, "res.currency.rate", "name")
        self.assertEqual(day._edi_convert("2026-12-22"), date(2026, 12, 22))
        self.assertEqual(day._edi_convert("2026-12-22T10:00:00"), date(2026, 12, 22))
        formatted = line(
            rate, "res.currency.rate", "name", transform="date", date_format="%d/%m/%Y"
        )
        self.assertEqual(formatted._edi_convert("22/12/2026"), date(2026, 12, 22))
        with self.assertRaisesRegex(UserError, "cannot be read"):
            formatted._edi_convert("2026-12-22")

        moment = line(cron, "ir.cron", "nextcall")
        self.assertEqual(
            moment._edi_convert("2026-12-22 10:00:00"), datetime(2026, 12, 22, 10, 0)
        )
        self.assertEqual(
            moment._edi_convert("2026-12-22T10:00:00+01:00"),
            datetime(2026, 12, 22, 9, 0),
        )
        self.assertEqual(
            moment._edi_convert("2026-12-22T10:00:00Z"), datetime(2026, 12, 22, 10, 0)
        )
        brussels = line(cron, "ir.cron", "nextcall", timezone="Europe/Brussels")
        self.assertEqual(
            brussels._edi_convert("2026-07-01 10:00:00"),
            datetime(2026, 7, 1, 8, 0),
            "summer time",
        )
        compact = line(
            cron, "ir.cron", "nextcall", transform="date", date_format="%Y%m%d%H%M%S"
        )
        self.assertEqual(
            compact._edi_convert("20261222100000"), datetime(2026, 12, 22, 10, 0)
        )

        number = line(cron, "ir.cron", "priority")
        self.assertEqual(number._edi_convert("7"), 7)
        self.assertEqual(number._edi_convert(7.0), 7)
        with self.assertRaisesRegex(UserError, "whole number"):
            number._edi_convert("7.5")

    def _key(self):
        self.integration_in.field_ids.filtered(
            lambda line: line.field_name == "ref"
        ).use_as_key = True

    def test_match_by_key(self):
        """A record not linked yet is matched by the key fields: linked and updated, not created again."""
        self._key()
        bob = self.env["res.partner"].create({"name": "Bob (old)", "ref": "B-2"})
        sync = self._receive(
            {"id": 2, "name": "Bob", "code": "b-2"},
            {"id": 3, "name": "Carol", "code": "c-3"},
            {"id": 4, "name": "Dan"},
        )
        self.assertEqual(sync.state, "done")
        self.assertEqual(self._partner("2"), bob, "matched by its ref and linked")
        self.assertEqual(bob.name, "Bob")
        self.assertEqual(self._partner("3").ref, "C-3", "no match: created")
        self.assertTrue(self._partner("4"), "no key value: created")

        # linked even when nothing changes
        dora = self.env["res.partner"].create({"name": "Dora", "ref": "D-5"})
        self._receive({"id": 5, "name": "Dora", "code": "d-5"})
        self.assertEqual(self._partner("5"), dora)

    def test_match_errors(self):
        self._key()
        self.env["res.partner"].create([
            {"name": "Twin", "ref": "T-1"},
            {"name": "Twin", "ref": "T-1"},
        ])
        self._receive({"id": 1, "name": "Eve", "code": "e-1"})
        eve = self._partner("1")
        frank = self.env["res.partner"].create({"name": "Frank", "ref": "F-1"})
        sync = self._receive(
            {"id": 2, "name": "Twin", "code": "t-1"},
            {"id": 3, "name": "Eve", "code": "e-1"},
            {"id": 4, "name": "Frank", "code": "f-1"},
            {"id": 5, "name": "Frank too", "code": "f-1"},
        )
        self.assertEqual(sync.state, "partial")
        self.assertEqual(self._partner("4"), frank)
        self.assertEqual(
            self._partner("1"), eve, "the link of another remote record is not moved"
        )
        failed = self.syncs(self.integration_in, state="error")
        self.assertEqual(list(failed.content), ["2", "3", "5"])
        logs = "\n".join(filter(None, (sync | failed).log_ids.mapped("details")))
        self.assertIn("Several records of Contact match ref = 'T-1'", logs)
        self.assertIn("already linked to another remote record", logs)

    def _value_map(self, field_name, mapping, missing="reject"):
        line = self.integration_in.field_ids.filtered(
            lambda line: line.field_name == field_name
        )
        line.write({
            "transform": "value_map",
            "value_missing": missing,
            "value_ids": [
                (0, 0, {"remote_value": remote, "odoo_value": odoo})
                for remote, odoo in mapping
            ],
        })
        return line

    def test_value_map(self):
        self._value_map("type", [("P", "invoice"), ("D", "delivery"), ("X", "")])
        line = self._value_map("employee", [("Y", "true"), ("N", "false")])
        sync = self._receive(
            {"id": 1, "name": "Alice", "kind": "P", "staff": "Y"},
            {"id": 2, "name": "Bob", "kind": "X", "staff": "N"},
            {"id": 3, "name": "Carol", "kind": "p"},
            {"id": 4, "name": "Dan", "staff": "maybe"},
        )
        self.assertRecordValues(
            self._partner("1"), [{"type": "invoice", "employee": True}]
        )
        self.assertEqual(
            self._partner("2").type, "contact", "mapped to no value: the default value"
        )
        self.assertEqual(sync.state, "partial")
        failed = self.syncs(self.integration_in, state="error")
        self.assertEqual(
            list(failed.content), ["3", "4"], "not in the map (case counts): rejected"
        )
        self.assertIn(
            "'maybe' (at staff) is not in the value map",
            "\n".join(filter(None, (sync | failed).log_ids.mapped("details"))),
        )

        line.value_missing = "empty"
        self._receive({"id": 4, "name": "Dan", "staff": "maybe"})
        self.assertFalse(self._partner("4").employee)

        line.value_missing = "create"
        self._receive(
            {"id": 5, "name": "Eve", "staff": "unsure"},
            {"id": 6, "name": "Frank", "staff": "unsure"},
        )
        self.assertTrue(self._partner("5") and self._partner("6"))
        added = line.value_ids.filtered(lambda value: value.remote_value == "unsure")
        self.assertEqual(len(added), 1, "added once, to fill in")
        self.assertFalse(added.odoo_value)

        action = line.action_open_value_map()
        self.assertEqual(
            (action["res_model"], action["res_id"], action["target"]),
            (line._name, line.id, "new"),
        )
