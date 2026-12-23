==========
Components
==========

What each part of the EDI framework is, what it provides to the others, and which module brings it.
The terms are defined in the `nomenclature <nomenclature.rst>`_, the extension points in the
`developer guide <developer_guide.rst>`_.

Overview
========

An integration moves data between Odoo and a remote system. It relies on a connection to talk to the
remote system, on a format to read and write the data, and on a mapper to turn records into Odoo
records (and back). The queue manager runs it, one synchronization at a time.

Incoming::

    remote system
       |  Connection (transport + authenticator)   receive        -> EdiMessage   (raw bytes)
       |  Format: parser                           _edi_parse     -> EdiContent   {external_id: operation, values}
       |  Mapper                                   _edi_mapper    -> EdiTodo      {external_id: Odoo operations}
       v  Queue manager                            _edi_execute   -> Odoo records, linked in the remote object

Outgoing::

    Odoo records
       |  Mapper                                   _edi_map_out   -> data         [{...}, one dict per record]
       |  Format: serializer                       _edi_serialize -> raw bytes
       |  Connection (transport + authenticator)   send           -> EdiMessage   (the answer)
       v  remote system; the external IDs sent are linked to the records

Each step only knows its input and its output: a connection never sees records, a format never sees
Odoo, a mapper never sees bytes. That is why any transport works with any authenticator, any format
and any mapper.

Connection
==========

**What**: the access to one remote system (``edi.connection``): where it is (URL) and how to log in.
It is the interface of the remote system for the rest of the framework: it hides how bytes travel and
how we prove who we are, so an integration reads and writes the same way over HTTP, FTP or SFTP, with
any authentication.

**Provides**: a session, and messages (``EdiMessage``) in and out of it:

-   ``_edi_connect()``: a session (context manager), open while the integration exchanges its data;
-   ``_edi_receive(session, path)``: the messages found at a path (files of a folder, the response of an
    endpoint);
-   ``_edi_send(session, path, raw, name=)``: sends bytes, returns the answer as a message;
-   ``_edi_acknowledge(session, message, success)``: tells the remote system a message is handled
    (moves a file to its done or error folder; nothing over HTTP).

**Uses**:

-   a **transport** (``transport``), *how bytes move*: ``http`` (``edi_base``), ``ftp``
    (``edi_ftp_connection``), ``sftp`` (``edi_sftp_connection``);
-   an **authenticator** (``auth_type``), *how we prove who we are*: ``none``, ``basic``, ``api_key``,
    ``oauth2``, ``ssh_key`` (all in ``edi_base``), any of those the transport accepts.

**Does not know**: what is exchanged (paths, formats, records): that belongs to integrations.

Remote object and links
=======================

**What**: a type of data of the remote system (``edi.object``: customer, order, ...), and the links
(``edi.link``) between its external IDs and Odoo records, the ``ir.model.data`` of the remote system.
Remote IDs are only unique within a type, so the links belong to the object, whatever the Odoo model of
their records.

**Provides**: ``_get_records(external_ids, model=None)``, ``_get_external_ids(records)``,
``_link(pairs)``; and the hook of a custom incoming mapper, ``_edi_mapper(integration, content)``, bound
to the object's name.

Integration
===========

**What**: one flow (``edi.integration``): one direction (incoming or outgoing), one remote object and
Odoo model, through one connection. It is the configuration of the pipeline above, and the part that
runs it.

**Contains**:

-   the **path**, where the data is read or written, relative to the URL of the connection (an endpoint,
    a folder), with placeholders for the records of a call (``customers/{external_id}``);
-   the **format** (parser and serializer, see below), with the paths of the records in the data
    (``items_path``, ``external_id_path``) and the encoding;
-   the **mapper** (see below);
-   the **triggers**: *Run Now*, scheduled actions with their options, code (``_edi_enqueue``);
-   the **queue settings**: batch sizes, priority, one or two steps, attempts, retry delay, *Pause
    After* (circuit breaker), history kept;
-   the **next integration**, to hand its records to (e.g. a list of IDs, then the record of each one).

**Provides**: Odoo records written from the remote system (incoming), data sent for Odoo records
(outgoing), and the synchronizations that tell what happened.

Format: parser and serializer
-----------------------------

**What**: the format of the data exchanged (``format``), one parser and one serializer, in one module,
since both share the options of the format (CSV delimiter, XML root element, ...).

**Provides**:

