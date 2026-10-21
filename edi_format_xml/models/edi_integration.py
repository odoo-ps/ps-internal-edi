# Part of Odoo. See LICENSE file for full copyright and licensing details.
from xml.parsers.expat import ExpatError

import xmltodict

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.edi_base.tools import EdiFormatError, get_path


class EdiIntegration(models.Model):
    _inherit = "edi.integration"

    format = fields.Selection(
        selection_add=[("xml", "XML")], ondelete={"xml": "set default"}
    )

    @api.constrains("format", "direction", "items_path")
    def _check_xml_items_path(self):
        for integration in self:
            if (
                integration.format == "xml"
                and integration.direction == "out"
                and len((integration.items_path or "").split(".")) < 2
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %s sends XML: its items path needs the root element and the record element,"
                        " e.g. Orders.Order.",
                        integration.display_name,
                    )
                )

    def _get_formats(self):
        return super()._get_formats() | {
            "xml": {
                "extension": "xml",
                "content_type": "application/xml",
                "records": True,
                "items_path": True,
            },
        }

    @api.model
    def _parse_xml(self, raw):
        """XML read as dicts by xmltodict: ``<Order id="7"><Line>a</Line><Line>b</Line><Note/></Order>`` is
        ``{"Order": {"@id": "7", "Line": ["a", "b"], "Note": None}}`` (attributes prefixed with ``@``, the text of
        an element with attributes in ``#text``, repeated elements as a list). The namespaces are dropped from the
        names; the entities are not expanded (the data comes from a remote system).

        :edi-hook: framework
        """
        try:
            data = xmltodict.parse(
                raw, postprocessor=_xml_local_name, disable_entities=True
            )
        except ExpatError as e:
            raise EdiFormatError(str(e), raw) from e
        return self._edi_records_content(
            get_path(data, self.items_path) if self.items_path else data, raw
        )

    def _serialize_xml(self, data):
        """The inverse of ``_parse_xml``; ``False`` (an empty value in Odoo) is an empty element.

        :edi-hook: framework
        """
        return xmltodict.unparse(
            data, encoding=self.encoding, preprocessor=_xml_value
        ).encode(self.encoding)


def _xml_local_name(path, key, value):
    """Received XML: names without their namespace prefix, namespace declarations dropped."""
    if key.startswith("@xmlns"):
        return None
    attribute = "@" if key.startswith("@") else ""
    return attribute + key.removeprefix("@").rsplit(":", 1)[-1], value


def _xml_value(key, value):
    """Sent XML: ``False`` is no value (an empty element, no attribute), ``True`` is ``true``."""

    def convert(item):
        return "true" if item is True else None if item is False else item

    if isinstance(value, list):
        return key, [convert(item) for item in value]
    value = convert(value)
    if value is None and key.startswith("@"):
        return None
    return key, value
