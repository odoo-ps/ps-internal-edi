===============
Developer guide
===============

How the EDI framework is built and how to extend it.
What each part is and provides: `components <components.rst>`_; the terms: `nomenclature <nomenclature.rst>`_.

Principles
==========

-   **Configuration first.** An integration is data (connection, integration, mapping), editable in the
    UI. Code is the exception, for what configuration cannot express.
-   **Few hooks, explicitly tagged.** Only methods tagged as hooks are meant to be overridden;
    everything else is internal and may change without notice.
-   **Odoo native.** Extension goes through ``_inherit``, selection fields with ``selection_add``
    and ``super()`` calls. No registries, decorators or custom dispatch mechanisms.
-   **Independent dimensions.** Transport, authentication, format and trigger are chosen
    independently; adding one does not require touching the others.

Hooks
=====

Every method designed to be overridden says so in its docstring, with one of two tags:

``:edi-hook: framework``
    Extended by **framework modules** of this repository, to add a capability for everyone
    (a transport, a format, ...). Client modules must not override them:
    if a client needs one, the capability belongs in a framework module.

``:edi-hook: client``
    May be overridden by **client modules**, to implement what an integration cannot express by
    configuration. They are kept to a minimum; each one documents what it receives and returns.

A method without tag is not an extension point. To list the hooks with their method::

    grep -rnE "^    def |^        :edi-hook:" --include=*.py . | grep -B1 ":edi-hook:" | grep -v -- "--"

Tag a hook by adding the field to its docstring, before ``:param``/``:return``:

.. code-block:: python

    def _edi_connect(self):
        """Open a session with the remote system.

        :edi-hook: framework
        :return: a transport-specific session, to use as a context manager
        """

Override pattern
----------------

A hook implemented per transport (or per format, ...) handles its own value and delegates the
others to ``super()``:

.. code-block:: python

    def _edi_connect(self):
        if self.transport != "ftp":
            return super()._edi_connect()
        ...

Connection and transports
=========================

``edi.connection`` holds the URL and the credentials of a remote system, and exposes the same
transport API whatever the transport, inspired by ``ir.mail_server.connect`` / ``send_email``:

.. code-block:: python

    with connection._edi_connect() as session:
        for message in connection._edi_receive(session, "/in"):
            ...
            connection._edi_acknowledge(session, message, success=True)
        connection._edi_send(session, "/out", raw, name="orders.csv")

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Method (``:edi-hook: framework``)
     - Purpose
   * - ``_get_transports()``
     - Declare each transport: accepted URL ``schemes`` and ``auth_types``
   * - ``_edi_connect()``
     - Open a session (usable as a context manager), authenticated with ``auth_type``
   * - ``_edi_receive(session, path, ...)``
     - Return the available data as a list of ``EdiMessage``
   * - ``_edi_send(session, path, raw, ...)``
     - Send bytes, return the answer as an ``EdiMessage`` (or ``None``)
   * - ``_edi_acknowledge(session, message, success, ...)``
     - Mark a received message as handled (move or delete the file). Default: nothing
   * - ``_edi_test(session)``
     - Extra check for the *Test Connection* button, beyond opening the session

Rules for every transport:

-   Work with **bytes** only: decoding and parsing belong to the format layer.
-   Raise ``EdiTransportError`` (with the remote answer in ``raw`` when there is one) for any
    network, authentication or protocol error, so that callers handle one exception type.
-   Read credentials with ``sudo()``: they are restricted to administrators, while integrations may run
    as another user.
-   Never keep a session on a record or on the cursor: it only lives as long as its context manager. What
    must survive a run (e.g. an OAuth2 token) is stored in fields of ``edi.connection``.

Authentications
---------------

All the authentications and their credential fields are defined in ``edi_base``, whatever the
transport using them. Transport modules only declare which ones they accept (``_get_transports``)
and use them in ``_edi_connect``.

