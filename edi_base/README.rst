==================
Framework edi_base
==================

Data exchange between Odoo and remote systems (APIs, file servers, ...), configured in the UI.
The terms used here are defined in the `nomenclature <../doc/nomenclature.rst>`_, the extension
points in the `developer guide <../doc/developer_guide.rst>`_.

.. note::
    Being rebuilt for 20.0: this version contains the connections, the integrations with their queue, the
    JSON format and the custom mapper. Other formats and mappers are modules (``edi_format_csv``,
    ``edi_format_xml``, ``edi_mapper_server_action``, ``edi_mapper_field``). The on change and webhook triggers come next.

-----------
Connections
-----------

Menu **EDI ▸ Configuration ▸ Connections**. A connection says *where* the remote system is and
*how Odoo logs in*. Two independent choices:

-   **Transport**: how the bytes are moved. ``http`` (HTTP or HTTPS) is in this module, ``ftp``
    in ``edi_ftp_connection``, ``sftp`` in ``edi_sftp_connection``.
-   **Authentication**: how Odoo proves who it is. Any authentication accepted by the transport
    can be used with it.

.. list-table::
   :widths: 22 48 30
   :header-rows: 1

   * - Authentication
     - Credentials
     - Transports
   * - None
     - —
     - HTTP, FTP
   * - Username / Password
     - username, password
     - HTTP (Basic), FTP, SFTP
   * - API Key
     - key, sent in a header or a query parameter, with an optional prefix (``Bearer``, ``Token``)
     - HTTP
   * - OAuth2
     - client ID/secret and token URL. Grant types: client credentials, password, or
       authorization code (a user clicks *Connect* once, see below)
     - HTTP
   * - SSH Key
     - username, private key (RSA, ECDSA, Ed25519), passphrase
     - SFTP

The credentials are in the *Credentials* tab. A client module can add an authentication specific to
one remote system, see the developer guide. The **Test Connection** button checks the URL and the
credentials.

Optional settings
=================

In the tabs of the form, depending on the transport. The settings that rarely need a change
(timeout, API key header and prefix, OAuth2 scope and PKCE, conflict policy of the sent files, FTP
passive mode, client certificate, extra headers) are only shown with **Advanced Settings**, which
is checked automatically as soon as one of them is changed.

-   **File Transfer** (FTP, SFTP):

    -   *Received files*, once processed: moved (to the success folder, default ``done``), deleted,
        or left in place. When processing fails: moved to the failed folder (default ``error``) if
        the processed files are moved, otherwise left in place to be retried. The folders are relative to the folder of the file
        (``done`` for ``in/done``), or to the path of the URL if they start with ``/``.
    -   *Sent files*, when a file with the same name exists: fail, rename the existing file
        (``<name>-<UTC date>-utc.old``) or replace it.

-   **Client Certificate** (HTTPS, FTPS): mutual TLS, combinable with any authentication. Upload
    a PEM file (certificate, optionally with its private key) or a PKCS#12 file (``.p12``,
    ``.pfx``), with its password if any. Its expiry date is shown.
-   **HTTP Headers** (HTTP): extra headers sent with every request, one ``Name: value`` per line,
    e.g. an Azure API Management subscription key or an API version.

URL
===

The URL holds the scheme of the transport, the server, its port, and a base path:

-   ``https://api.example.com/v1``: the endpoints of the integrations are relative to it
-   ``sftp://files.example.com:2222/acme``: the folders of the integrations are relative to ``/acme``
-   ``sftp://files.example.com``: without path, the folders are relative to the login directory

OAuth2 authorization code
=========================

For the APIs where a user gives Odoo access (Microsoft 365, Google, Xero, Exact Online, ...):

#.  in the application of the remote system, register the **Redirect URI** shown on the connection
#.  fill the authorization URL, token URL, client ID/secret and scope (with ``offline_access`` or
    equivalent, to get a refresh token)
#.  click **Connect**, log in on the remote system and accept

The tokens are then renewed automatically. If the access is revoked, the errors ask to click on
*Connect* again.

-----
Integrations
-----

Menu **EDI ▸ Integrations**. An incoming integration receives the data of a **remote object** (menu
*EDI ▸ Configuration ▸ Remote Objects*: a type of data of the remote system, e.g. Customer, Invoice,
Case), written in Odoo models (the **Odoo model** of the integration by default, the mapper can write
others). An outgoing integration sends records of an **Odoo model**, linked to a remote object by
default (optional, the mapper can choose another one; without it, the records are sent without being
linked). The remote object holds the **links** between the external IDs
and the Odoo records (menu *EDI ▸ Configuration ▸ Links*), like ``ir.model.data`` for the XML IDs.
The integrations of an object share its links: the customers imported by one integration are
updated, not duplicated, by another one, and the IDs of the exported customers are known to the
import. Objects and models are not one to one: companies and persons of a remote system can be two
objects, both in Contacts; a remote case can be received as a lead or as a partner, by two
integrations of the same object.

