# Part of Odoo. See LICENSE file for full copyright and licensing details.
import io
import json
import zipfile

from odoo import fields, models
from odoo.exceptions import UserError


# fields of a synchronization written in its archive
ARCHIVED_FIELDS = [
    "id",
    "step",
    "mode",
    "state",
    "trigger",
    "trigger_options",
    "priority",
    "parent_id",
    "original_sync_id",
    "message_name",
    "attempts",
    "create_date",
    "start_date",
    "end_date",
    "item_count",
    "done_count",
    "failed_count",
    "error",
    "content",
    "res_ids",
    "todo",
]


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    archive_synchronizations = fields.Boolean(
        help="Before they are removed, the synchronizations are zipped and stored in the Documents app, in the"
        " archive folder: one zip each time the old synchronizations are removed.",
    )
    archive_folder_id = fields.Many2one(
        "documents.document",
        string="Archive Folder",
        domain=[("type", "=", "folder"), ("shortcut_document_id", "=", False)],
        ondelete="restrict",
    )

    def _edi_archive(self, synchronizations):
        """Zip the synchronizations (a JSON per synchronization, with its logs, and its exchanged data) and store
        the zip in the archive folder."""
        super()._edi_archive(synchronizations)
        if not self.archive_synchronizations:
            return
        if not self.archive_folder_id:
            # the form requires a folder; set without one by code: kept until a folder is chosen
            raise UserError(self.env._("Integration %s archives its synchronizations: choose a folder.", self.name))
        dates = synchronizations.mapped("create_date")
        name = self.env._(
            "EDI %(integration)s %(start)s - %(end)s.zip",
            integration=self.name,
            start=min(dates).strftime("%Y-%m-%d"),
            end=max(dates).strftime("%Y-%m-%d"),
        )
        # a system job (the vacuum), in the folder chosen by an administrator: not subject to the Documents rights
        self.env["documents.document"].sudo().create(
            {"name": name, "folder_id": self.archive_folder_id.id, "raw": self._edi_archive_zip(synchronizations)}
        )

    def _edi_archive_zip(self, synchronizations):
        """:return: the zip of ``synchronizations``, as bytes"""
        attachments = self.env["ir.attachment"].search(
            [("res_model", "=", "edi.synchronization"), ("res_id", "in", synchronizations.ids)]
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for sync in synchronizations:
                data = {name: sync[name] for name in ARCHIVED_FIELDS}
                data["parent_id"] = sync.parent_id.id
                data["original_sync_id"] = sync.original_sync_id.id
                data["integration"] = self.name
                data["logs"] = [
                    {"date": log.create_date, "level": log.level, "message": log.message, "details": log.details}
                    for log in sync.log_ids
                ]
                archive.writestr(f"{sync.id}/synchronization.json", json.dumps(data, indent=2, default=str))
                for attachment in attachments.filtered(lambda attachment, sync=sync: attachment.res_id == sync.id):
                    archive.writestr(f"{sync.id}/{attachment.id}-{attachment.name}", attachment.raw.content)
        return buffer.getvalue()