.. list-table::
   :widths: 22 78
   :header-rows: 1

   * - ``auth_type``
     - Usage
   * - ``none``
     - Public endpoint, anonymous FTP
   * - ``basic``
     - Username / password (HTTP Basic, FTP and SFTP login)
   * - ``api_key``
     - Key sent in a header or a query parameter, with an optional prefix (``Bearer``, ``Token``)
   * - ``oauth2``
     - Grant types ``client_credentials``, ``password`` and ``authorization_code``. The latter
       needs a user to click *Connect* once: the remote system redirects to
       ``/edi/oauth2/callback`` (the *Redirect URI* to register on the remote application), the
       refresh token is then used and rotated automatically. PKCE is used unless disabled.
   * - ``ssh_key``
     - Username + private key (SFTP)

Two options are combinable with any authentication:

-   **Client certificate** (mutual TLS, ``tls_client_auth``), for the transports declaring
    ``"client_certificate": True``: a PEM file (certificate, optionally with its key) or a PKCS#12
    file, with an optional password. It is checked on save and its expiry date is shown. Transports
    get it loaded in an ``ssl.SSLContext`` with ``_tls_ssl_context()`` (``ftplib.FTP_TLS(context=...)``;
    HTTP mounts ``_http_tls_adapter()`` on its ``requests.Session``): no file outlives it.
-   **Extra headers** (HTTP, ``http_use_headers``): one ``Name: value`` per line, sent with every
    request, e.g. an Azure API Management subscription key or an API version.

The *Credentials* tab of the form shows the fields listed by ``_get_auth_fields()`` for the
selected ``auth_type``, through the computed ``auth_field_names``
(``invisible="'username' not in auth_field_names"``).

Adding an authentication
------------------------

An authentication specific to one remote system (request signing, login call returning a session
cookie, provider specific token, ...) is added by the client module, like any selection value:

.. code-block:: python

    class EdiConnection(models.Model):
        _inherit = "edi.connection"

        auth_type = fields.Selection(selection_add=[("acme_hmac", "ACME Signature")],
                                     ondelete={"acme_hmac": "set default"})
        acme_key = fields.Char(copy=False)

        def _get_transports(self):
            transports = super()._get_transports()
            transports["http"]["auth_types"] += ("acme_hmac",)
            return transports

        def _get_auth_fields(self):
            return {**super()._get_auth_fields(), "acme_hmac": ("acme_key",)}

        def _http_authenticate(self, session):
            if self.auth_type != "acme_hmac":
                return super()._http_authenticate(session)
            session.auth = AcmeHmacAuth(self.sudo().acme_key)  # a requests.auth.AuthBase

That is six steps, five of them above:

#.  the value in the ``auth_type`` selection (with its ``ondelete``);
#.  its credential fields on ``edi.connection`` (``copy=False`` for secrets, read with ``sudo()``:
    the connections are restricted to administrators);
#.  the transports accepting it, in ``_get_transports`` (without this, it cannot be selected);
#.  its fields, in ``_get_auth_fields``, so that the *Credentials* tab shows them;
#.  its implementation, in ``_http_authenticate``, calling ``super()`` for the others;
#.  its fields in the form: ``_get_auth_fields`` only shows or hides the fields of the view, it does
    not add them. They go to the ``credentials`` group of the *Credentials* tab:

.. code-block:: xml

    <record id="connection_form_view" model="ir.ui.view">
        <field name="name">edi.connection.form.view.inherit.acme</field>
        <field name="model">edi.connection</field>
        <field name="inherit_id" ref="edi_base.connection_form_view"/>
        <field name="arch" type="xml">
            <group name="credentials" position="inside">
                <field name="acme_key" password="True" invisible="'acme_key' not in auth_field_names"/>
            </group>
        </field>
    </record>

``_http_authenticate`` and ``_get_auth_fields`` are ``:edi-hook: client``. An authentication that no
code handles is refused when the session is opened.

File based transports
---------------------

FTP and SFTP share the same logic, implemented once in ``edi_base`` for every transport declared
``"file_based": True`` in ``_get_transports()``:

