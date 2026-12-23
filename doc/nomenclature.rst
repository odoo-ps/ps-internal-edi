============
Nomenclature
============

The terms used in the code, the UI and the documentation of the EDI framework.
Terms marked *(planned)* belong to parts of the 20.0 redesign that are not implemented yet.

Actors
======

Remote system
    The third-party system Odoo exchanges data with (an ERP, a WMS, a marketplace, a bank, ...).

Framework module
    A module of this repository (``edi_base``, ``edi_ftp_connection``, ...). It adds generic
    capabilities: a transport, a format, a trigger, ...

Client module
    A module written for one customer/project that uses the framework to implement its
    integrations. It should mostly contain data (connections, integrations, mappings), and code only where
    configuration is not enough.

Connection
==========

Connection (``edi.connection``)
    The access to a remote system: *where* it is and *how we log in*. It combines a transport and an
    authentication and hides them: for the integrations, it is the interface of the remote system,
    receiving and sending messages (``EdiMessage``). It knows nothing about what is exchanged.

Transport (``edi.connection.transport``)
    *How bytes are moved*: ``http``, ``ftp``, ``sftp``, ... Each transport accepts some URL schemes
    and some authentications (see ``edi.connection._get_transports``).

Authentication (``edi.connection.auth_type``)
    *How we prove who we are*: ``none``, ``basic`` (username/password), ``api_key``, ``oauth2``,
    ``ssh_key``. Independent from the transport: any authentication accepted by the transport
    can be used with it. All of them are defined in ``edi_base``.

URL (``edi.connection.url``)
    Base address of the remote system, its scheme must match the transport:
    ``https://api.example.com/v1``, ``ftp://files.example.com``, ``sftp://files.example.com:2222``.

