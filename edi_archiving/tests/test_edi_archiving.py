# Part of Odoo. See LICENSE file for full copyright and licensing details.
import io
import json
import zipfile
from datetime import timedelta

from freezegun import freeze_time

from odoo import fields
from odoo.tests import tagged

from odoo.addons.edi_base.tests.common import EdiIntegrationCommon


@tagged("post_install", "-at_install")
class TestEdiArchiving(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.folder = cls.env["documents.document"].create({"type": "folder", "name": "EDI Archives"})

    def _old_synchronization(self):
        sync = self.env["edi.synchronization"].create(
            {
                "integration_id": self.integration_in.id,
                "step": "process",
                "mode": "two_steps",
                "content": {"1": {"operation": "write", "values": {"id": 1, "name": "Alice"}}},
            }
        )
        sync.write({"state": "done", "end_date": fields.Datetime.now()})
        sync._log("info", "applied")
        self.env["ir.attachment"].create(
            {"name": "customers.json", "raw": b'{"data": []}', "res_model": "edi.synchronization", "res_id": sync.id}
        )
        return sync

    def test_archive(self):
        self.integration_in.write({"archive_synchronizations": True, "archive_folder_id": self.folder.id})
        sync = self._old_synchronization()
        with freeze_time(fields.Datetime.now() + timedelta(days=8)):
            self.env["edi.synchronization"]._gc_synchronizations()
        self.assertFalse(sync.exists())
        document = self.env["documents.document"].search([("folder_id", "=", self.folder.id)])
        self.assertEqual(len(document), 1)
        self.assertTrue(document.name.startswith("EDI Import Customers "))
        with zipfile.ZipFile(io.BytesIO(document.raw)) as archive:
            names = archive.namelist()
            data = json.loads(archive.read(f"{sync.id}/synchronization.json"))
        self.assertIn(f"{sync.id}/synchronization.json", names)
        self.assertTrue(any(name.endswith("-customers.json") for name in names), "the exchanged data")
        self.assertEqual(data["content"]["1"]["values"]["name"], "Alice")
        self.assertEqual(data["logs"][0]["message"], "applied")

    def test_no_archive(self):
        sync = self._old_synchronization()
        with freeze_time(fields.Datetime.now() + timedelta(days=8)):
            self.env["edi.synchronization"]._gc_synchronizations()
        self.assertFalse(sync.exists())
        self.assertFalse(self.env["documents.document"].search([("folder_id", "=", self.folder.id)]))

    def test_no_folder(self):
        """Archiving without a folder (set by code, the form requires one): nothing is removed."""
        self.integration_in.archive_synchronizations = True
        sync = self._old_synchronization()
        with (
            freeze_time(fields.Datetime.now() + timedelta(days=8)),
            self.assertLogs("odoo.addons.edi_base.models.edi_synchronization", "ERROR"),
        ):
            self.env["edi.synchronization"]._gc_synchronizations()
        self.assertTrue(sync.exists())