Integrations run in the background. A trigger only queues a **synchronization** (menu *EDI ▸
Queue*), run by the *EDI: Queue Manager* cron, the highest *Priority* first:

-   **Triggers** (tab *Triggers*): *Run Now* (with the highest priority), and *Schedule*: one or several
    scheduled actions of the integration, listed in the tab (start, period, options as a JSON object
    given to the synchronizations, active). A banner warns when no trigger runs the integration.
-   **Collect**: receives

    -   incoming: the records received at the path (endpoint or folder). A record received
        twice in the same data is kept once, with its last data. Received files are moved or
        deleted once received.
    -   incoming, when the endpoint is the one of a record (``customers/{external_id}``): every
        record already linked, to fetch its data again
    -   outgoing: the records of the domain (tab *Records*), all of them or the ones never sent,
        except the ones already waiting
-   **Process**. Incoming, without *Use Queue* (tab *Processing*), the collect applies the records
    received itself (collect and process); with it, it queues them in process synchronizations of
    *Queue Batch Size* records, applied one at a time (collect, then process). Outgoing integrations
    always queue the records to send. The *Integration Batch Size* (tab *Path*) is the limit of the
    remote system: e.g. synchronizations of 100 records sent 10 per call, 1 per call
    (``customers/{external_id}``), or 0 for no limit (files). Incoming: the data of the records is
    fetched first when the endpoint is the one of a record, then the mapper says what to do with them
    (create, update, delete, call a method), and the records are linked to their external ID.
    Outgoing: the records are converted by the mapper, and sent. A call refused as a whole is sent
    again by halves, to find the faulty records.

An integration can hand the records it processed to the next one (*Then Run*):

-   list, then fetch: an integration receives the list of the customers (``customers``), with *No Mapping*
    if the list only holds their IDs; the next integration fetches each of them
    (``customers/{external_id}``) and creates or updates them. Run alone, the second integration fetches
    again every linked customer: the update integration.
-   receive, then send: the records received by an integration are sent by an outgoing integration of the same
    model, if they match its domain.

A record that fails does not fail the others: the failed records are queued again (in a child
synchronization, holding the data received: it is not received again), retried later (*Retry Delay*,
doubled each time) until the *Maximum Attempts*, then listed in **Failed Records** (menu *EDI ▸ Failed
Records*), with their errors, the data received and what the mapper wanted to do, where they can be
retried. When the remote system cannot be reached (no answer, 502, 503, 504, 429), the records wait without
counting an attempt. After *Pause After* such errors in a row (5 by default, tab *Processing*), the
integration is **paused**: the administrators are notified, a red banner shows it, and one synchronization
is tried every hour until the server answers again (or click **Resume**).
Retrying cannot help when the integration is not configured correctly (e.g. a mapper returning
an invalid result) or when the remote system refuses the credentials (401, 403): these records go to
*Error* right away.

A synchronization is *Pending*, *Running*, then *Done* or *Error* (or *Cancelled*); one that queued
others is *Waiting* until they are finished, then *Done* (all succeeded), *Error* (all failed) or
*Partially Done*. Each one keeps its log and, when *Store Exchanged Data* says so, the exchanged data.
They are removed after the number of days set on the integration (tab *Processing*): *Keep Successful
Synchronizations* (done ones, 7 days by default) and *Keep Failed Synchronizations* (60 days). The module
``edi_archiving`` stores them in the Documents app first.

Format
======

JSON (tab *Format*); CSV and XML with the modules ``edi_format_csv`` and ``edi_format_xml``. The
**items path** says where the records are (``data.customers``), the **external ID path** where the
external ID is in a record (``id``, ``Header.OrderNo``, required to receive records).

Mapper
======

-   **Custom**: the conversion is written in Python in a client module (see the developer guide).
-   **No Mapping**: incoming, the records received are only handed to the next integration.
-   **Field Mapping** (incoming, module ``edi_mapper_field``): the fields of the records are written
    from the received values, set line by line in the tab *Mapping*, without code.
-   **Server Action**: with the module ``edi_mapper_server_action``.

-------
Example
-------

Connections are usually created in data files of the client module, with ``noupdate`` so that the
credentials set in production are kept::

    <odoo noupdate="1">
        <record id="acme_api" model="edi.connection">
            <field name="name">ACME API</field>
            <field name="transport">http</field>
            <field name="url">https://api.acme.com/v2</field>
            <field name="auth_type">oauth2</field>
            <field name="oauth2_grant_type">client_credentials</field>
            <field name="oauth2_token_url">https://auth.acme.com/oauth/token</field>
            <field name="oauth2_scope">orders stock</field>
            <!-- client ID and secret set in production -->
        </record>
    </odoo>

-----------------
Upgrade from 19.0
-----------------

The connections are migrated: the 19.0 ``type`` becomes the transport, the API credentials and the
FTP/SFTP JSON ``configuration`` (host, port, user, password, key, conflict policy, done and error
folders) become the fields above.
