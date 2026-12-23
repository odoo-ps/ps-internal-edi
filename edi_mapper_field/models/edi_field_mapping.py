# Part of Odoo. See LICENSE file for full copyright and licensing details.
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from odoo.addons.base.models.res_partner import _tz_get
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_round, html2plaintext

from odoo import api, fields, models

from odoo.addons.edi_base.tools import get_path, is_empty

# the field types a mapping line can write (the relational ones come later)
FIELD_TYPES = (
    "char",
    "text",
    "html",
    "integer",
    "float",
    "monetary",
    "boolean",
    "date",
    "datetime",
    "selection",
)
TRUE_VALUES = ("1", "true", "yes", "y", "on")
FALSE_VALUES = ("0", "false", "no", "n", "off", "")
_MISSING = object()


class EdiFieldMapping(models.Model):
    _name = "edi.field.mapping"
    _description = "EDI Field Mapping"
    _order = "sequence, id"

    integration_id = fields.Many2one(
        "edi.integration", required=True, index=True, ondelete="cascade"
    )
    # the model written by the line: the one of the integration (edi_multi_model gives each line its own)
    model = fields.Char(related="integration_id.model", string="Mapped Model")
    sequence = fields.Integer(default=10)
    field_id = fields.Many2one(
        "ir.model.fields",
        string="Odoo Field",
        required=True,
        ondelete="cascade",
        domain=f"[('model', '=', model), ('ttype', 'in', {list(FIELD_TYPES)}), ('store', '=', True)]",
    )
    field_name = fields.Char(related="field_id.name")
    field_type = fields.Selection(related="field_id.ttype")
    remote_path = fields.Char(
        required=True,
        help="Dotted path of the value in a received record, e.g. name or address.zip.",
    )
    required = fields.Boolean(
        help="A record without this value fails (unless a default value is set)."
    )
    use_as_key = fields.Boolean(
        help="A received record not linked yet is first searched by the values of the key fields: an existing"
        " record found this way is linked and updated instead of a new one being created.",
    )
    default_value = fields.Char(
        help="Used when the value is missing or empty, written as received (e.g. 1, true, 2026-12-31).",
    )
    transform = fields.Selection(
        [
            ("strip", "Strip Spaces"),
            ("upper", "Upper Case"),
            ("lower", "Lower Case"),
            ("date", "Date Format"),
            ("round", "Round"),
            ("html_to_text", "HTML to Text"),
            ("value_map", "Value Map"),
        ],
        help="Applied to the received value before it is converted to the type of the field.\n"
        "Date Format: read the value with the date format (date and datetime fields).\n"
        "Round: round the number to the digits.\n"
        "Value Map: replace the received value by the Odoo value of the value map.",
    )
    date_format = fields.Char(
        help="strptime format of the received value, e.g. %d/%m/%Y or %Y%m%d%H%M%S."
    )
    timezone = fields.Selection(
        _tz_get,
        help="Datetime fields: the timezone of the received values that have none (UTC by default).",
    )
    digits = fields.Integer(help="Round: number of decimals kept.")
    value_ids = fields.One2many(
        "edi.value.mapping", "line_id", string="Value Map", copy=True
    )
    value_missing = fields.Selection(
        [
            ("reject", "Reject the Record"),
            ("empty", "Leave Empty"),
            ("create", "Add to the Value Map"),
        ],
        string="If Not Mapped",
        default="reject",
        required=True,
        help="What to do with a received value that is not in the value map.\n"
        "Reject the Record: the record fails, until the value is added to the map.\n"
        "Leave Empty: as an empty value (the default value if set, else the field is cleared).\n"
        "Add to the Value Map: the value is added to the map, with no Odoo value (to fill in later), and is"
        " handled as an empty value.",
    )

    @api.constrains("field_id", "integration_id")
    def _check_field(self):
        for line in self:
            if (
                line.field_id.model != line.model
                or line.field_id.ttype not in FIELD_TYPES
            ):
                raise ValidationError(
                    self.env._(
                        "Field %(field)s cannot be mapped by integration %(integration)s: it must be a field of"
                        " %(model)s of a simple type (not a relation).",
                        field=line.field_id.display_name,
                        integration=line.integration_id.display_name,
                        model=line.model,
                    )
                )

    @api.constrains("transform", "date_format", "field_id")
    def _check_transform(self):
        for line in self:
            if line.transform == "date" and (
                not line.date_format or line.field_type not in ("date", "datetime")
            ):
                raise ValidationError(
                    self.env._(
                        "The date format of field %s needs a format, on a date or datetime field.",
                        line.field_id.display_name,
                    )
                )

    def action_open_value_map(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Value Map of %s", self.field_id.field_description),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "views": [
                (
                    self.env.ref("edi_mapper_field.edi_field_mapping_value_map_form").id,
                    "form",
                )
            ],
            "target": "new",
        }

    # ------------------------------------------------------------
    # Conversion
    # ------------------------------------------------------------

    def _edi_values(self, values, create):
        """The values of the mapped fields, read from a received record.

        A path missing from the record: the default value, or a failure if the field is required (on creation
        only: an update leaves the field as is). An empty value (``null``, ``""``, or a value mapped to no
        value by the value map): the default value, or a failure if the field is required, otherwise the field is
        cleared.

        :param dict values: the received record (``EdiContent`` values)
        :param bool create: whether the record is created
        :return: ``{field name: value}``
        :raise UserError: when a value cannot be converted, or a required one is missing
        """
        vals = {}
        for line in self:
            value = get_path(values, line.remote_path, _MISSING)
            if value is _MISSING and not create and not line.default_value:
                continue
            if (
                not (value is _MISSING or is_empty(value))
                and line.transform == "value_map"
            ):
                # mapped to no value: as an empty value
                value = line._edi_map_value(value)
            if value is _MISSING or is_empty(value):
                if line.default_value:
                    value = line.default_value
                elif line.required:
                    raise UserError(
                        self.env._(
                            "%(field)s is required, no value at %(path)s.",
                            **line._edi_names(),
                        )
                    )
                elif value is _MISSING:
                    continue
                else:
                    vals[line.field_name] = False
                    continue
            vals[line.field_name] = line._edi_convert(value)
        return vals

    def _edi_map_value(self, value):
        """The Odoo value of a received value in the value map of the line (``""``: no value).

        :raise UserError: when the value is not in the map, and the line rejects the record then
        """
        self.ensure_one()
        text = str(value)
        mapping = self.value_ids.filtered(lambda mapping: mapping.remote_value == text)[
            :1
        ]
        if mapping:
            return mapping.odoo_value or ""
        if self.value_missing == "reject":
            raise UserError(
                self.env._(
                    "%(field)s: %(value)s (at %(path)s) is not in the value map.",
                    value=repr(text),
                    **self._edi_names(),
                )
            )
        if self.value_missing == "create":
            self.env["edi.value.mapping"].create({
                "line_id": self.id,
                "remote_value": text,
            })
        return ""

    def _edi_match(self, values, linked_ids):
        """The record of the model whose key fields (``use_as_key`` lines) have the received values.

        :param dict values: the received record (``EdiContent`` values)
        :param set linked_ids: the IDs of the records already linked to an external ID of the remote object, or
            matched by another record of the batch: they cannot be matched
        :return: the record found, or an empty recordset (no key line, a key value missing or empty, no record)
        :raise UserError: when several records match, or the record found is linked to another external ID
        """
        keys = self.filtered("use_as_key")
        Model = self.env[self[:1].model or self.integration_id[:1].model]
        if not keys:
            return Model
        key_vals = keys._edi_values(values, create=False)
        if len(key_vals) < len(keys) or any(
            value is False for value in key_vals.values()
        ):
            return Model
        records = Model.search(
            [(name, "=", value) for name, value in key_vals.items()], limit=2
        )
        description = ", ".join(
            f"{name} = {value!r}" for name, value in key_vals.items()
        )
        if len(records) > 1:
            raise UserError(
                self.env._(
                    "Several records of %(model)s match %(keys)s.",
                    model=Model._description,
                    keys=description,
                )
            )
        if records.id in linked_ids:
            raise UserError(
                self.env._(
                    "%(record)s matches %(keys)s, but it is already linked to another remote record.",
                    record=records.display_name,
                    keys=description,
                )
            )
        return records

    @api.model
    def _edi_changed(self, record, vals):
        """The values of ``vals`` that differ from the ones of ``record``: an update writes only them."""
        return {
            name: value
            for name, value in vals.items()
            if record._fields[name].convert_to_cache(value, record)
            != record._fields[name].convert_to_cache(record[name], record)
        }

    def _edi_names(self):
        return {"field": self.field_id.field_description, "path": self.remote_path}

    def _edi_convert(self, value):
        """A received value, transformed, then converted to the type of the field."""
        self.ensure_one()
        try:
            return self._edi_convert_type(self._edi_transform(value))
        except (TypeError, ValueError, OverflowError) as e:
            raise UserError(
                self.env._(
                    "%(field)s: %(value)s (at %(path)s) cannot be read: %(error)s",
                    value=repr(value),
                    error=e,
                    **self._edi_names(),
                )
            ) from e

    def _edi_transform(self, value):
        if self.transform in (
            False,
            "date",
            "value_map",
        ):  # the value map is applied by _edi_values
            return value
        if self.transform == "round":
            return float_round(float(value), precision_digits=self.digits)
        if not isinstance(value, str):
            value = str(value)
        if self.transform == "strip":
            return value.strip()
        if self.transform == "upper":
            return value.upper()
        if self.transform == "lower":
            return value.lower()
        return html2plaintext(value)  # html_to_text

    def _edi_convert_type(self, value):
        field_type = self.field_type
        if field_type in ("char", "text", "html"):
            return value if isinstance(value, str) else str(value)
        if field_type == "integer":
            number = (
                float(value)
                if isinstance(value, str) and not value.strip().lstrip("-").isdigit()
                else value
            )
            if isinstance(number, float) and not number.is_integer():
                raise ValueError(self.env._("not a whole number"))
            return int(number)
        if field_type in ("float", "monetary"):
            if isinstance(value, bool):
                raise ValueError(self.env._("not a number"))
            return float(value)
        if field_type == "boolean":
            return self._edi_boolean(value)
        if field_type == "date":
            return self._edi_date(value)
        if field_type == "datetime":
            return self._edi_datetime(value)
        return self._edi_selection(value)

    def _edi_boolean(self, value):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in TRUE_VALUES:
            return True
        if text in FALSE_VALUES:
            return False
        raise ValueError(self.env._("not a boolean (true/false, yes/no, 1/0)"))

    def _edi_date(self, value):
        if self.transform == "date":
            return datetime.strptime(str(value).strip(), self.date_format).date()
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return datetime.fromisoformat(str(value).strip()).date()

    def _edi_datetime(self, value):
        """A naive UTC datetime: a value without timezone is in the timezone of the line (UTC by default)."""
        if self.transform == "date":
            value = datetime.strptime(str(value).strip(), self.date_format)
        elif not isinstance(value, datetime):
            value = datetime.fromisoformat(str(value).strip())
        if value.tzinfo is None:
            try:
                value = value.replace(tzinfo=ZoneInfo(self.timezone or "UTC"))
            except ZoneInfoNotFoundError as e:
                raise ValueError(
                    self.env._("unknown timezone %s", self.timezone)
                ) from e
        return value.astimezone(UTC).replace(tzinfo=None)

    def _edi_selection(self, value):
        field = self.env[self.model]._fields[self.field_name]
        keys = [key for key, _label in field._description_selection(self.env)]
        if value in keys:
            return value
        if str(value) in keys:
            return str(value)
        raise ValueError(self.env._("not one of %s", ", ".join(map(str, keys))))


class EdiValueMapping(models.Model):
    _name = "edi.value.mapping"
    _description = "EDI Value Mapping"
    _order = "remote_value, id"

    line_id = fields.Many2one(
        "edi.field.mapping", required=True, index=True, ondelete="cascade"
    )
    remote_value = fields.Char(
        required=True, help="The value as received, e.g. OPEN or BEL."
    )
    odoo_value = fields.Char(
        help="The value written instead, read as a received value (e.g. a selection key, 1, true, 2026-12-31). Empty:"
        " handled as an empty value.",
    )

    _remote_value_unique = models.Constraint(
        "UNIQUE (line_id, remote_value)",
        "A received value can be mapped only once per field.",
    )
