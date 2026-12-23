# Part of Odoo. See LICENSE file for full copyright and licensing details.
from psycopg2 import IntegrityError

from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import EdiIntegrationCommon


@tagged("post_install", "-at_install")
class TestEdiLink(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.alice, cls.bob = cls.env["res.partner"].create([{"name": "Alice"}, {"name": "Bob"}])

    def test_link(self):
        links = self.customer._link([(self.alice, "A1"), (self.bob, 2)])
        self.assertEqual(len(links), 2)
        self.assertEqual(self.customer._get_records(["A1", "2", "3", None]), {"A1": self.alice, "2": self.bob})
        self.assertEqual(
            self.customer._get_external_ids(self.alice | self.bob), {self.alice.id: "A1", self.bob.id: "2"}
        )
        self.assertEqual(self.customer.link_count, 2)

        # the remote system changed the identifier of Alice
        self.assertEqual(self.customer._link([(self.alice, "A2")]), links[0])
        self.assertEqual(self.customer._get_external_ids(self.alice), {self.alice.id: "A2"})
        with self.assertRaisesRegex(ValidationError, "2 is already linked to Bob"):
            self.customer._link([(self.alice, "2")])

        # archived records are matched too
        self.bob.action_archive()
        self.assertEqual(self.customer._get_records(["2"]), {"2": self.bob})

    def test_link_duplicates(self):
        self.customer._link([(self.alice, "A1"), (self.alice, "A1"), (self.bob, "B1"), (self.bob, "B2")])
        self.assertEqual(
            self.customer._get_external_ids(self.alice | self.bob), {self.alice.id: "A1", self.bob.id: "B2"}
        )

    def test_link_per_object(self):
        """The same identifier in two objects of the same model (companies and persons): two different records."""
        person = self.customer.copy({"name": "Person"})
        self.customer._link([(self.alice, "42")])
        person._link([(self.bob, "42")])
        self.assertEqual(self.customer._get_records(["42"]), {"42": self.alice})
        self.assertEqual(person._get_records(["42"]), {"42": self.bob})

    @mute_logger("odoo.sql_db")
    def test_unique(self):
        self.customer._link([(self.alice, "A1")])
        with self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self.env["edi.link"].create(
                {"object_id": self.customer.id, "model": "res.partner", "res_id": self.bob.id, "external_id": "A1"}
            )
        with self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self.env["edi.link"].create(
                {"object_id": self.customer.id, "model": "res.partner", "res_id": self.alice.id, "external_id": "A2"}
            )

    def test_link_several_models(self):
        """One object, records of several models (e.g. a remote case received as a lead or as a partner); still
        one record per identifier, like ir.model.data."""
        case = self.customer.copy({"name": "Case"})
        belgium = self.env.ref("base.be")
        case._link([(self.alice, "C1"), (belgium, "C2")])
        self.assertEqual(case._get_records(["C1", "C2"]), {"C1": self.alice, "C2": belgium})
        self.assertEqual(case._get_records(["C1", "C2"], model="res.partner"), {"C1": self.alice})
        self.assertEqual(case._get_external_ids(belgium), {belgium.id: "C2"})
        self.assertEqual(case._get_external_ids(self.alice), {self.alice.id: "C1"})
        self.assertEqual(sorted(case.link_ids.mapped("model")), ["res.country", "res.partner"])
        with self.assertRaisesRegex(ValidationError, "C1 is already linked to Alice"):
            case._link([(belgium, "C1")])

    def test_gc(self):
        self.customer._link([(self.alice, "A1"), (self.bob, "B1")])
        self.bob.unlink()
        self.env["edi.link"]._gc_links()
        self.assertEqual(self.customer.link_ids.mapped("external_id"), ["A1"])
