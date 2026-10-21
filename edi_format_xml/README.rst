==============
edi_format_xml
==============

The XML format of the EDI integrations, read and written with
`xmltodict <https://pypi.org/project/xmltodict/>`_ (``pip install xmltodict``).

Choose *XML* in the field *Format* of an integration; tab *Format*:

-   **Items Path**: the elements of the records, from the root element, e.g. ``Orders.Order``;
    required to send (the root element and the record element);
-   **External ID Path**: where the external ID is in a record, e.g. ``@id`` (an attribute) or
    ``Header.OrderNo``.

Elements and attributes are read as keys: ``<Order id="7"><Line>a</Line><Line>b</Line><Note/></Order>``
is ``{"@id": "7", "Line": ["a", "b"], "Note": None}`` (attributes prefixed with ``@``, the text of an
element with attributes in ``#text``, repeated elements as a list). The namespaces are dropped from the
names, and the entities are not expanded. Sent, the same structure is written; ``False`` is an empty
element and ``True`` is ``true``.