Path (``edi.integration.path``)
    Where an integration reads or writes its data, *relative to the URL* of the connection: an endpoint
    for HTTP (``customers``, i.e. ``https://api.example.com/v1/customers``), a folder for FTP/SFTP
    (``in/orders``). Paths belong to integrations, not to connections. A path can name the records
    of a call with placeholders: ``customers/{external_id}`` (one record per call) or
    ``customers?ids={external_ids}`` (several). Incoming, such a path is the *endpoint of a record*:
    the data of the records is fetched from it when they are processed.

Session
    An open connection with the remote system, returned by ``edi.connection._edi_connect`` as a
    context manager: valid until it is closed (a ``requests.Session``, an ``ftplib.FTP``, ...). Never
    stored.

Message (``EdiMessage``)
    A unit of data received from or answered by the remote system: one file, one HTTP response.
    Its ``raw`` data is bytes; turning it into content is the job of the parser of the integration.

Acknowledge
    Telling the remote system that a received message has been handled, e.g. moving a file to a
    *done* or *error* folder. A no-op for transports that have nothing to acknowledge (HTTP).

Data exchange
=============

Remote object (``edi.object``)
    A type of data of a remote system (customer, invoice, case, ...). Remote identifiers are only
    unique within a type, so the links belong to it. Objects and Odoo models are not one to one: two
    objects can be stored in the same model (companies and persons, bills and invoices), and the
    records of one object in several models (a remote case received as a lead or as a partner, by
    two integrations).

Link (``edi.link``)
    The identifier of an Odoo record in a remote system (*external ID*), within a remote object: the
    ``ir.model.data`` of a remote system, ``(object, external ID)`` for ``(module, name)``, pointing
    to a ``(model, record ID)``. One record per external ID and one external ID per record. Used to
    update instead of duplicate, and to resolve relations.

Integration (``edi.integration``)
    A flow: *what* is exchanged with a remote system, in one direction (incoming or outgoing): the data
    of one remote object, its path, format (parser or serializer), mapper, triggers and batch sizes,
    configured in the UI. Incoming, it turns messages into content (parser), content into a todo
    (mapper), and executes the todo; outgoing, records into data (mapper), then raw data (serializer).

Raw
    The data as received (``EdiMessage.raw``), bytes: the input of the parser.

Format (``edi.integration.format``)
    The format of the data exchanged: ``json`` (``edi_base``), ``csv`` (``edi_format_csv``), ``xml``
    (``edi_format_xml``), ... A format is a parser (incoming) and a serializer (outgoing), in one module.

Items path, external ID path
    Where the records are in the data, as dotted paths. In this JSON::

        {"data": {"customers": [{"id": "C1", "name": "Acme"}, ...]}}

    the *items path* is ``data.customers`` (the list of the records) and the *external ID path* is
    ``id`` (the external ID, inside each record). In XML, ``Orders.Order`` and ``Header.OrderNo``.
    The standard parsers require the external ID path.

Parser
    What turns raw data into content: ``_parse_<format>`` (``_parse_json``, ``_parse_csv``, ...).

Serializer
    What turns the data of the records to send into raw data: ``_serialize_<format>``.

Content (``EdiContent``)
    Records received, by external ID, each with an operation (``write``: create or update,
    ``unlink``, ``command``) and its values: ``{external_id: {"operation": "write", "values":
    {...}}}``. The output of the parser, and what a process synchronization holds. An ``EdiContent``
    object (a ``dict``, from ``edi_base.tools``), easy to split into batches.

Batch
    The records one process synchronization holds, up to the *queue batch size* of the integration:
    an ``EdiContent`` (incoming), or record IDs (outgoing). Each batch is processed in one
    transaction. Not to be confused with the *integration batch size*, the records of one call.

Mapper
    Incoming, what turns the content of a batch into a todo; outgoing, what turns records into data to
    send. The mapper of the integration: *Custom* (Python in a client module: ``edi.object._edi_mapper``,
    bound to the name of the remote object, and ``edi.integration._edi_map_out``), *No Mapping*, or one
    added by a module (*Field Mapping*, ``edi_mapper_field``; *Server Action*, ``edi_mapper_server_action``).

Field mapping (``edi.field.mapping``, module ``edi_mapper_field``)
    A line of the *Mapping* tab of an incoming integration: an Odoo field of a simple type, read at a
    remote path of the received values, with a default value, a transform (strip, upper, date format,
    value map, ...), whether it is required and whether it is used as key. Relational fields come later
    *(planned)*.

Key (of a field mapping)
    A mapping line used to find the Odoo record of a received record not linked yet (``use_as_key``): the
    record whose key fields have the received values is linked and updated instead of a new one being
    created.

Value map (``edi.value.mapping``)
    The translation table of a mapping line: a received value (``OPEN``) and the Odoo value written
    instead (``draft``), with what to do with a value not in the table: reject the record, leave it empty,
    or add it to the table.

Todo (``EdiTodo``)
    The output of the mapper: the operations to execute in Odoo, by external ID,
    ``(Command.CREATE, {values})``, ``(Command.UPDATE, ids, {values})``, ``(Command.UNLINK, ids)``
    or ``("method_name", ids, {arguments})``. An ``EdiTodo`` object (a ``dict``, from
    ``edi_base.tools``), with builders (``todo.create(external_id, values)``, ...); a mapper may also
    return a plain dict of the same shape.

Trigger
    What starts an integration: *Run Now*, *schedule* (scheduled actions of the integration, with their
    options), code queuing records, and *on change* (an Odoo record is created or updated) or *webhook*
    (the remote system calls Odoo) *(planned)*. A trigger never exchanges data itself: it only queues
    a synchronization, i.e. creates it as *pending*, for the queue manager to run it later.

Synchronization (``edi.synchronization``)
    One unit of work of an integration: a collect, or the processing of a batch. It is the queue
    (pending, running, waiting for its children) and the history (done, partially done, error,
    cancelled), kept for the number of days set on the integration.

Mode
    Of a synchronization, set when queued: *collect and process* (one step: the collect applies what it
    receives) or *collect, then process* (two steps: it queues process synchronizations).

Priority
    Of a synchronization: the one of its integration, 0 (the highest) for Run Now, inherited by the
    synchronizations it queues.

Integration batch size
    The limit of the remote system (``integration_batch_size``): the records sent or fetched in one call
    (or file), 0 for no limit, 1 for a path taking one record (``customers/{external_id}``).

Queue manager
    The cron running the synchronizations of the queue (``EDI: Queue Manager``), the highest priority
    first, woken up when something is queued, and staying alive with the cron progress API until the queue
    is empty.

Collect
    The first step of an integration, set by its ``collect_scope``. Incoming: receive the data at its
    path (*received data*) and parse it into ``EdiContent`` objects, or take its linked records, to
    fetch them again (*linked records*). Outgoing: select the records to send (*all records*,
    *records never sent*).

Process
    Apply content to Odoo (incoming: map, execute the todo) or send records (outgoing), in calls of
    up to the *integration batch size*.

Next integration (*Then Run*)
    The integration the records processed by an integration are handed to: list, then fetch each record; receive,
    then send.

Failed records
    The synchronizations given up after the maximum number of attempts (in error), with their errors,
    content (or record IDs) and todo, to retry them.

Attempt, transient error
    A record that fails is queued again, retried later, up to the maximum number of
    attempts of the integration. A transient error (remote system not reachable or overloaded: no answer, 408,
    429, 502, 503, 504) postpones it without counting an attempt.

Paused (circuit breaker)
    An integration whose server failed too many times in a row (*Pause After*): its synchronizations wait,
    one is tried every hour, and the first one that reaches the server resumes it.

Critical error
    An error that retrying cannot fix: the integration is not configured correctly
    (``EdiConfigurationError``), or the remote system refuses the access (401, 403). The records are in
    error right away.

Extension points
================

Hook
    A method designed to be overridden. Every hook is tagged in its docstring, so that it is clear
    *who* may override it (see the `developer guide <developer_guide.rst>`_).

Framework hook (``:edi-hook: framework``)
    Overridden by framework modules only, to plug in a new transport, format, ...

Client hook (``:edi-hook: client``)
    May be overridden by client modules, for what configuration cannot express. Kept to a minimum
    on purpose.