-   ``_edi_receive(session, folder, pattern="*.csv", limit=100, modified_after=None)`` lists the
    files of the folder (not the sub-folders), filters them, sorts them, keeps the first ``limit``
    ones and downloads them
-   ``_edi_send(session, folder, raw, name="orders.csv")`` uploads under a temporary
    ``<name>.<random>.filepart`` name then renames it, so that the remote system never picks up a
    partial file; the temporary file is deleted (best effort) if the upload fails
-   ``_edi_acknowledge(session, message, success)`` handles the received file according to the
    connection:

    -   processed successfully (``file_processed_action``): moved to ``file_success_folder``
        (default), deleted, or left in place
    -   failed: moved to ``file_failed_folder`` when the processed files are moved and it is set,
        otherwise left in place, to be received again (retried) on the next run

    The folders are relative to the folder of the file (``done``: ``in/done``), or to the folder
    of the URL when they start with ``/``
-   when the target file already exists, ``file_on_conflict`` decides: fail, rename the existing
    file (``<name>-<UTC date>-utc.old``) or replace it (``_file_replace``: atomic when the
    transport supports it, otherwise the existing file is renamed aside and only deleted once
    the new one took its place)

**Order.** When the processed files leave the folder (moved or deleted), the folder only holds
pending files: the most recent ones are received first. When they are left in place (e.g. the
remote system cleans the folder itself), the oldest ones are received first, and the caller passes
the date of the last processed file as ``modified_after`` so that each run continues after it,
instead of receiving the same oldest files again. Without date from the transport, the files are
sorted by name.

**Folders.** All the folders are relative to the folder of the connection URL: with
``sftp://host/acme``, ``in`` is ``/acme/in``; with ``sftp://host/``, it is ``/in``; without path
(``sftp://host``), it is ``in`` in the login directory of the user. A folder or a file name
resolving outside of it (``..``) is refused, and a file name cannot contain ``/``.

A transport module only implements the primitives, all ``:edi-hook: framework``,
raising ``EdiTransportError`` on any error:

.. list-table::
   :widths: 40 60
   :header-rows: 1

   * - Method
     - Purpose
   * - ``_file_list(session, path)``
     - ``[(name, meta), ...]`` of the files of a folder, in any order. ``meta`` should give
       ``size`` and ``modify`` (aware datetime), used to sort them
   * - ``_file_exists(session, path)``
     - Whether a file exists. Default: based on ``_file_list``, override when cheaper
   * - ``_file_read(session, path)``
     - Content of a file, as bytes
   * - ``_file_write(session, path, raw)``
     - Write a file, replacing it if it exists
   * - ``_file_rename(session, path, new_path)``
     - Rename or move a file (the target does not exist)
   * - ``_file_replace(session, path, target)``
     - Move a file over an existing one. Default: in two steps, override with an atomic rename
       when available (e.g. SFTP ``posix-rename``)
   * - ``_file_delete(session, path)``
     - Delete a file

Adding a transport
------------------

A framework module (e.g. ``edi_ftp_connection``):

#.  adds the value to the ``transport`` selection (``selection_add``, ``ondelete="cascade"``);
#.  declares it in ``_get_transports()``, with the URL schemes and the authentications it accepts,
    and whether it supports client certificates and is file based;
#.  overrides ``_edi_connect`` and, for a file based transport, the ``_file_*`` primitives (or
    the other ``_edi_*`` methods otherwise), following the override pattern above;
#.  adds its transport-specific fields, if any (e.g. the FTP passive mode), to the form in the
    ``transport`` group, ``invisible`` unless its transport is selected; a field that rarely needs a
    change is also hidden unless ``show_advanced``, and declared with its default value in
    ``_get_advanced_defaults()`` (``:edi-hook: framework``), so that ``show_advanced`` is checked as
    soon as it is changed;
#.  tests the transport by mocking the underlying library (``ftplib``, ...), e.g. with an
    in-memory fake server as in ``edi_ftp_connection``.

Integrations and the queue
==========================

An integration (``edi.integration``) exchanges data with a remote system, through a connection, in
one direction:

-   incoming: the records of a remote object (``object_id``, required), written in Odoo models, the
    ``model_id`` of the integration by default (optional: an operation of the todo can name its
    model);
-   outgoing: the records of an Odoo model (``model_id``, required), linked in a remote object, the
    ``object_id`` of the integration by default (optional: the mapper can choose another one per
    record; without any, the records are sent without being linked).

The links (``edi.link``, the ``ir.model.data`` of a remote system: ``(object, external_id)`` →
``(model, res_id)``) belong to the object, whatever the model of their record:
``edi.object._get_records(external_ids, model=None)``, ``_get_external_ids(records)`` and
``_link(pairs)`` read and write them.

It never exchanges data in the transaction of what triggers it::

    trigger -> synchronization (queued) -> queue manager

-   **Trigger**: Run Now (priority 0, the highest), a scheduled action of the integration
    (``cron_ids``: ``ir.cron`` with ``edi_integration_id``, created from the integration form, whose code
    calls ``_edi_cron_trigger``), or code calling ``integration._edi_enqueue(records)`` (outgoing). It only
    queues a synchronization (``_edi_request_collect``: one collect waiting at a time per integration), with
    the ``trigger_options`` of the scheduled action, and wakes the queue manager up (``ir.cron._trigger``).
    ``operational`` tells whether a trigger runs the integration (a warning is shown otherwise).
-   **Queue manager**: the cron ``edi_base.ir_cron_edi_queue_manager``
    (``edi.integration._cron_manage_queue``). It takes the due pending synchronizations one by one
    (``_edi_take_next``: ``priority``, ``attempts``, ``id``; locked and committed as ``running``, so that
    several workers can run side by side), runs them, and stays alive with the cron progress API
    (``_commit_progress``) until the queue is empty. Synchronizations left ``running`` by a worker that
    died go back to ``pending``.

Synchronizations
----------------

``edi.synchronization`` is both the queue and the history: one record per unit of work, kept after it
ran, then removed by an autovacuum after ``keep_done_days`` (``done``) or ``keep_failed_days``
(``error``, ``partial``, ``cancelled``) of its integration. Before removal, ``_edi_archive``
(``:edi-hook: framework``, implemented by ``edi_archiving`` in the Documents app) archives them.

**Step** (``step``): ``collect`` (get the records: receive them, or select the ones to send) or
``process`` (handle a batch: apply it to Odoo, or send it). See Incoming and Outgoing for what each
one does.

**Mode** (``mode``): how a collect hands over its data. It is set at creation from ``use_queue``, so a
change of the integration never affects what is already queued.

.. list-table::
   :widths: 15 85
   :header-rows: 1

   * - Mode
     - Behaviour
   * - ``one_step``
     - The collect applies what it receives itself (incoming without ``use_queue``). Only the records that
       fail are queued, in process children.
   * - ``two_steps``
     - The collect queues process children of ``queue_batch_size`` records, run later by the queue
       manager. Always the case for outgoing integrations.

**State** (``state``):

.. list-table::
   :widths: 15 85
   :header-rows: 1

   * - State
     - Meaning
   * - ``pending``
     - Queued: run by the queue manager when due (``next_attempt``)
   * - ``running``
     - Taken by a worker (``_edi_take_next``); back to ``pending`` if the worker dies
       (``_edi_recover_running``)
   * - ``waiting``
     - Ran, but some of its children are not finished yet
   * - ``done``
     - Everything succeeded, children included
   * - ``partial``
     - Some records succeeded, others failed (itself or in its children)
   * - ``error``
     - Nothing succeeded: failed until ``max_attempts``, or all its children failed or were cancelled
   * - ``cancelled``
     - Cancelled by a user (*Cancel*)

Transitions::

    pending --> running --> done | error         (no children)
                        --> pending               (retried: transient error, or failed before max_attempts)
                        --> waiting --> done | partial | error   (children, once they are all finished)
    pending | error --> cancelled