-   parser, incoming: ``EdiMessage.raw`` (bytes) → ``EdiContent``, the records keyed by their external
    ID (``_parse_<format>``);
-   serializer, outgoing: the data of the mapper → bytes to send (``_serialize_<format>``).

**Modules**: ``json`` in ``edi_base`` (no dependency); ``csv`` in ``edi_format_csv``; ``xml`` in
``edi_format_xml`` (xmltodict). A client module adds its own format the same way.

Mapper
------

**What**: the conversion between the records of the remote system and Odoo records (``mapper``).

**Provides**:

-   incoming: ``EdiContent`` → ``EdiTodo``, what to do in Odoo for each external ID (create, update,
    unlink, call a method), the records to update being found by their links;
-   outgoing: Odoo records → data, one dict per record (optionally with the remote object to link it
    in).

**Mappers**:

-   *Custom* (``edi_base``): Python in a client module, ``edi.object._edi_mapper`` (incoming) and
    ``edi.integration._edi_map_out`` (outgoing). No server action or mapping to configure.
-   *No Mapping* (``edi_base``): incoming, only hands the records to the next integration.
-   *Server Action* (``edi_mapper_server_action``): a server action of type code.
-   *Field Mapping* (``edi_mapper_field``, incoming): mapping lines, an Odoo field read at a path of the
    received record, with a transform (value map, date format, ...), a default value, and keys to find
    the records not linked yet. ``edi_mapper_field_multi_model`` gives each line its own model, each
    model being linked in its own remote object.

Synchronization
===============

**What**: one unit of work (``edi.synchronization``), both the queue and the history: a **collect**
(get the records: receive them, or select the records to send) or a **process** (apply a batch to
Odoo, or send it). It has a state (pending, running, waiting, done, partially done, error, cancelled),
its attempts, its log (``edi.synchronization.log``) and, as configured, the data exchanged.

**Provides**: what the queue manager runs, what a user retries or cancels, and the history of an
integration (and the failed records, with their content and todo).

Queue manager
=============

**What**: the scheduled action ``edi.integration._cron_manage_queue``, the only place where data is
exchanged: a trigger only queues a synchronization.

**Provides**: the run of the due synchronizations one by one (highest priority first, locked so that
several workers never run the same one), the retries (a failed record is queued again after the retry
delay, doubled at each attempt), and the circuit breaker (an integration whose server keeps failing is
paused, and tried once an hour).

Data shapes
===========

The objects passed between the steps, in ``edi_base.tools``:

``EdiMessage``
    A message of the remote system: ``raw`` (bytes), ``name`` (file name, endpoint), ``ref`` (where it
    comes from: file path, URL; to acknowledge it), ``meta`` (HTTP status and headers, file size, ...).
    Made by the connection.
``EdiContent``
    The records received: ``{external_id: {"operation": "write" | "unlink" | "command", "values":
    {...}}}``. Made by the parser, read by the mapper, held by the process synchronizations.
``EdiTodo``
    What to do in Odoo: ``{external_id: [operations]}``, an operation being ``(Command.CREATE,
    {values})``, ``(Command.UPDATE, ids, {values})``, ``(Command.UNLINK, ids)`` or ``("method", ids,
    {arguments})``. Made by the mapper, executed by the integration.

Errors
======

``EdiTransportError``
    From the connection. Transient (no answer, 408, 429, 502, 503, 504): queued again without counting
    an attempt, and counted by the circuit breaker. Critical (401, 403): in error at once. Any other:
    counts an attempt.
``EdiFormatError``
    From the format: the data cannot be read or written. Counts an attempt.
``EdiConfigurationError``
    The integration is not configured correctly (e.g. a mapper returning an invalid todo): critical, in
    error at once.

Modules
=======

.. list-table::
   :header-rows: 1

   * - Module
     - Brings
   * - ``edi_base``
     - Connection (HTTP transport, every authenticator), remote objects and links, integrations, the JSON
       format, the Custom and No Mapping mappers, synchronizations and the queue manager
   * - ``edi_ftp_connection``, ``edi_sftp_connection``
     - The FTP and SFTP transports
   * - ``edi_format_csv``, ``edi_format_xml``
     - The CSV and XML formats
   * - ``edi_mapper_server_action``
     - The Server Action mapper
   * - ``edi_mapper_field``, ``edi_mapper_field_multi_model``
     - The Field Mapping mapper, and its lines on several models
   * - ``edi_archiving``
     - Archives the synchronizations in the Documents app before they are removed
