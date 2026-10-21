# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo.tests import tagged

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon
from odoo.addons.edi_base.tools import EdiFormatError


def _values(content):
    return [entry["values"] for entry in content.values()]


@tagged("post_install", "-at_install")
class TestEdiFormatXml(EdiIntegrationCommon):
    def test_xml(self):
        self.integration_in.write({
            "format": "xml",
            "items_path": "Orders.Order",
            "external_id_path": "@id",
        })
        raw = b"""<?xml version="1.0"?>
            <Orders xmlns="urn:acme">
                <!-- comment -->
                <Order id="7"><Ref>SO7</Ref><Line>a</Line><Line>b</Line><Note/></Order>
                <Order id="8"><Ref>SO8</Ref><Amount currency="EUR">12.5</Amount></Order>
            </Orders>"""
        self.assertEqual(
            _values(self.integration_in._edi_parse(raw)),
            [
                {"@id": "7", "Ref": "SO7", "Line": ["a", "b"], "Note": None},
                {
                    "@id": "8",
                    "Ref": "SO8",
                    "Amount": {"@currency": "EUR", "#text": "12.5"},
                },
            ],
        )
        self.assertEqual(
            _values(
                self.integration_in._edi_parse(
                    b'<o:Orders xmlns:o="urn:acme"><o:Order id="9" o:kind="x"/></o:Orders>'
                )
            ),
            [{"@id": "9", "@kind": "x"}],
            "the namespaces are dropped from the names",
        )
        with self.assertRaises(EdiFormatError):
            self.integration_in._edi_parse(b"<Orders><Order></Orders>")
        self.integration_in.write({"items_path": False, "external_id_path": "Orders"})
        with self.assertRaisesRegex(EdiFormatError, "no external ID"):
            # the entity is not expanded: no external ID, rather than the content of the file
            self.integration_in._edi_parse(
                b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><Orders>&e;</Orders>'
            )
        self.integration_in.write({
            "items_path": "Orders.Order",
            "external_id_path": "@id",
        })

        self.integration_out.write({"format": "xml", "items_path": "Orders.Order"})
        raw = self.integration_out._edi_serialize([
            {"@id": 7, "Ref": "SO7", "Line": ["a", "b"], "Empty": False, "Done": True},
            {"@id": 8, "Ref": "SO8"},
        ])
        self.assertEqual(
            raw,
            b'<?xml version="1.0" encoding="utf-8"?>\n<Orders><Order id="7"><Ref>SO7</Ref><Line>a</Line>'
            b'<Line>b</Line><Empty></Empty><Done>true</Done></Order><Order id="8"><Ref>SO8</Ref></Order></Orders>',
        )
        self.assertEqual(
            self.integration_in._edi_parse(raw)["8"]["values"],
            {"@id": "8", "Ref": "SO8"},
            "round trip",
        )

    def test_xml_items_path_required(self):
        with self.assertRaisesRegex(Exception, "root element and the record element"):
            self.integration_out.write({"format": "xml", "items_path": "Orders"})