At the end of a run, ``_edi_finish`` sets the state of the synchronization from the one of its children,
and ``_edi_update_state`` propagates it up to its parents.

**Chain**: a process synchronization created by another one (a collect, or a retry of failed records) is
its child.

-   ``parent_id``: the synchronization it comes from; ``original_sync_id``: the first one of the chain;
-   ``priority``, ``trigger``, ``trigger_options``, ``mode``: copied from the parent;
-   synchronizations queued by code or by another integration (``_edi_queue``) have no parent, with
    ``trigger`` ``code``.

Incoming
--------

**Data**: what the steps exchange.

.. list-table::
   :widths: 15 85
   :header-rows: 1

   * - Data
     - Shape
   * - raw
     - The data received, ``EdiMessage.raw`` (bytes)
   * - content (``EdiContent``)
     - ``{external_id: {"operation": "write" | "unlink" | "command", "values": {...}}}``: ``write``
       creates or updates (the mapper decides which, with the links); ``command`` carries the method name
       in ``"command"``. Stored in ``content`` of a process synchronization.
   * - todo (``EdiTodo``)
     - ``{external_id: operation}`` (or a list of operations), see the mapper below. Stored in ``todo``
       of a synchronization in error.

**Process**::

    collect:  receive -> parse -> raw becomes content -> apply now (one_step) or re-queue (two_steps)
    process:  [fetch] -> map: content becomes todo -> execute -> link -> hand over -> settle

.. list-table::
   :widths: 5 20 40 35
   :header-rows: 1

   * - #
     - Stage
     - What it does
     - Method
   * - 1
     - Receive
     - Reads ``path`` (``collect_scope`` ``fetch``). Each message is handled and committed on its own:
       a message that cannot be read is refused (acknowledged with ``success=False``), the others go on.
       With ``collect_scope`` ``linked`` (endpoint of a record), nothing is received: the content is
       every linked record, to fetch again.
     - ``_edi_collect``, then the transport's ``_edi_receive`` and ``_edi_acknowledge``
   * - 2
     - Parse
     - Raw to content, with the parser of the format. The parsers of the framework (JSON, CSV, XML) read the
       records at ``items_path`` and key them by ``external_id_path`` (required), as ``write``
       operations; a record received twice is kept once, with its last values.
     - ``_edi_parse(raw)`` → ``_parse_<format>(raw)`` (``:edi-hook: framework``, ``@api.model``)
   * - 3
     - Apply or queue
     - ``one_step``: goes on with stage 4 in the collect itself. ``two_steps``: queues process children of
       ``queue_batch_size`` records.
     - ``_edi_receive_content``
   * - 4
     - Fetch (optional)
     - Only if ``path`` holds ``{external_id}`` (``integration_batch_size`` 1) or ``{external_ids}``:
       fetches the data of the records first, ``integration_batch_size`` per call (0: no limit).
     - ``_edi_fetch``
   * - 5
     - Map
     - Content to todo, for the whole batch. The trigger options are in the context,
       ``edi_trigger_options``.
     - ``edi.object._edi_mapper(integration, content)`` (``:edi-hook: client``)
   * - 6
     - Execute
     - Runs the todo: the creations together (one by one if that fails), every other record in a
       savepoint, so a failing record does not fail the others.
     - ``_edi_execute``
   * - 7
     - Link
     - Links the records created or updated to their external ID.
     - ``edi.object._link``
   * - 8
     - Hand over
     - Queues the records done for ``next_integration_id``, if any.
     - ``_edi_hand_over``
   * - 9
     - Settle
     - Counts what is done and failed, queues the failures again (see Errors).
     - ``_edi_settle``

Stages 4 to 9 are ``_edi_apply``: the process step, or the end of a collect in one step.

**Mapper** (stage 5): returns the todo of a batch, one operation (or a list of them) per external ID::

    (Command.CREATE, {values})
    (Command.UPDATE, ids, {values})
    (Command.UNLINK, ids)
    ("method_name", ids, {keyword arguments})   # a public method of the model
    ("crm.lead", Command.CREATE, {values})      # any of them on another model than the default one

