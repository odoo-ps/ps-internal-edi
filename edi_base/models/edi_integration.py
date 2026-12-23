# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command, Domain
from odoo.tools import SQL, safe_eval

from .edi_synchronization import PROBE_MINUTES
from ..tools import EdiConfigurationError, EdiContent, EdiFormatError, EdiTodo, EdiTransportError, get_path, is_empty, set_path


_logger = logging.getLogger(__name__)

PLACEHOLDER_RE = re.compile(r"\{(\w*)\}")
# placeholders of the paths: of the record (one record per call), or of the records of a call
ITEM_PLACEHOLDERS = {"external_id", "id"}
BATCH_PLACEHOLDERS = {"external_ids", "ids"}
FILE_NAME_PLACEHOLDERS = {"date", "ext", "integration"}
COLLECT_SCOPES = {"in": ("fetch", "linked"), "out": ("domain", "new")}
# operations of the content (what the parser received), turned into the todo by the mapper


class EdiIntegration(models.Model):
    """What is exchanged with a remote system, in one direction: the data of one remote object.

    trigger -> synchronization -> queue manager: an integration never exchanges data in the
    transaction of its trigger. A trigger (Run Now, a scheduled action of ``cron_ids``, code calling
    ``_edi_enqueue``) only queues a synchronization (``edi.synchronization``); the queue manager (a
    cron, staying alive with the cron progress API until the queue is empty) runs them, the highest
    priority first.

    Incoming::

        raw --parser--> content --mapper--> todo --queue manager--> Odoo records

    - raw: the data received (``EdiMessage.raw``, bytes: a file, an HTTP answer)
    - content: what the parser (``_edi_parse``) makes of it, ``{external_id: {"operation": ...,
      "values": {...}}}``, operation ``write`` (create or update), ``unlink`` or ``command`` (with
      ``"command": method name``)
    - todo: what the mapper (``edi.object._edi_mapper``) makes of the content of a batch,
      ``{external_id: operation}`` with an operation (or a list of them) among
      ``(Command.CREATE, {values})``, ``(Command.UPDATE, ids, {values})``, ``(Command.UNLINK, ids)``
      and ``("method_name", ids, {arguments})``
    - the queue manager executes the todo, links the records created to their external ID, and
      hands the records over to the next integration (``next_integration_id``), if any

    A collect synchronization receives and parses the data. Without ``use_queue`` (one step), it applies
    the content itself; with it (two steps), it queues process synchronizations of
    ``queue_batch_size`` records, applied one per transaction. ``integration_batch_size`` is the limit
    of the remote system: records per call (or file), 0 for no limit.

    What fails is queued again, in the same synchronization or in a child holding the failed records,
    until ``max_attempts``, then left in error with its content and todo. Synchronizations are kept,
    and removed after ``keep_done_days`` (done) or ``keep_failed_days`` (error, partial, cancelled).

    Extension points are tagged in their docstring (see ``doc/developer_guide.rst``).
    """

    _name = "edi.integration"
    _description = "EDI Integration"
    _inherit = ["mail.thread"]
    _order = "sequence, id"

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True, tracking=True)
    sequence = fields.Integer(default=10)
    direction = fields.Selection(
        [("in", "Incoming"), ("out", "Outgoing")],
        required=True,
        default="in",
        tracking=True,
        help="Incoming: from the remote system to Odoo. Outgoing: from Odoo to the remote system.",
    )
    connection_id = fields.Many2one("edi.connection", required=True, index=True, ondelete="restrict", tracking=True)
    company_id = fields.Many2one(related="connection_id.company_id", store=True)
    object_id = fields.Many2one(
        "edi.object",
        string="Remote Object",
        index=True,
        ondelete="restrict",
        tracking=True,
        domain="[('connection_id', '=', connection_id)]",
        help="The type of data exchanged, holding the external IDs of the records.\n"
        "Incoming: required, the records received are of this remote object.\n"
        "Outgoing: optional, the remote object the records sent are linked to by default (the mapper can choose"
        " another one per record); without it, the records are sent without being linked.",
    )
    model_id = fields.Many2one(
        "ir.model",
        string="Odoo Model",
        ondelete="cascade",
        domain=[("transient", "=", False)],
        tracking=True,
        help="Outgoing: required, the records sent are of this model.\n"
        "Incoming: optional, the model written by default (an operation of the mapper can name another one, e.g."
        " a remote case received as a lead or as a partner).",
    )
    model = fields.Char(related="model_id.model", store=True)
    transport = fields.Selection(related="connection_id.transport")
    transport_file_based = fields.Boolean(related="connection_id.transport_file_based")

    # path
    path = fields.Char(
        tracking=True,
        help="Endpoint or folder, relative to the URL of the connection, e.g. customers or in/orders.\n"
        "Endpoint of a record (integration batch size 1): {external_id} and {id} (Odoo ID), e.g. customers/{external_id}.\n"
        "Endpoint of several records: {external_ids} and {ids}, comma separated, e.g."
        " customers?ids={external_ids}.\n"
        "Incoming, with these placeholders, the data of the records is fetched when they are processed:"
        " the linked records, or the ones handed over by the integration running before this one.",
    )
    http_method = fields.Selection(
        [("get", "GET"), ("post", "POST"), ("put", "PUT"), ("patch", "PATCH"), ("delete", "DELETE")],
        string="HTTP Method",
        compute="_compute_http_method",
        store=True,
        precompute=True,
        readonly=False,
    )
    file_pattern = fields.Char(help="Only the files matching this pattern are received, e.g. *.csv")
    file_name = fields.Char(
        default="{integration}_{date}.{ext}",
        help="Name of the sent files: {integration} (name of the integration), {date} (UTC date and time), {ext} (extension"
        " of the format), and with an integration batch size of 1 {external_id} and {id} (Odoo ID).",
    )
    file_watermark = fields.Datetime(
        readonly=True,
        copy=False,
        help="Date of the most recent file received, when the processed files are left in place: only the more"
        " recent ones are received.",
    )

    # format
    format = fields.Selection(
        [("json", "JSON")],
        required=True,
        default="json",
        tracking=True,
        help="The format of the data exchanged: its parser reads the data received into records (incoming), its"
        " serializer writes the records to send (outgoing). Other formats are added by modules (edi_format_csv,"
        " edi_format_xml).",
    )
    items_path = fields.Char(
        help="Dotted path of the list of records in the data, e.g. data.customers. Empty: the data is the list (or"
        " the record).",
    )
    external_id_path = fields.Char(
        string="External ID Path",
        help="Dotted path of the external ID in a record, e.g. id or Header.OrderNo. Incoming: the key of the"
        " records received, to update the record linked to it. Outgoing: the external ID found in the sent data"
        " is linked to the record.",
    )
    encoding = fields.Char(default="utf-8", required=True)
    # mapping
    mapper = fields.Selection(
        [("custom", "Custom"), ("none", "No Mapping")],
        required=True,
        default="custom",
        tracking=True,
        help="How the records are converted between the remote system and Odoo.\n"
        "Custom: by a module, in Python (edi.object._edi_mapper for its remote object, incoming;"
        " edi.integration._edi_map_out, outgoing).\n"
        "No Mapping: incoming, only hand the received records to the next integration (e.g. a list of IDs, whose"
        " records are fetched by the next integration).\n"
        "Other mappers are added by modules: Server Action (edi_mapper_server_action), Field Mapping"
        " (edi_mapper_field).",
    )
    domain = fields.Char(
        default="[]",
        help="Outgoing: the records sent by this integration.",
    )
    next_integration_id = fields.Many2one(
        "edi.integration",
        string="Then Run",
        ondelete="set null",
        tracking=True,
        domain="[('id', '!=', id)]",
        help="The records processed by this integration are queued for the next one, e.g. an integration listing"
        " the new customers, then an integration fetching each of them (customers/{external_id}), or an integration"
        " receiving delivery confirmations, then an integration sending the deliveries.",
    )

    # processing
    priority = fields.Integer(
        default=10,
        required=True,
        help="Order in which the queue manager processes the synchronizations, 0 being the highest. Run Now"
        " always uses the highest one.",
    )
    use_queue = fields.Boolean(
        tracking=True,
        help="Incoming: collect, then process (two steps): the records received are queued, in synchronizations"
        " of the queue batch size, processed one by one in the background. Otherwise, collect and process: they"
        " are applied as soon as they are received, and only the records that fail are queued, to be retried."
        " Outgoing integrations always use the queue.",
    )
    queue_batch_size = fields.Integer(
        default=100,
        required=True,
        help="Number of records of a synchronization of the queue, processed together in one transaction.",
    )
    integration_batch_size = fields.Integer(
        default=0,
        required=True,
        help="The limit of the remote system: the maximum number of records sent or fetched in one call (or"
        " file), 0 for no limit.\n"
        "1: one record per call, e.g. customers/{external_id}.",
    )
    max_attempts = fields.Integer(
        string="Maximum Attempts",
        default=3,
        required=True,
        help="Number of times a record is processed before giving up. A transient error (remote system not"
        " reachable or overloaded) does not count as an attempt.",
    )
    max_server_errors = fields.Integer(
        string="Pause After",
        default=5,
        help="Number of server errors in a row (no answer, 502, 503, 504, 429) after which the integration is paused"
        " and the administrators are notified. While paused, one synchronization is tried every hour: the first one"
        " that reaches the server resumes the integration. 0: never paused.",
    )
    server_error_count = fields.Integer(
        string="Server Errors", readonly=True, copy=False, help="Server errors in a row, reset by a success."
    )
    server_error = fields.Char(string="Last Server Error", readonly=True, copy=False)
    paused_date = fields.Datetime(
        string="Paused Since", readonly=True, copy=False, help="Paused after too many server errors in a row."
    )
    next_probe = fields.Datetime(
        string="Next Try", readonly=True, copy=False, help="When a synchronization is tried again, while paused."
    )
    retry_delay = fields.Integer(
        string="Retry Delay (minutes)",
        default=10,
        required=True,
        help="Delay before processing a failed record again, doubled at each attempt.",
    )
    store_content = fields.Selection(
        [("none", "Never"), ("errors", "On Errors"), ("all", "Always")],
        string="Store Exchanged Data",
        default="errors",
        required=True,
        help="Attach the received and sent data to the synchronizations, for troubleshooting.",
    )
    keep_done_days = fields.Integer(
        string="Keep Successful Synchronizations (days)",
        default=7,
        required=True,
        help="The synchronizations done are removed after this number of days.",
    )
    keep_failed_days = fields.Integer(
        string="Keep Failed Synchronizations (days)",
        default=60,
        required=True,
        help="The synchronizations in error, partially done or cancelled are removed after this number of days.",
    )

    # triggers
    collect_scope = fields.Selection(
        [
            ("fetch", "Received Data"),
            ("linked", "Linked Records"),
            ("domain", "All Records"),
            ("new", "Records Never Sent"),
        ],
        string="Collect",
        compute="_compute_collect_scope",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        help="What a run (scheduled or Run Now) receives or sends.\n"
        "Received Data: the data received at the path of the integration.\n"
        "Linked Records: every record linked to the remote object, to fetch its data again (incoming, with the"
        " endpoint of a record, e.g. customers/{external_id}).\n"
        "All Records: every record of the domain of the integration.\n"
        "Records Never Sent: the records of the domain without external ID.",
    )
    trigger_schedule = fields.Boolean(string="Schedule", tracking=True, help="Run with scheduled actions.")
    cron_ids = fields.One2many(
        "ir.cron",
        "edi_integration_id",
        string="Schedules",
        context={"active_test": False},
        help="Scheduled actions running the integration: each one queues a collect.",
    )
    operational = fields.Boolean(
        compute="_compute_operational",
        help="At least one trigger runs the integration: otherwise it only runs with Run Now.",
    )
    synchronization_ids = fields.One2many("edi.synchronization", "integration_id")
    synchronization_count = fields.Integer(compute="_compute_counts")
    queued_record_count = fields.Integer(compute="_compute_counts", string="Queued Records")
    failed_record_count = fields.Integer(compute="_compute_counts", string="Failed Records")

    _queue_batch_size_positive = models.Constraint(
        "CHECK (queue_batch_size > 0)", "The queue batch size must be positive."
    )
    _integration_batch_size_positive = models.Constraint(
        "CHECK (integration_batch_size >= 0)", "The integration batch size cannot be negative (0: no limit)."
    )
    _max_attempts_positive = models.Constraint("CHECK (max_attempts > 0)", "The number of attempts must be positive.")
    _retry_delay_positive = models.Constraint("CHECK (retry_delay >= 0)", "The retry delay cannot be negative.")
    _priority_positive = models.Constraint("CHECK (priority >= 0)", "The priority cannot be negative.")
    _keep_days_positive = models.Constraint(
        "CHECK (keep_done_days >= 0 AND keep_failed_days >= 0)", "The number of days to keep cannot be negative."
    )

    @api.depends("direction")
    def _compute_http_method(self):
        for integration in self:
            integration.http_method = "get" if integration.direction == "in" else "post"

    @api.depends("direction", "path")
    def _compute_collect_scope(self):
        for integration in self:
            if integration.direction == "in":
                # incoming, the path decides: a list to receive, or the endpoint of a record to fetch
                integration.collect_scope = "linked" if integration._edi_fetches_records() else "fetch"
            elif integration.collect_scope not in COLLECT_SCOPES[integration.direction]:
                integration.collect_scope = COLLECT_SCOPES[integration.direction][0]

    @api.depends("trigger_schedule", "cron_ids.active")
    def _compute_operational(self):
        for integration in self:
            integration.operational = integration.trigger_schedule and any(integration.cron_ids.mapped("active"))

    def _compute_counts(self):
        Sync = self.env["edi.synchronization"]
        groups = Sync._read_group(
            [("integration_id", "in", self.ids)], ["integration_id", "state"], ["__count", "record_count:sum"]
        )
        counts = {}
        for integration, state, count, record_count in groups:
            counts.setdefault(integration, {})[state] = (count, record_count)
        for integration in self:
            states = counts.get(integration, {})
            integration.synchronization_count = sum(count for count, _records in states.values())
            integration.queued_record_count = sum(states.get(state, (0, 0))[1] for state in ("pending", "running"))
            integration.failed_record_count = states.get("error", (0, 0))[1]

    @api.constrains("path", "file_name", "integration_batch_size", "direction", "connection_id")
    def _check_placeholders(self):
        for integration in self:
            single = integration.integration_batch_size == 1
            integration._check_template(
                "path", integration.path, ITEM_PLACEHOLDERS if single else BATCH_PLACEHOLDERS
            )
            integration._check_template(
                "file_name", integration.file_name, FILE_NAME_PLACEHOLDERS | (ITEM_PLACEHOLDERS if single else set())
            )
            if (
                integration.direction == "in"
                and integration.transport_file_based
                and PLACEHOLDER_RE.search(integration.path or "")
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %s receives files: its folder cannot hold placeholders.", integration.display_name
                    )
                )

    def _edi_fetches_records(self):
        """Incoming, whether the path is the one of records (``customers/{external_id}``): their data
        is fetched when processed, instead of being received when collected."""
        self.ensure_one()
        return self.direction == "in" and bool(PLACEHOLDER_RE.search(self.path or ""))

    def _check_template(self, field_name, template, allowed):
        unknown = {name for name in PLACEHOLDER_RE.findall(template or "") if name not in allowed}
        if unknown:
            raise ValidationError(
                self.env._(
                    "%(field)s of integration %(integration)s: unknown placeholder %(placeholders)s, the available"
                    " ones are %(allowed)s.",
                    field=self._fields[field_name].get_description(self.env)["string"],
                    integration=self.display_name,
                    placeholders=", ".join(f"{{{name}}}" for name in sorted(unknown)),
                    allowed=", ".join(f"{{{name}}}" for name in sorted(allowed)) or "-",
                )
            )

    @api.constrains("format", "direction", "items_path", "external_id_path")
    def _check_paths(self):
        for integration in self:
            if (
                integration.direction == "in"
                and integration._get_formats().get(integration.format, {}).get("records")
                and not integration.external_id_path
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %s receives records: it needs the path of their external ID, e.g. id.",
                        integration.display_name,
                    )
                )

    @api.constrains("direction", "object_id", "model_id", "connection_id")
    def _check_object_model(self):
        for integration in self:
            if integration.direction == "in" and not integration.object_id:
                raise ValidationError(
                    self.env._("The incoming integration %s needs a remote object.", integration.display_name)
                )
            if integration.direction == "out" and not integration.model_id:
                raise ValidationError(
                    self.env._("The outgoing integration %s needs an Odoo model.", integration.display_name)
                )
            if integration.object_id and integration.object_id.connection_id != integration.connection_id:
                raise ValidationError(
                    self.env._(
                        "The remote object of integration %s must belong to its connection.", integration.display_name
                    )
                )

    @api.constrains("mapper", "direction", "next_integration_id")
    def _check_mapper(self):
        for integration in self:
            if integration.mapper == "none" and (integration.direction != "in" or not integration.next_integration_id):
                raise ValidationError(
                    self.env._(
                        "Integration %s has no mapping: it must be an incoming integration handing its records to a"
                        " next one.",
                        integration.display_name,
                    )
                )

    @api.constrains("domain", "model_id")
    def _check_domain(self):
        for integration in self.filtered("model"):
            try:
                integration.env[integration.model]._search(integration._get_domain())
            except Exception as e:  # noqa: BLE001 - any error makes the domain invalid
                raise ValidationError(
                    self.env._(
                        "The domain of integration %(integration)s is invalid: %(error)s",
                        integration=integration.display_name,
                        error=e,
                    )
                ) from e

    @api.constrains("next_integration_id", "object_id")
    def _check_next_integration(self):
        if self._has_cycle("next_integration_id"):
            raise ValidationError(self.env._("Integrations cannot run each other in a loop."))
        for integration in self.filtered("next_integration_id"):
            next_integration = integration.next_integration_id
            if next_integration.direction == "in" and (
                not integration.object_id
                or next_integration.object_id != integration.object_id
                or not next_integration._edi_fetches_records()
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %(integration)s hands external IDs to the incoming integration %(next)s: it must"
                        " fetch the records of the same remote object, with the endpoint of a record (e.g."
                        " customers/{external_id}).",
                        integration=integration.display_name,
                        next=next_integration.display_name,
                    )
                )
            if (
                next_integration.direction == "out"
                and integration.model
                and next_integration.model != integration.model
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %(integration)s hands its records to the outgoing integration %(next)s: they must"
                        " be of the same model.",
                        integration=integration.display_name,
                        next=next_integration.display_name,
                    )
                )

    @api.constrains("collect_scope", "direction", "path", "object_id")
    def _check_collect_scope(self):
        scopes = dict(self._fields["collect_scope"]._description_selection(self.env))
        for integration in self:
            if integration.collect_scope == "new" and not integration.object_id:
                raise ValidationError(
                    self.env._(
                        "Integration %s collects the records never sent: it needs a remote object, holding the links"
                        " of the records sent.",
                        integration.display_name,
                    )
                )
            if integration.collect_scope not in COLLECT_SCOPES[integration.direction]:
                raise ValidationError(
                    self.env._(
                        "Integration %(integration)s cannot collect %(scope)s, it is not available in this direction.",
                        integration=integration.display_name,
                        scope=scopes[integration.collect_scope],
                    )
                )
            if (
                integration.direction == "in"
                and (integration.collect_scope == "linked") != integration._edi_fetches_records()
            ):
                raise ValidationError(
                    self.env._(
                        "Integration %s collects the linked records only with the endpoint of a record, e.g."
                        " customers/{external_id}.",
                        integration.display_name,
                    )
                )

    @api.onchange("object_id")
    def _onchange_object_id(self):
        if self.object_id and not self.connection_id:
            self.connection_id = self.object_id.connection_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("direction", "in") == "in":
                vals.pop("collect_scope", None)  # incoming, given by the path (e.g. when copied)
        return super().create(vals_list)

    def write(self, vals):
        for field_name in ("object_id", "model_id"):
            if field_name in vals and any(
                integration.synchronization_ids and integration[field_name].id != vals[field_name]
                for integration in self
            ):
                raise UserError(
                    self.env._(
                        "The remote object and the model of an integration cannot be changed once it has"
                        " synchronizations."
                    )
                )
        result = super().write(vals)
        if "name" in vals:
            for integration in self:
                integration.cron_ids.name = integration._edi_cron_name()
        return result

    def _edi_archive(self, synchronizations):
        """Archive synchronizations of the integration before they are removed by the vacuum. Nothing by default;
        ``edi_archiving`` stores them in the Documents app. Raise to keep them (archived next time).

        :edi-hook: framework
        :param edi.synchronization synchronizations: the synchronizations about to be removed
        """

    def _edi_cron_name(self):
        self.ensure_one()
        return self.env._("EDI: %s", self.name)

    # ------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------

    def action_run(self):
        """Queue a collect of the integrations, with the highest priority, and wake the queue manager up."""
        for integration in self:
            integration._edi_request_collect("manual", priority=0)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "message": self.env._("The integration runs in a moment, see its synchronizations."),
            },
        }

    def action_open_queue(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("edi_base.queue_act_window")
        action["domain"] = [("integration_id", "=", self.id), ("state", "in", ("pending", "running", "waiting"))]
        return action

    def action_open_failed(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("edi_base.failed_act_window")
        action["domain"] = [("integration_id", "=", self.id), ("state", "=", "error")]
        return action

    def action_open_synchronizations(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("edi_base.synchronizations_act_window")
        action["domain"] = [("integration_id", "=", self.id)]
        return action

    # ------------------------------------------------------------
    # Triggers and queue manager
    # ------------------------------------------------------------

    def _edi_cron_trigger(self):
        """Run by the scheduled actions of the integration (``cron_ids``): queue a collect, with the options of
        the scheduled action. Nothing is exchanged in the transaction of the scheduled action."""
        self.ensure_one()
        cron = self.env["ir.cron"].browse(self.env.context.get("cron_id"))
        self._edi_request_collect("schedule", options=cron.trigger_options if cron.edi_integration_id == self else None)

    def _edi_request_collect(self, trigger, options=None, priority=None):
        """Queue a collect of the integration, unless one is already waiting (its priority is then raised if
        needed), and wake the queue manager up.

        :param str trigger: what asks for it, see ``edi.synchronization.trigger``
        :param dict options: the trigger options, given to the synchronizations
        :param int priority: the priority of the synchronization, the one of the integration by default
        :return: the collect synchronization
        """
        self.ensure_one()
        priority = self.priority if priority is None else priority
        Sync = self.env["edi.synchronization"]
        sync = Sync.search(
            [("integration_id", "=", self.id), ("step", "=", "collect"), ("state", "=", "pending")], limit=1
        )
        if sync:
            if priority < sync.priority:
                sync.priority = priority
        else:
            sync = Sync.create(
                {
                    "integration_id": self.id,
                    "step": "collect",
                    "mode": self._edi_mode(),
                    "trigger": trigger,
                    "trigger_options": options or None,
                    "priority": priority,
                }
            )
        self._edi_wake_up()
        return sync

    def _edi_mode(self):
        self.ensure_one()
        return "two_steps" if self.use_queue or self.direction == "out" else "one_step"

    @api.model
    def _cron_manage_queue(self):
        """Run the synchronizations of the queue one by one, the highest priority first, until there is nothing
        left to do or the time of the cron is over (cron progress API: the cron runs again right away if work
        remains)."""
        Cron = self.env["ir.cron"]
        Sync = self.env["edi.synchronization"]
        Sync._edi_recover_running()
        while sync := Sync._edi_take_next():
            sync.integration_id._edi_run(sync)
            if not Cron._commit_progress(1, remaining=Sync.search_count(Sync._get_due_domain())):
                break
        self._edi_wake_up(later=True)

    @api.model
    def _edi_wake_up(self, later=False):
        """Wake the queue manager up: now, or (``later``) when the next retry, or the next try of a paused integration,
        is due.

        Now: called each time something is queued, without checking whether the queue manager is already
        running (one trigger row is cheaper than a query). Not needed from the queue manager itself, which
        goes on until the queue is empty.
        """
        cron = self.env.ref("edi_base.ir_cron_edi_queue_manager", raise_if_not_found=False)
        if not cron:
            return
        if not later:
            if self.env.context.get("cron_id") != cron.id:
                cron._trigger()
            return
        next_sync = self.env["edi.synchronization"].search(
            [("state", "=", "pending"), ("next_attempt", "!=", False)], order="next_attempt", limit=1
        )
        # the next try of the paused integrations that have something to do
        paused = self.env["edi.synchronization"].search(
            [("state", "=", "pending"), ("integration_id.paused_date", "!=", False)]
        ).integration_id
        moments = [moment for moment in [next_sync.next_attempt, *paused.mapped("next_probe")] if moment]
        if moments:
            cron._trigger(at=min(moments))

    def _edi_run(self, sync):
        """Run a synchronization taken from the queue, in one transaction (a collect commits each received
        message, when run by the queue manager)."""
        self.ensure_one()
        if sync.step == "collect":
            if self.direction == "in":
                self._edi_collect(sync)
            else:
                self._edi_collect_records(sync)
        elif self.direction == "in":
            self._edi_apply(sync, EdiContent(sync.content or {}), message_name=sync.message_name)
        else:
            self._edi_send_records(sync)
        sync._edi_finish()

    # ------------------------------------------------------------
    # Collect
    # ------------------------------------------------------------

    def _edi_collect(self, sync):
        """Receive the data of the integration (``collect_scope``), parse it, then apply it (one step) or queue
        it in process synchronizations (two steps). A collect that cannot receive is queued again."""
        self.ensure_one()
        try:
            if self.collect_scope == "fetch":
                # not in a savepoint: the received data is committed message by message
                self._edi_collect_fetch(sync)
            else:
                with self.env.cr.savepoint():
                    self._edi_receive_content(sync, self._edi_linked_content())
        except Exception as e:  # noqa: BLE001 - the synchronization of an integration must not stop the others
            _logger.info("Collect of integration %s failed", self.display_name, exc_info=True)
            sync._log("error", self.env._("Collect failed: %s", e), details=getattr(e, "raw", None))
            if isinstance(e, EdiTransportError) and e.transient:
                self._edi_server_failed(e)
                sync._edi_requeue(sync.attempts, str(e), delay=self._edi_server_delay())
            else:
                attempts = sync.attempts + 1
                final = attempts >= self.max_attempts or _is_critical(e)
                sync._edi_requeue(attempts, str(e), final=final, delay=self._edi_retry_delay(attempts))

    def _edi_collect_fetch(self, sync):
        """Receive the messages of the path, each one parsed and handled in a savepoint, then acknowledged."""
        self._edi_collect_messages(sync)
        # the server answered
        self._edi_server_ok()

    def _edi_collect_messages(self, sync):
        connection = self.connection_id
        keep_files = self.transport_file_based and connection.file_processed_action == "keep"
        with connection._edi_connect() as session:
            messages = connection._edi_receive(
                session,
                self.path or "",
                method=self.http_method or "get",
                pattern=self.file_pattern or None,
                modified_after=self.file_watermark.replace(tzinfo=UTC) if keep_files and self.file_watermark else None,
            )
            for message in messages:
                try:
                    with self.env.cr.savepoint():
                        self._edi_receive_content(sync, self._edi_parse(message.raw), message_name=message.name)
                        # in the savepoint: if the message cannot be acknowledged, it is received again later
                        connection._edi_acknowledge(session, message, success=True)
                except EdiFormatError as e:
                    sync._log("error", self.env._("%(name)s cannot be read: %(error)s", name=message.name, error=e))
                    sync._attach(message.name, message.raw, error=True)
                    try:
                        connection._edi_acknowledge(session, message, success=False)
                    except EdiTransportError as ack_error:
                        # left in place: received (and refused) again next time
                        sync._log("error", self.env._("%(name)s: %(error)s", name=message.name, error=ack_error))
                    self._edi_commit()
                    continue
                except EdiTransportError as e:
                    # cannot be acknowledged (e.g. moved): left in place and its records dropped, so that it is
                    # received again next time; the next messages are received
                    sync._log("error", self.env._("%(name)s: %(error)s", name=message.name, error=e))
                    continue
                sync._attach(message.name, message.raw)
                if keep_files and (modified := message.meta.get("modify")):
                    modified = modified.astimezone(UTC).replace(tzinfo=None)
                    self.file_watermark = max(self.file_watermark or modified, modified)
                # the message is acknowledged (moved, ...): keep its records, whatever happens next
                self._edi_commit()

    def _edi_receive_content(self, sync, content, message_name=None):
        """Received content: applied now (one step), or queued in process synchronizations (two steps)."""
        sync.item_count += len(content)
        if sync.mode == "two_steps":
            sync._edi_spawn(content=content, message_name=message_name)
        else:
            self._edi_apply(sync, content, message_name=message_name)

    def _edi_linked_content(self):
        """Content of every record of the model linked to the remote object, to fetch its data again, except the
        ones already waiting in the queue."""
        domain = [("object_id", "=", self.object_id.id)]
        if self.model:
            domain.append(("model", "=", self.model))
        links = self.env["edi.link"].search_fetch(domain, ["external_id"], order="id")
        pending = self.env["edi.synchronization"]._edi_pending_keys(self)
        return EdiContent.from_external_ids(key for key in links.mapped("external_id") if key not in pending)

    def _edi_enqueue_external_ids(self, external_ids):
        """Queue remote records for the integration (incoming, with the endpoint of a record), to fetch their
        data, except the ones already waiting.

        :param list[str] external_ids: the external IDs of the records
        :return: the number of records queued
        """
        self.ensure_one()
        pending = self.env["edi.synchronization"]._edi_pending_keys(self)
        content = EdiContent.from_external_ids(
            external_id for external_id in external_ids if external_id not in pending
        )
        self._edi_queue(content=content)
        return len(content)

    def _edi_collect_records(self, sync):
        """Outgoing collect: queue the records to send, all the records of the domain, or (``new``) the ones never
        sent, except the ones already waiting."""
        self.ensure_one()
        domain = self._get_domain()
        if self.collect_scope == "new":
            links = self.env["edi.link"]._search([("object_id", "=", self.object_id.id), ("model", "=", self.model)])
            domain &= Domain("id", "not in", links.subselect(SQL.identifier("edi_link", "res_id")))
        pending = self.env["edi.synchronization"]._edi_pending_keys(self)
        res_ids = [
            record_id for record_id in self.env[self.model].search(domain, order="id").ids if record_id not in pending
        ]
        sync.item_count = len(res_ids)
        sync._edi_spawn(res_ids=res_ids)

    def _edi_enqueue(self, records):
        """Queue ``records`` to be sent by the integration (outgoing), except the ones already waiting, and wake the
        queue manager up. To send records from code, e.g. from a button of a business document.

        Records queued a few at a time (e.g. on change) fill the last synchronization waiting, up to the batch
        size.

        :return: the number of records queued
        """
        self.ensure_one()
        pending = self.env["edi.synchronization"]._edi_pending_keys(self)
        new = [record_id for record_id in dict.fromkeys(records.ids) if record_id not in pending]
        if not new:
            return 0
        open_sync = (
            self.env["edi.synchronization"]
            .search(
                [
                    ("integration_id", "=", self.id),
                    ("state", "=", "pending"),
                    ("step", "=", "process"),
                    ("attempts", "=", 0),
                    ("parent_id", "=", False),
                    ("record_count", "<", self.queue_batch_size),
                ],
                order="id desc",
                limit=1,
            )
            .try_lock_for_update()
        )
        rest = new
        if open_sync:
            room = self.queue_batch_size - open_sync.record_count
            open_sync.res_ids = (open_sync.res_ids or []) + new[:room]
            rest = new[room:]
        self._edi_queue(res_ids=rest)
        self._edi_wake_up()
        return len(new)

    def _edi_queue(self, content=None, res_ids=None):
        """Queue process synchronizations without parent (records queued by code or another integration), in
        batches of the queue batch size."""
        self.ensure_one()
        if not content and not res_ids:
            return self.env["edi.synchronization"]
        size = self.queue_batch_size
        if content:
            batches = [{"content": batch} for batch in EdiContent(content).batches(size)]
        else:
            batches = [{"res_ids": res_ids[start : start + size]} for start in range(0, len(res_ids), size)]
        syncs = self.env["edi.synchronization"].create(
            [
                {
                    "integration_id": self.id,
                    "step": "process",
                    "mode": self._edi_mode(),
                    "trigger": "code",
                    "priority": self.priority,
                    **batch,
                }
                for batch in batches
            ]
        )
        self._edi_wake_up()
        return syncs

    def _get_domain(self):
        self.ensure_one()
        return Domain(safe_eval.safe_eval(self.domain or "[]", {"context": self.env.context, "uid": self.env.uid}))

    # ------------------------------------------------------------
    # Process
    # ------------------------------------------------------------

    def _edi_apply(self, sync, content, message_name=None):
        """Apply received content to Odoo: fetch the data of the records (endpoint of a record), map, execute
        the todo. What fails is queued again (``_edi_settle``).

        :param edi.synchronization sync: a process synchronization, or a collect in one step
        :param EdiContent content: the records to apply
        """
        self.ensure_one()
        source = content
        failed, postponed, postpone_error = {}, {}, None
        todo = {}
        done = {}
        try:
            with self.env.cr.savepoint():
                if self._edi_fetches_records():
                    content, failed, postponed, postpone_error = self._edi_fetch(content, sync)
                if content:
                    try:
                        with self.env.cr.savepoint():
                            # the mapper gets the trigger options in its context (edi_trigger_options)
                            integration = self.with_context(edi_trigger_options=sync.trigger_options or {})
                            todo = integration._edi_check_todo(
                                integration.object_id._edi_mapper(integration, content), content
                            )
                    except Exception as e:  # noqa: BLE001 - the mapper failed for the whole batch
                        _logger.info("Mapping of a batch of integration %s failed", self.display_name, exc_info=True)
                        failed |= dict.fromkeys(content, e)
                        content = {}
                    done, failed_operations = self._edi_execute(todo, content)
                    failed |= failed_operations
                self._edi_hand_over(done)
        except EdiTransportError as e:
            # the remote system cannot be reached (connection, authentication): the records are not at fault
            if e.transient:
                done, failed, postponed, postpone_error = {}, {}, source, e
            else:
                done, failed, postponed, postpone_error = {}, dict.fromkeys(source, e), {}, None
        except Exception as e:  # noqa: BLE001 - unexpected: the batch is rolled back, the queue manager goes on
            _logger.info("Processing of a batch of integration %s failed", self.display_name, exc_info=True)
            done, failed, postponed, postpone_error = {}, dict.fromkeys(source, e), {}, None
        self._edi_settle(
            sync,
            done,
            failed,
            postponed,
            postpone_error,
            content=source,
            todo=todo,
            message_name=message_name,
        )

    def _edi_check_todo(self, todo, content):
        if not isinstance(todo, dict) or not set(todo) <= set(content):
            raise EdiConfigurationError(
                self.env._(
                    "The mapper of integration %s must return a dict of operations, keyed by the external IDs of the content.",
                    self.display_name,
                )
            )
        return EdiTodo(todo)

    def _edi_execute(self, todo, content):
        """Execute the operations of the todo, each record in a savepoint (the records created together when
        possible), and link the records created or updated to their external ID.

        An operation names its model as first element (``("crm.lead", Command.CREATE, {values})``), or uses
        the model of the integration.

        :return: ``({external_id: record or False}, {external_id: error})``: the records done (also the ones of
            the content with nothing to do), and the failed ones
        """
        todo = EdiTodo(todo)
        linked = self.object_id._get_records(list(content))
        done = {key: linked.get(key, False) for key in content if key not in todo}
        failed = {}
        operations = {}
        for key in todo:
            if error := todo.error(key):
                failed[key] = error
                continue
            try:
                operations[key] = [self._edi_operation_model(operation) for operation in todo.operations(key)]
            except Exception as e:  # noqa: BLE001 - a wrong operation fails its record only
                failed[key] = e
        creates = {}
        for key, ops in operations.items():
            if len(ops) == 1 and ops[0][1][0] == Command.CREATE:
                creates.setdefault(ops[0][0]._name, {})[key] = ops[0][1][1]
        created = set()
        for model, values in creates.items():
            try:
                with self.env.cr.savepoint():
                    records = self.env[model].create(list(values.values()))
                    self._edi_link_executed(list(zip(values, records, strict=True)), content)
                done |= dict(zip(values, records, strict=True))
                created |= set(values)
            except Exception:  # noqa: BLE001 - created again one by one below, to isolate the failing ones
                _logger.info("Creation of a batch of %s failed, retried one by one", model, exc_info=True)
        for key, ops in operations.items():
            if key in created:
                continue
            try:
                with self.env.cr.savepoint():
                    record = False
                    written = []
                    for Model, operation in ops:
                        if result := self._edi_execute_operation(Model, operation):
                            record = result
                            written.append((key, result))
                    self._edi_link_executed(written, content)
                done[key] = record or linked.get(key, False)
            except Exception as e:  # noqa: BLE001 - a failing record must not fail the others
                failed[key] = e
        return done, failed

    def _edi_operation_model(self, operation):
        """The model of an operation of a todo, and the operation without it.

        :return: ``(model, operation)``
        :raise UserError: if the operation names no model and the integration has none
        """
        if isinstance(operation[0], str) and "." in operation[0] and operation[0] in self.env:
            return self.env[operation[0]], tuple(operation[1:])
        if not self.model:
            raise EdiConfigurationError(
                self.env._(
                    "The operation %(operation)s names no model, and integration %(integration)s has no default model.",
                    operation=operation[0],
                    integration=self.display_name,
                )
            )
        return self.env[self.model], tuple(operation)

    def _edi_execute_operation(self, Model, operation):
        """Execute one operation of a todo, on records of ``Model``.

        :return: the record created or updated, if it is one record (linked to the external ID)
        """
        command = operation[0]
        if command == Command.CREATE:
            return Model.create(operation[1])
        records = Model.browse(operation[1]).exists()
        if missing := set(Model.browse(operation[1])._ids) - set(records._ids):
            raise UserError(self.env._("Records %s do not exist anymore.", sorted(missing)))
        if command == Command.UPDATE:
            records.write(operation[2])
            return records if len(records) == 1 else Model
        if command in (Command.UNLINK, Command.DELETE):
            records.unlink()
            return Model
        if isinstance(command, str) and not command.startswith("_"):
            # a method: its arguments are keyword arguments, and it does not link the records
            getattr(records, command)(**(operation[2] if len(operation) > 2 else {}))
            return Model
        raise EdiConfigurationError(self.env._("%s is not an operation (or a public method) of a todo.", command))

    def _edi_fetch(self, content, sync):
        """Fetch the data of the records of the content, from the endpoint of a record (integration batch size 1) or
        of several records (up to ``integration_batch_size`` per call).

        :return: ``(content, failed, postponed, error)``: the content fetched, ``{external_id: error}``, the
            content not fetched because of a transient error, and that error
        """
        connection = self.connection_id
        fetched, failed = EdiContent(), {}
        keys = list(content)
        size = self.integration_batch_size or len(keys)
        with connection._edi_connect() as session:

            def fetch(chunk):
                path = self._edi_render(self.path, [{"external_id": key} for key in chunk])
                [message] = connection._edi_receive(session, path, method=self.http_method or "get")
                sync._attach(path, message.raw)
                received = self._edi_parse(message.raw)
                if self.integration_batch_size == 1 and len(received) != 1:
                    raise EdiFormatError(self.env._("Expected one record, got %s.", len(received)), message.raw)
                return received

            for start in range(0, len(keys), size):
                chunk = keys[start : start + size]
                try:
                    results, refused = self._edi_call_by_halves(chunk, fetch)
                except EdiTransportError as e:
                    # transient: the next ones are not fetched either
                    return fetched, failed, {key: content[key] for key in keys[start:]}, e
                except (EdiFormatError, UserError) as e:
                    failed |= dict.fromkeys(chunk, e)
                    continue
                failed |= dict(refused)
                for part, received in results:
                    if self.integration_batch_size == 1:
                        received = {part[0]: next(iter(received.values()))}
                    for key in part:
                        if key in received:
                            fetched[key] = received[key]
                        else:
                            failed[key] = UserError(self.env._("No data received for %s.", key))
        return fetched, failed, {}, None

    def _edi_call_by_halves(self, keys, call):
        """Call ``call(keys)``; when the remote system refuses it as a whole, call it again by halves, down to
        single records, to isolate the faulty ones.

        :return: ``(results, refused)``: ``[(keys, result)]`` of the calls accepted, ``[(key, error)]``
        :raise EdiTransportError: on a transient error (the remote system is not reachable)
        """
        try:
            return [(keys, call(keys))], []
        except EdiTransportError as e:
            if e.transient:
                raise
            if len(keys) == 1:
                return [], [(keys[0], e)]
        middle = len(keys) // 2
        first_results, first_refused = self._edi_call_by_halves(keys[:middle], call)
        last_results, last_refused = self._edi_call_by_halves(keys[middle:], call)
        return first_results + last_results, first_refused + last_refused

    def _edi_hand_over(self, done):
        """Queue the records processed by the integration for the next integration, if any.

        :param dict done: ``{external_id: record}`` (incoming), or ``{record id: record}`` (outgoing)
        """
        next_integration = self.next_integration_id
        if not next_integration or not done:
            return
        records = [record for record in done.values() if record]
        if next_integration.direction == "out":
            ids = [record.id for record in records if record._name == next_integration.model]
            next_records = self.env[next_integration.model].browse(ids).exists()
            next_integration._edi_enqueue(next_records.filtered_domain(next_integration._get_domain()))
        elif self.direction == "out":
            # sent records: their external IDs are the ones of their links
            sent = self.env[self.model].browse(record.id for record in records)
            next_integration._edi_enqueue_external_ids(list(self.object_id._get_external_ids(sent).values()))
        else:
            next_integration._edi_enqueue_external_ids(list(done))

    # ------------------------------------------------------------
    # Server errors (circuit breaker)
    # ------------------------------------------------------------

    def _edi_server_failed(self, error):
        """A server error (transient: no answer, 502, 503, 504, 429): counted, and the integration is paused after
        ``max_server_errors`` in a row, the administrators being notified. While paused, the next try is in an
        hour."""
        self.ensure_one()
        now = fields.Datetime.now()
        vals = {"server_error_count": self.server_error_count + 1, "server_error": str(error)[:500]}
        if self.paused_date:
            vals["next_probe"] = now + timedelta(minutes=PROBE_MINUTES)
        elif self.max_server_errors and vals["server_error_count"] >= self.max_server_errors:
            vals |= {"paused_date": now, "next_probe": now + timedelta(minutes=PROBE_MINUTES)}
        self.sudo().write(vals)
        if "paused_date" in vals:
            _logger.warning("Integration %s paused after %s server errors", self.display_name, self.server_error_count)
            admins = self.env.ref("base.group_system").all_user_ids.filtered(lambda user: user.active and not user.share)
            self.sudo().message_post(
                body=self.env._(
                    "Paused after %(count)s server errors in a row, the last one: %(error)s. A synchronization is"
                    " tried every hour, the first one that reaches the server resumes the integration; or click"
                    " Resume once the server is back.",
                    count=self.server_error_count,
                    error=self.server_error,
                ),
                partner_ids=admins.partner_id.ids,
                subtype_xmlid="mail.mt_comment",
            )

    def _edi_server_ok(self):
        """The server answered: the count of server errors is reset, and a paused integration resumes."""
        self.ensure_one()
        if not self.server_error_count and not self.paused_date:
            return
        paused = self.paused_date
        self.sudo().write({"server_error_count": 0, "paused_date": False, "next_probe": False})
        if paused:
            self.sudo().message_post(body=self.env._("Resumed: the server answers again."))
            self._edi_wake_up()

    def _edi_server_delay(self):
        """Minutes before trying again after a server error: the retry delay, doubled at each server error in a
        row, an hour at most."""
        return min(max(self.retry_delay, 1) * 2 ** max(self.server_error_count - 1, 0), PROBE_MINUTES)

    def action_resume(self):
        """Resume paused integrations right away (the server is back)."""
        paused = self.filtered("paused_date")
        paused.write({"server_error_count": 0, "paused_date": False, "next_probe": False})
        for integration in paused:
            integration.message_post(body=self.env._("Resumed by %s.", self.env.user.name))
        self._edi_wake_up()

    def _edi_retry_delay(self, attempts):
        """Minutes before the next attempt: the retry delay, doubled at each attempt."""
        return self.retry_delay * 2 ** max(attempts - 1, 0)

    def _edi_settle(self, sync, done, failed, postponed, postpone_error, content=None, todo=None, message_name=None):
        """Record the outcome of a step and queue again what has to be.

        - failed records: retried until the maximum number of attempts, then in error with their content and
          todo; the synchronization itself when nothing of it succeeded (a process), otherwise a child holding
          them (never a new receive: a collect in one step that received its data but failed to apply it is
          retried as a process). Critical errors (``EdiConfigurationError``, access refused by the remote
          system) are in error right away: retrying cannot help.
        - postponed records (transient error): queued again the same way, without counting an attempt.

        :param dict done: ``{key: record id}``, key = external ID (incoming) or record ID (outgoing)
        :param dict failed: ``{key: exception}``
        :param postponed: the keys not processed because of ``postpone_error``
        :param EdiContent content: incoming, the records of the step
        """
        sync.done_count += len(done)
        sync.failed_count += len(failed)
        itself = sync.step == "process" and not done

        def records(keys):
            if content is not None:
                return {"content": EdiContent(content).subset(keys)}
            return {"res_ids": list(keys)}

        attempts = sync.attempts + 1
        exhausted = attempts >= self.max_attempts
        # the critical errors (configuration, access refused) are given up right away, the others retried
        groups = [
            (keys, final)
            for keys, final in (
                ([key for key, error in failed.items() if exhausted or _is_critical(error)], True),
                ([key for key, error in failed.items() if not (exhausted or _is_critical(error))], False),
            )
            if keys
        ]
        for keys, final in groups:
            errors = {key: str(failed[key]) or type(failed[key]).__name__ for key in keys}
            answers = [raw for key in keys if (raw := getattr(failed[key], "raw", None))]
            sync._log_failed(errors, answers=answers, final=final)
            failed_todo = {key: todo[key] for key in keys if todo and key in todo and not EdiTodo(todo).error(key)}
            summary = _summary(errors.values())
            if itself and not postponed and len(groups) == 1:
                sync._edi_requeue(
                    attempts, summary, final=final, delay=self._edi_retry_delay(attempts), todo=failed_todo
                )
            elif final:
                sync._edi_spawn(
                    **records(keys),
                    state="error",
                    attempts=attempts,
                    error=summary,
                    todo=failed_todo or None,
                    end_date=fields.Datetime.now(),
                    message_name=message_name,
                )
            else:
                sync._edi_spawn(
                    **records(keys),
                    attempts=attempts,
                    error=summary,
                    next_attempt=fields.Datetime.now() + timedelta(minutes=self._edi_retry_delay(attempts)),
                    message_name=message_name,
                )
        if postpone_error:
            self._edi_server_failed(postpone_error)
        else:
            self._edi_server_ok()
        if postponed:
            sync._log(
                "warning",
                self.env._("%(count)s records postponed: %(error)s", count=len(postponed), error=postpone_error),
                details=getattr(postpone_error, "raw", None),
            )
            if itself and not failed:
                sync._edi_requeue(sync.attempts, str(postpone_error), delay=self._edi_server_delay())
            else:
                sync._edi_spawn(
                    **records(postponed),
                    attempts=sync.attempts if sync.step == "process" else 0,
                    error=str(postpone_error),
                    next_attempt=fields.Datetime.now() + timedelta(minutes=self._edi_server_delay()),
                    message_name=message_name,
                )

    def _edi_send_records(self, sync):
        """Send the records of a process synchronization (outgoing): map, serialize, send
        ``integration_batch_size`` records per call. A call refused as a whole is made again by halves. What
        fails is queued again (``_edi_settle``)."""
        res_ids = sync.res_ids or []
        Model = self.env[self.model]
        existing = Model.browse(res_ids).exists()
        if len(existing) < len(res_ids):
            sync._log(
                "info",
                self.env._("%s records do not exist anymore, they are not sent.", len(res_ids) - len(existing)),
            )
        res_ids = [res_id for res_id in res_ids if res_id in existing._ids]
        done, failed, postponed, postpone_error = [], {}, [], None
        try:
            with self.env.cr.savepoint():
                done, failed, postponed, postpone_error = self._edi_send_existing(res_ids, sync)
                self._edi_hand_over({res_id: Model.browse(res_id) for res_id in done})
        except EdiTransportError as e:
            # the remote system cannot be reached (connection, authentication): the records are not at fault
            if e.transient:
                done, failed, postponed, postpone_error = [], {}, res_ids, e
            else:
                done, failed, postponed, postpone_error = [], dict.fromkeys(res_ids, e), [], None
        except Exception as e:  # noqa: BLE001 - the batch is rolled back, the queue manager goes on
            _logger.info("Processing of a batch of integration %s failed", self.display_name, exc_info=True)
            done, failed, postponed, postpone_error = [], dict.fromkeys(res_ids, e), [], None
        self._edi_settle(sync, {res_id: Model.browse(res_id) for res_id in done}, failed, postponed, postpone_error)

    def _edi_send_existing(self, res_ids, sync):
        """:return: ``(done, failed, postponed, error)``: record IDs, ``{record id: error}``, record IDs, error"""
        if not res_ids:
            return [], {}, [], None
        mapped, failed = self._edi_map_out_records(res_ids)
        # the external IDs of the records, in the remote object chosen by the mapper (for the paths)
        external_ids = {}
        Model = self.env[self.model]
        for edi_object in {record_object for _res_id, _data, record_object in mapped if record_object}:
            records = Model.browse(res_id for res_id, _data, record_object in mapped if record_object == edi_object)
            external_ids |= edi_object._get_external_ids(records)
        size = self.integration_batch_size or len(mapped) or 1
        done = []
        with self.connection_id._edi_connect() as session:
            for start in range(0, len(mapped), size):
                chunk = mapped[start : start + size]
                try:
                    results, refused = self._edi_call_by_halves(
                        chunk, lambda part: self._edi_send(session, sync, part, external_ids)
                    )
                except EdiTransportError as e:
                    # transient: the next ones are not sent either
                    return done, failed, [res_id for res_id, _data, _object in mapped[start:]], e
                except (EdiFormatError, UserError) as e:
                    failed |= {res_id: e for res_id, _data, _object in chunk}
                    continue
                failed |= {res_id: error for (res_id, _data, _object), error in refused}
                for part, _result in results:
                    for res_id, data, edi_object in part:
                        self._edi_sent(res_id, data, edi_object, sync)
                        done.append(res_id)
        return done, failed, [], None

    def _edi_map_out_records(self, res_ids):
        """Convert the records of a batch, one by one if the batch fails, to isolate the failing ones.

        :return: ``([(record id, data, remote object)], {record id: error})``
        """
        Model = self.env[self.model]
        try:
            with self.env.cr.savepoint():
                mapped = self._edi_map_out(Model.browse(res_ids))
            return [(res_id, *self._edi_sent_object(item)) for res_id, item in zip(res_ids, mapped, strict=True)], {}
        except Exception:  # noqa: BLE001 - retried record by record below
            _logger.info(
                "Mapping of a batch of integration %s failed, retried record by record",
                self.display_name,
                exc_info=True,
            )
        mapped, failed = [], {}
        for res_id in res_ids:
            try:
                with self.env.cr.savepoint():
                    [item] = self._edi_map_out(Model.browse(res_id))
                    mapped.append((res_id, *self._edi_sent_object(item)))
            except Exception as e:  # noqa: BLE001 - a failing record must not fail the others
                failed[res_id] = e
        return mapped, failed

    def _edi_sent_object(self, item):
        """The data of a record mapped by ``_edi_map_out``, and its remote object: the one chosen by the mapper
        (``(data, remote object or its name)``), or the one of the integration (``data``).

        :return: ``(data, edi.object)``
        """
        if isinstance(item, dict):
            return item, self.object_id
        data, edi_object = item
        if isinstance(edi_object, str):
            name = edi_object
            edi_object = self.env["edi.object"].search(
                [("connection_id", "=", self.connection_id.id), ("name", "=", name)], limit=1
            )
            if not edi_object:
                raise UserError(self.env._("No remote object %s on connection %s.", name, self.connection_id.name))
        return data, edi_object

    def _edi_send(self, session, sync, part, external_ids):
        """Send records in one call (or file).

        :param list[tuple[int, dict, edi.object]] part: the records, their data and their remote object
        """
        records = [{"res_id": res_id} for res_id, _data, _object in part]
        raw = self._edi_serialize([data for _res_id, data, _object in part], single=self.integration_batch_size == 1)
        path = self._edi_render(self.path or "", records, external_ids)
        name = None
        if self.transport_file_based:
            name = self._edi_render(
                self.file_name or "{integration}_{date}.{ext}", records, external_ids, file_name=True
            )
        try:
            self.connection_id._edi_send(
                session,
                path,
                raw,
                name=name,
                method=self.http_method or "post",
                content_type=self._get_formats()[self.format]["content_type"],
            )
        except EdiTransportError:
            sync._attach(name or path, raw, error=True)
            raise
        sync._attach(name or path, raw)

    def _edi_sent(self, res_id, data, edi_object, sync):
        """Link a sent record to the external ID found in the data sent, if any, in its remote object."""
        external_id = get_path(data, self.external_id_path) if self.external_id_path else None
        if not edi_object or is_empty(external_id):
            return
        try:
            with self.env.cr.savepoint():
                edi_object._link([(self.env[self.model].browse(res_id), external_id)])
        except ValidationError as e:
            # sent anyway: it cannot be undone
            sync._log("warning", str(e))

    def _edi_render(self, template, records, external_ids=None, file_name=False):
        """Fill the placeholders of a path or file name with the values of the records of a call.

        :param list[dict] records: ``{"external_id": ..., "res_id": ...}`` of the records of the call
        :param dict external_ids: ``{record id: external_id}``, for the records without external ID (outgoing)
        """
        external_ids = external_ids or {}
        record_external_ids = [
            record.get("external_id") or external_ids.get(record.get("res_id")) or "" for record in records
        ]
        values = {
            "external_id": record_external_ids[0] if len(records) == 1 else "",
            "id": str(records[0].get("res_id") or "") if len(records) == 1 else "",
            "external_ids": ",".join(external_id for external_id in record_external_ids if external_id),
            "ids": ",".join(str(record["res_id"]) for record in records if record.get("res_id")),
        }
        if file_name:
            values |= {
                # with microseconds: the batches sent within a second get different names
                "date": datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f"),
                "ext": self._get_formats()[self.format]["extension"],
                "integration": re.sub(r"[^\w.-]+", "_", self.name),
            }
        elif not self.transport_file_based:
            values = {key: quote(value, safe=",") for key, value in values.items()}

        def replace(match):
            if match.group(1) in ("external_id", "external_ids") and not values[match.group(1)]:
                raise UserError(self.env._("The record has no external ID yet, it cannot be sent to %s.", template))
            return values[match.group(1)]

        return PLACEHOLDER_RE.sub(replace, template)

    def _edi_commit(self):
        """Commit the work done so far, when run by the queue manager (a manual run commits with the request)."""
        if self.env.context.get("ir_cron_progress_id"):
            self.env["ir.cron"]._commit_progress()

    # ------------------------------------------------------------
    # Mappers
    # ------------------------------------------------------------

    def _edi_map_content(self, content):
        """The todo of received content, with the mapper of the integration (see ``edi.object._edi_mapper``).

        :return: ``{external_id: operation}``
        """
        self.ensure_one()
        if self.mapper == "none":
            return EdiTodo()
        raise self._edi_no_mapper()

    def _edi_no_mapper(self):
        """The error of a mapper that no module implements (e.g. Custom, without its module)."""
        if self.mapper == "custom":
            return EdiConfigurationError(
                self.env._(
                    "Integration %(integration)s has a custom mapper, but no module implements it (%(method)s).",
                    integration=self.display_name,
                    method="edi.object._edi_mapper" if self.direction == "in" else "edi.integration._edi_map_out",
                )
            )
        return EdiConfigurationError(self.env._("Mapper %s is not implemented.", self.mapper))

    def _edi_link_executed(self, pairs, content):
        """Link the records written by the todo to their external ID: the last record written for a received record,
        in the remote object of the integration.

        :param list pairs: ``(external ID of the content, record)``, in the order they were written
        :param EdiContent content: the content of the batch

        :edi-hook: framework
        """
        last = dict(pairs)
        self.object_id._link([(record, key) for key, record in last.items()])

    def _edi_map_out(self, records):
        """Convert Odoo records into the data to send.

        A module adding a mapper adds it to the ``mapper`` selection and implements it here, calling ``super()``
        for the others; with the mapper Custom, a client module implements it here for its integration.

        :edi-hook: client
        :param records: the records of a synchronization, in its order
        :return: the data to send, one per record, in the same order: a dict, or ``(dict, remote object)`` to link
            the record in another remote object than the one of the integration (an ``edi.object`` or its name)
        :rtype: list
        """
        self.ensure_one()
        raise self._edi_no_mapper()

    # ------------------------------------------------------------
    # Parsers and serializers
    # ------------------------------------------------------------

    def _get_formats(self):
        """Formats of the data exchanged.

        A module adding a format (e.g. ``edi_format_csv``) extends the ``format`` selection and this dict, and
        implements its parser ``_parse_<format>`` (raw data to content) and its serializer ``_serialize_<format>``
        (data to raw); they raise ``EdiFormatError`` (or ``ValueError``) on invalid data.

        :edi-hook: framework
        :return: ``{format: {"extension": str, "content_type": str, "records": bool, "items_path": bool}}``:
            ``records``, the parser reads records keyed by ``external_id_path`` (``_edi_records_content``), which
            is then required; ``items_path``, the records are at ``items_path`` in the data
        """
        return {
            "json": {"extension": "json", "content_type": "application/json", "records": True, "items_path": True},
        }

    def _edi_parse(self, raw):
        """The content of received data, with the parser of the format of the integration (``_parse_<format>``).

        :param bytes raw: the data received
        :return: ``{external_id: {"operation": "write" | "unlink" | "command", "values": dict, ...}}``
        :raise EdiFormatError: if it cannot be read
        """
        self.ensure_one()
        if not raw or not raw.strip():
            return EdiContent()
        try:
            content = EdiContent(getattr(self, f"_parse_{self.format}")(raw))
        except EdiFormatError:
            raise
        except ValueError as e:
            raise EdiFormatError(str(e), raw) from e
        if invalid := content.invalid_keys():
            raise EdiFormatError(self.env._("The parser gave no valid operation for %s.", invalid[0]), raw)
        return content

    def _edi_records_content(self, records, raw):
        """Content of the records of a standard format: ``write`` operations, keyed by the external ID path.

        :param records: the records found at ``items_path`` (a list of dicts, or one dict)
        :param bytes raw: the data received, for the errors
        """
        if records is None:
            return EdiContent()
        if isinstance(records, dict):
            records = [records]
        if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
            raise EdiFormatError(
                self.env._("Expected records at %s.", self.items_path or self.env._("the root of the data")), raw
            )
        content = EdiContent()
        for index, record in enumerate(records, start=1):
            external_id = get_path(record, self.external_id_path)
            if is_empty(external_id):
                raise EdiFormatError(
                    self.env._(
                        "Record %(index)s has no external ID at %(path)s.", index=index, path=self.external_id_path
                    ),
                    raw,
                )
            content.add(external_id, record)  # received twice: the last one, at its place
        return content

    def _edi_serialize(self, records, single=False):
        """Data to send.

        :param list[dict] records: the data of the records to send
        :param bool single: send one record, not a list (one record per call)
        :rtype: bytes
        :raise EdiFormatError: if it cannot be serialized
        """
        self.ensure_one()
        data = records[0] if single else records
        if self.items_path and self._get_formats()[self.format].get("items_path"):
            data = set_path({}, self.items_path, data)
        try:
            return getattr(self, f"_serialize_{self.format}")(data)
        except EdiFormatError:
            raise
        except (TypeError, ValueError) as e:
            raise EdiFormatError(str(e)) from e

    def _decode(self, raw):
        encoding = self.encoding or "utf-8"
        return raw.decode("utf-8-sig" if encoding.replace("_", "-").lower() == "utf-8" else encoding)

    @api.model
    def _parse_json(self, raw):
        """:edi-hook: framework"""
        data = json.loads(self._decode(raw))
        return self._edi_records_content(get_path(data, self.items_path) if self.items_path else data, raw)

    def _serialize_json(self, data):
        """:edi-hook: framework"""
        return json.dumps(data, ensure_ascii=False, default=_json_default).encode(self.encoding)


def _is_critical(error):
    """Whether retrying cannot help: a configuration error, or the access refused by the remote system."""
    return bool(getattr(error, "critical", False))


def _summary(messages):
    """Error messages, the most frequent first."""
    counts = {}
    for message in messages:
        counts[message] = counts.get(message, 0) + 1
    return "\n".join(
        f"{count} x {message}" if count > 1 else message
        for message, count in sorted(counts.items(), key=lambda item: -item[1])
    )


def _json_default(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    return str(value)
