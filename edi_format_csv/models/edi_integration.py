# Part of Odoo. See LICENSE file for full copyright and licensing details.
import csv
import io
from datetime import date, datetime

from odoo import api, fields, models

from odoo.addons.edi_base.tools import EdiFormatError


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    format = fields.Selection(
        selection_add=[("csv", "CSV")], ondelete={"csv": "set default"}
    )
    csv_delimiter = fields.Selection(
        [(",", "Comma"), (";", "Semicolon"), ("\t", "Tab"), ("|", "Pipe")],
        string="CSV Delimiter",
        default=",",
        required=True,
    )
    csv_quotechar = fields.Char(
        string="CSV Quote Character", default='"', size=1, required=True
    )
    csv_header = fields.Boolean(
        string="CSV Header",
        default=True,
        help="The first line holds the column names, used as keys of the records. Without header, the keys are"
        " the column numbers: 1, 2, ...",
    )

    def _get_formats(self):
        # rows as records: no items path
        return super()._get_formats() | {
            "csv": {
                "extension": "csv",
                "content_type": "text/csv",
                "records": True,
                "items_path": False,
            },
        }

    @api.model
    def _parse_csv(self, raw):
        """Rows as records, ``items_path`` does not apply.

        :edi-hook: framework
        """
        reader = csv.reader(
            io.StringIO(self._decode(raw), newline=""),
            delimiter=self.csv_delimiter,
            quotechar=self.csv_quotechar,
        )
        rows = []
        header = None
        try:
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                if self.csv_header and header is None:
                    header = [cell.strip() for cell in row]
                    continue
                if header is not None and len(row) != len(header):
                    raise EdiFormatError(
                        self.env._(
                            "Line %(line)s has %(count)s columns instead of %(expected)s.",
                            line=reader.line_num,
                            count=len(row),
                            expected=len(header),
                        ),
                        raw,
                    )
                rows.append(
                    dict(
                        zip(
                            header or [str(index) for index in range(1, len(row) + 1)],
                            row,
                            strict=True,
                        )
                    )
                )
        except csv.Error as e:
            raise EdiFormatError(str(e), raw) from e
        return self._edi_records_content(rows, raw)

    def _serialize_csv(self, data):
        """:edi-hook: framework"""
        rows = [data] if isinstance(data, dict) else data
        columns = list(dict.fromkeys(key for row in rows for key in row))
        output = io.StringIO(newline="")
        writer = csv.writer(
            output,
            delimiter=self.csv_delimiter,
            quotechar=self.csv_quotechar,
            lineterminator="\r\n",
        )
        if self.csv_header:
            writer.writerow(columns)
        for row in rows:
            try:
                writer.writerow([_csv_value(row.get(column)) for column in columns])
            except csv.Error as e:
                raise EdiFormatError(str(e)) from e
        return output.getvalue().encode(self.encoding)


def _csv_value(value):
    if value is None or value is False:
        return ""
    if value is True:
        return "true"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        raise ValueError(f"CSV cannot hold nested data: {value!r}")
    return str(value)