``EdiTodo`` builds it: ``todo.create(external_id, values, model=None)``, ``update(external_id, ids,
values, model=None)``, ``unlink(external_id, ids, model=None)``, ``call(external_id, method, ids,
kwargs=None, model=None)``; each one adds an operation to the record. ``todo.fail(external_id, error)``
fails one record (it is retried like a record failing to be written) without failing the batch. A plain
dict of the same shape is accepted too.

By default, the mapper of the integration (``mapper``): ``custom`` (the client module implements
``_edi_mapper``), ``none`` (nothing to do, e.g. a list of IDs handed to a next integration that fetches
the records), or one added by a module (``field_mapping``,
``server_action``). A record of the content left
out of the todo has nothing to do.

**Endpoint of a record**: an integration whose path fetches records (stage 4), run alone, collects
every linked record: the update integration, next to the one that lists the records.

Outgoing
--------

Outgoing integrations are always in two steps.

.. list-table::
   :widths: 5 20 40 35
   :header-rows: 1

   * - #
     - Stage
     - What it does
     - Method
   * - 1
     - Select (collect)
     - Queues the records of ``domain`` (``collect_scope`` ``domain``: all of them; ``new``: the ones
       never sent), except the ones already waiting, in process children of ``queue_batch_size``
       record IDs. Records queued by code a few at a time fill the last synchronization waiting.
     - ``_edi_collect_records``; from code, ``_edi_enqueue(records)``
   * - 2
     - Map
     - Records to data, record by record if the batch fails, to isolate the failing ones. The mapper may
       return ``(data, remote object)`` per record, to link it in another object than the integration's.
     - ``_edi_map_out_records`` → ``_edi_map_out`` (``:edi-hook: client``)
   * - 3
     - Serialize
     - Data to raw, with the serializer of the format.
     - ``_edi_serialize`` → ``_serialize_<format>`` (``:edi-hook: framework``)
   * - 4
     - Send
     - ``integration_batch_size`` records per call (or file).
     - ``_edi_send``, then the transport's ``_edi_send``
   * - 5
     - Link
     - Links the records to the external IDs found in the sent data.
     - ``_edi_sent``
   * - 6
     - Hand over
     - Queues the records sent for ``next_integration_id``, if any.
     - ``_edi_hand_over``
   * - 7
     - Settle
     - Counts what is done and failed, queues the failures again (see Errors).
     - ``_edi_settle``

Stages 2 to 7 are ``_edi_send_records``: the process step.

Errors
------

What fails is queued again (``_edi_settle``), with a delay (``retry_delay``, doubled at each attempt),
until ``max_attempts``, then left in error with its content (or record IDs), its todo and its errors,
listed in **Failed Records**, where it can be retried or cancelled:

-   a process synchronization of which nothing succeeded is queued again itself;
-   otherwise the failed records go to a child; a collect in one step that received its data but failed
    to apply it is retried as a process synchronization holding the content: the data is never received
    again;
-   a collect that cannot receive is queued again itself.

Critical errors are in error right away, without retry: retrying cannot help until someone fixes the
setup. They are the errors whose ``critical`` attribute is true (``_is_critical``):

-   ``EdiConfigurationError`` (a ``UserError``), raised by the framework when the integration is not
    configured correctly: a mapper returning an invalid todo, an operation without model, a mapper not
    implemented;
-   ``EdiTransportError`` with the status 401 or 403: the remote system refuses the credentials or the
    access.

In a batch, the records failing with a critical error are given up (a child in error), the others are
retried as usual.

A call refused as a whole (not a transient error) is made again by halves, down to single records
(``_edi_call_by_halves``). A transient transport error (``EdiTransportError.transient``: no answer or
timeout, 408, 429, 502, 503, 504: the server is unavailable) queues again without counting an attempt,
after the retry delay doubled at each server error in a row (an hour at most, ``_edi_server_delay``). A
500 counts an attempt: the request itself may be what makes the server fail, and the batch is split by
halves to find it.

