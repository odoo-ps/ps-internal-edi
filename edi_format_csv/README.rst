==============
edi_format_csv
==============

The CSV format of the EDI integrations: its parser reads the rows received as records, its serializer
writes the records to send as rows.

Choose *CSV* in the field *Format* of an integration; tab *Format*:

-   **CSV Delimiter** (comma, semicolon, tab, pipe) and **CSV Quote Character**;
-   **CSV Header**: the first line holds the column names, used as keys of the records; without header,
    the keys are the column numbers (``1``, ``2``, ...);
-   **External ID Path**: the column of the external ID (``id``, or ``1`` without header).

The items path does not apply: the rows are the records. Empty lines are ignored; a line with another
number of columns than the header is refused. Sent, ``False`` is an empty cell and ``True`` is
``true``; nested data (lists, dicts) cannot be sent.
