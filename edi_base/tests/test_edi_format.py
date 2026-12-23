# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json

from odoo.tests import tagged

from odoo.addons.edi_base.tools import EdiFormatError, get_path, set_path

from .common import EdiIntegrationCommon


def _values(content):
    return [entry["values"] for entry in content.values()]


@tagged("post_install", "-at_install")
class TestEdiFormat(EdiIntegrationCommon):
    def test_paths(self):
        data = {"customer": {"vat": "BE1"}, "lines": [{"qty": 2}, {"qty": 3}]}
        self.assertEqual(get_path(data, "customer.vat"), "BE1")
        self.assertEqual(get_path(data, "lines.1.qty"), 3)
        self.assertIsNone(get_path(data, "lines.2.qty"))
        self.assertIsNone(get_path(data, "customer.vat.x"))
        self.assertEqual(get_path(data, "missing", "-"), "-")
        self.assertIs(get_path(data, ""), data)
        self.assertEqual(set_path({}, "a.b.c", 1), {"a": {"b": {"c": 1}}})

    def test_json(self):
        integration = self.integration_in
        raw = json.dumps({"data": [{"id": 1, "name": "Ä"}, {"id": 2}]}).encode()
        self.assertEqual(
            integration._edi_parse(raw),
            {
                "1": {"operation": "write", "values": {"id": 1, "name": "Ä"}},
                "2": {"operation": "write", "values": {"id": 2}},
            },
            "the content: the records by external ID",
        )
        self.assertEqual(_values(integration._edi_parse(b'{"data": {"id": 1}}')), [{"id": 1}], "a single record")
        self.assertEqual(integration._edi_parse(b'\xef\xbb\xbf{"data": []}'), {}, "the BOM is ignored")
        self.assertEqual(integration._edi_parse(b"  "), {}, "no data, no record")
        self.assertEqual(integration._edi_parse(b'{"other": 1}'), {}, "nothing at the items path")
        with self.assertRaises(EdiFormatError):
            integration._edi_parse(b"{not json")
        with self.assertRaisesRegex(EdiFormatError, "Expected records at data"):
            integration._edi_parse(b'{"data": [1, 2]}')

        self.assertEqual(json.loads(integration._edi_serialize([{"id": 1}])), {"data": [{"id": 1}]})
        self.assertEqual(json.loads(integration._edi_serialize([{"id": 1}], single=True)), {"data": {"id": 1}})
        integration.items_path = False
        self.assertEqual(json.loads(integration._edi_serialize([{"id": 1}, {"id": 2}])), [{"id": 1}, {"id": 2}])