**Circuit breaker**: the integration counts the server errors in a row (``server_error_count``,
``_edi_server_failed``); any answer of the server resets it (``_edi_server_ok``). After
``max_server_errors`` (5 by default, 0: never), the integration is **paused** (``paused_date``) and the
administrators are notified in its chatter: the queue manager skips its synchronizations, except one try
an hour (``next_probe``); the first try that reaches the server resumes it, and so does the button
*Resume* (``action_resume``). The records keep their attempts: nothing fails while the server is down.

Each synchronization has its log (one line per
batch of failed records, with the answers of the remote system) and, according to ``store_content``,
the exchanged data.

Why synchronizations of batches and not one queue row per record: thousands of records synced at each
run would make millions of rows (and exhaust the IDs of the table). A synchronization holds up to
``queue_batch_size`` records, and the state stays per record where it matters: only the failed records
are queued again.

Mappers
-------

Each mapper but the custom one is a module, so that the form of an integration only shows what it
uses.

``custom`` (``edi_base``)
    Python in a client module, see *Custom mapper* below. Nothing to configure.

``none`` (``edi_base``)
    Incoming only: nothing to do, the records are handed to the next integration.

``field_mapping`` (incoming, module ``edi_mapper_field``)
    The mapping lines of the integration (``edi.field.mapping``, tab *Mapping*): an Odoo field of a
    simple type (char, text, html, integer, float, monetary, boolean, date, datetime, selection; the
    relational fields come later) read at a dotted ``remote_path`` of the received values, with
    ``required``, a ``default_value`` and an optional ``transform`` (strip, upper, lower, date format,
    round, HTML to text, value map). The value is then converted to the type of the field: booleans from
    ``true``/``false``, ``yes``/``no``, ``1``/``0``; dates and datetimes from ISO 8601 (or the date
    format), a datetime without timezone being in the ``timezone`` of the line (UTC by default); a
    selection value must be one of its keys.

    **Value map** (``transform`` ``value_map``, button *Value Map* of the line): the received value,
    compared as text, is replaced by its Odoo value (``edi.value.mapping``), then converted as above; an
    empty Odoo value is an empty value. A value not in the map (``value_missing``): the record fails
    (``reject``, default), the value is empty (``empty``), or it is added to the map without Odoo value, to
    fill in later, and is empty (``create``).

    **Keys** (``use_as_key``): a record not linked yet is first searched in the model by the values of the
    key lines (``_edi_match``). Found: it is linked and updated (even when nothing changes, to link it).
    Not found, or a key value missing or empty: created. Several found, or the record found already linked
    to another external ID (or matched by another record of the batch): the record fails.

    A record not linked yet is created; a linked one is updated with only the fields whose value changes
    (nothing is written when nothing changes). A path missing from the record leaves the field as it is
    on update; an empty value (``null``, ``""``) clears it, unless a default value is set or the field is
    required. ``unlink`` operations delete the linked record; ``command`` operations call their method on
    it. A record whose values cannot be read fails alone (``EdiTodo.fail``), with the field and the path
    in its error (``_edi_map_fields``).

    The lines are mapped model by model (``_edi_mapping_groups``: the model, its lines, the remote object
    and the external ID path its records are linked by), and each record written is linked in the remote
    object of its model (``_edi_link_executed``). Without other module, one group: the model of the
    integration, linked to the external ID of the received record. ``edi_mapper_field_multi_model``
    gives each line its own model, and each model its remote object and external ID path (*Linked By*).

