# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo.tests import tagged

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon
from odoo.addons.edi_base.tools import EdiFormatError


def _values(content):
    return [entry["values"] for entry in content.values()]


@tagged("post_install", "-at_install")
class TestEdiFormatCsv(EdiIntegrationCommon):
    def test_csv(self):
        self.integration_in.write({"format": "csv", "csv_delimiter": ";"})
        raw = 'id;name\r\n1;"Doe; John"\r\n\r\n2;Ä\r\n'.encode()
        self.assertEqual(
            _values(self.integration_in._edi_parse(raw)),
            [{"id": "1", "name": "Doe; John"}, {"id": "2", "name": "Ä"}],
        )
        with self.assertRaisesRegex(
            EdiFormatError, "Line 3 has 3 columns instead of 2"
        ):
            self.integration_in._edi_parse(b"id;name\n1;a\n2;b;c\n")
        self.integration_in.write({"csv_header": False, "external_id_path": "1"})
        self.assertEqual(
            self.integration_in._edi_parse(b"1;a\n"),
            {"1": {"operation": "write", "values": {"1": "1", "2": "a"}}},
        )
        self.integration_in.write({
            "encoding": "latin-1",
            "csv_header": True,
            "external_id_path": "id",
        })
        self.assertEqual(
            _values(self.integration_in._edi_parse("id;name\n1;é\n".encode("latin-1"))),
            [{"id": "1", "name": "é"}],
        )

        self.integration_out.write({"format": "csv", "items_path": False})
        self.assertEqual(
            self.integration_out._edi_serialize([
                {"id": 1, "name": "a,b", "vat": False},
                {"id": 2, "name": "c", "active": True},
            ]),
            b'id,name,vat,active\r\n1,"a,b",,\r\n2,c,,true\r\n',
        )
        with self.assertRaisesRegex(EdiFormatError, "nested"):
            self.integration_out._edi_serialize([{"id": 1, "lines": [1]}])
