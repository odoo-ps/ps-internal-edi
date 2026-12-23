=================
EDI Field Mapping
=================

Write the received records in Odoo without code: each mapping line reads a value of the received record
and writes it in a field of the model of the integration.

On an incoming integration, choose the mapper **Field Mapping** (tab *Mapping*): one line per Odoo field
of a simple type (text, number, boolean, date, selection, ...), read at a dotted path of the received record (``name``, ``address.zip``), with:

-   *Use as Key*: a received record not linked yet is first searched by these values, e.g. the email or
    the reference: the record found is linked and updated instead of a duplicate being created;
-   *Required*: a record without this value fails;
-   *Default Value*: used when the value is missing or empty;
-   *Transform*: strip spaces, upper or lower case, read a date with a format (``%d/%m/%Y``), round a
    number, HTML to text; datetimes without timezone are read in the *Timezone* of the line;
-   *Value Map*: a transform that translates the received values (``OPEN`` becomes ``draft``): the button
    *Value Map* of the line opens the table, and says what to do with a value not in it (reject the
    record, leave it empty, or add it to the table to fill in later).

A record not linked yet is created, a linked one is updated with only the fields that change. A record
whose values cannot be read fails alone, with the field and the path in its error.

Each line maps a field of a simple type; relational fields come later. The mapper is described in the
`developer guide <../doc/developer_guide.rst>`_ (Mappers, ``field_mapping``).

To write several models from one received record (e.g. the customer and the order), install
``edi_mapper_field_multi_model``.