``server_action`` (``edi_mapper_server_action``)
    An ``ir.actions.server`` of type code, on the model of the integration. Incoming: run once per batch,
    with in its context ``edi_content`` (the ``EdiContent`` of the batch), ``edi_linked`` (``{external_id:
    record ID}`` of the model of the integration, also in ``records``), ``edi_links`` (``{external_id:
    [model, record ID]}``, of any model), ``edi_trigger_options`` and ``edi_integration_id`` (the note of
    the tab *Mapping* says the same); set ``action`` to the todo::

        todo = {}
        linked = env.context["edi_linked"]
        for external_id, entry in env.context["edi_content"].items():
            vals = {"name": entry["values"]["name"]}
            if external_id in linked:
                todo[external_id] = (1, [linked[external_id]], vals)  # Command.UPDATE
            else:
                todo[external_id] = (0, vals)  # Command.CREATE
        action = todo

    Outgoing: run on the records of a synchronization; set ``action`` to a list of dicts, one per record, in
    the same order::

        action = [{"id": record.ref, "name": record.name} for record in records]

Custom mapper
    A client module implements ``_edi_mapper`` of ``edi.object`` (``:edi-hook: client``) for its
    remote object, bound to its name (which cannot be changed once created), calling ``super()``
    for the others:

    .. code-block:: python

        from odoo.addons.edi_base.tools import EdiTodo


        class EdiObject(models.Model):
            _inherit = "edi.object"

            def _edi_mapper(self, integration, content):
                if self.name != "ACME Order":
                    return super()._edi_mapper(integration, content)
                linked = self._get_records(list(content))
                todo = EdiTodo()
                for external_id, entry in content.items():
                    vals = {"client_order_ref": entry["values"]["ref"]}
                    if order := linked.get(external_id):
                        todo.update(external_id, order.ids, vals)
                    else:
                        todo.create(external_id, vals)
                return todo

    This is also where the logic of a 19.0 ``_process_content`` is ported. Outgoing, a client module
    implements ``_edi_map_out(records)`` of ``edi.integration`` for its integration (mapper ``custom``).
    A framework module adding a mapper adds its value to the ``mapper`` selection (``selection_add``,
    ``ondelete`` ``set default``) and overrides ``_edi_map_content(content)`` and
    ``_edi_map_out(records)``, calling ``super()`` for the other mappers (see
    ``edi_mapper_server_action``).

Adding a format
---------------

A format is a module (``edi_format_csv``, ``edi_format_xml``; JSON is in ``edi_base``): its parser and
its serializer share its options. It adds the value to the ``format`` selection (``ondelete``
``set default``) and to ``_get_formats()`` (extension, content type; ``records``: the parser reads
records keyed by ``external_id_path``, which is then required; ``items_path``: the records are at the
items path), and implements its parser ``_parse_<format>(raw)`` (``@api.model``,
returning the content, an ``EdiContent`` or a dict of the same shape; ``_edi_records_content`` turns
a list of records into it) and its serializer
``_serialize_<format>(data)`` (``:edi-hook: framework``). A client module can add a custom parser
the same way. The standard formats read and write the same structure, with dotted paths
(``customer.vat``, ``lines.0.qty``): XML is read and written by xmltodict (attributes
``@name``, text ``#text``, repeated elements as lists). The parser and the serializer raise
``EdiFormatError`` (or ``ValueError``) on invalid data.

Tests
=====

-   Base test classes on ``odoo.addons.base.tests.common.BaseCommon``. In 20.0 each test runs as a
    dedicated ``test_user``: grant it groups with ``_test_user_groups``, e.g.
    ``_test_user_groups = ("base.group_system",)`` for connections.
-   Never reach a real remote system: mock the library at its boundary
    (``requests.Session.request``, ``requests.post``, ...).
-   Integrations: ``edi_base/tests/common.py`` (``EdiIntegrationCommon``) replaces the transport of the
    connections (``patch_transport``) and runs the queue manager without committing (``dispatch``).
    Integrations created in the test work as the ones of data files.
-   With odev, pass the path of the repository explicitly, otherwise the main checkout may be used::

        odev test <database> <path/to/ps-internal-edi> -i edi_base -t /edi_base

Upgrade from 19.0
=================

Each module migrates its own 19.0 data in ``migrations/20.0.1.0.0/``. Data still needed by another
module (e.g. the 19.0 JSON ``configuration`` of connections, read by the transport modules and the
integrations) is only removed in an ``end-`` script, once every module has been migrated.
