# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.tools import SQL, BinaryBytes, config

from ..tools import EdiContent

# minutes between two tries of a paused integration, and the longest delay after a server error
PROBE_MINUTES = 60

_logger = logging.getLogger(__name__)

MAX_DETAILS_SIZE = 100_000  # characters of a remote answer kept in a log
MAX_ERRORS_SHOWN = 5  # errors of records listed in the message of a log, the others are in its details
UNFINISHED_STATES = ("pending", "running", "waiting")
FAILED_STATES = ("error", "partial", "cancelled")
GC_LIMIT = 1000  # synchronizations removed per call of the autovacuum


class EdiSynchronization(models.Model):
    """One unit of work of an integration, queued, run by the queue manager, then kept until vacuumed.

    - ``step``: ``collect`` (receive the data, or select the records to send) or ``process`` (apply a
      content, or send records). A collect in mode ``one_step`` applies its content itself; in mode
      ``two_steps`` it queues process synchronizations (its children). The mode is set at creation from the
      integration, so that a change of its settings never affects what is already queued.
    - ``state``: ``pending`` (queued, taken at ``next_attempt``) → ``running`` → ``done`` / ``error``, or
      ``cancelled``. A synchronization with children is ``waiting`` until they are all finished, then
      ``done`` (all succeeded), ``error`` (all failed, nothing done itself) or ``partial``.
    - What fails is queued again: the same synchronization when nothing succeeded (a process), otherwise a
      child holding the failed records (never a new receive: the content received is kept), until the
      maximum number of attempts of the integration; then in ``error``, with its content and todo.
    """

    _name = "edi.synchronization"
    _description = "EDI Synchronization"
    _order = "id desc"

    integration_id = fields.Many2one("edi.integration", required=True, index=True, ondelete="cascade")
    company_id = fields.Many2one(related="integration_id.company_id", store=True)
    direction = fields.Selection(related="integration_id.direction")
    res_model = fields.Char(related="integration_id.model", string="Model")
    step = fields.Selection([("collect", "Collect"), ("process", "Process")], required=True, readonly=True)
    mode = fields.Selection(
        [("one_step", "Collect and Process"), ("two_steps", "Collect, then Process")],
        required=True,
        readonly=True,
        help="Collect and Process: the collect applies what it receives. Collect, then Process: it queues it.",
    )
    state = fields.Selection(
        [
            ("pending", "Pending"),
            ("running", "Running"),
            ("waiting", "Waiting"),
            ("done", "Done"),
            ("partial", "Partially Done"),
            ("error", "Error"),
            ("cancelled", "Cancelled"),
        ],
        default="pending",
        required=True,
        readonly=True,
        index=True,
        help="Pending: queued, run when due. Running: being run. Waiting: some of its children are not finished."
        " Done: everything succeeded. Partially Done: some records failed. Error: nothing succeeded. Cancelled:"
        " cancelled by a user.",
    )
    trigger = fields.Selection(
        [("manual", "Run Now"), ("schedule", "Schedule"), ("code", "Code or Another Integration")],
        readonly=True,
        help="What started it (or the synchronization it comes from).",
    )
    trigger_options = fields.Json(readonly=True, help="The options of the scheduled action that started it.")
    priority = fields.Integer(readonly=True, index=True, help="0 is the highest.")
    parent_id = fields.Many2one(
        "edi.synchronization",
        string="Comes From",
        readonly=True,
        index="btree_not_null",
        ondelete="set null",
        help="The collect that received its data, or the synchronization whose failed records it retries.",
    )
    child_ids = fields.One2many("edi.synchronization", "parent_id", string="Children", readonly=True)
    original_sync_id = fields.Many2one(
        "edi.synchronization",
        string="Original Synchronization",
        readonly=True,
        index="btree_not_null",
        ondelete="set null",
        help="The first synchronization of the chain: the collect that received the data.",
    )
    related_count = fields.Integer(compute="_compute_related_count")
    content = fields.Json(readonly=True, help="Incoming: the records received, by external ID.")
    res_ids = fields.Json(string="Record IDs", readonly=True, help="Outgoing: the records to send.")
    todo = fields.Json(readonly=True, help="Incoming, in error: what the mapper made of the content.")
    record_count = fields.Integer(string="Records", compute="_compute_record_count", store=True)
    content_text = fields.Text(compute="_compute_texts", string="Content")
    todo_text = fields.Text(compute="_compute_texts", string="Todo")
    message_name = fields.Char(string="Received In", readonly=True, help="File or endpoint the data comes from.")
    attempts = fields.Integer(readonly=True)
    next_attempt = fields.Datetime(readonly=True, index="btree_not_null", help="Not run before this date.")
    error = fields.Text(readonly=True)
    start_date = fields.Datetime(readonly=True)
    end_date = fields.Datetime(readonly=True)
    item_count = fields.Integer(string="Received", readonly=True, help="Collect: the records received or selected.")
    done_count = fields.Integer(string="Done", readonly=True, help="The records applied or sent successfully.")
    failed_count = fields.Integer(string="Failed", readonly=True, help="The records failed (retried or not).")
    log_ids = fields.One2many("edi.synchronization.log", "synchronization_id", readonly=True)
    attachment_ids = fields.One2many(
        "ir.attachment", "res_id", domain=[("res_model", "=", "edi.synchronization")], string="Exchanged Data"
    )

    @api.depends("content", "res_ids")
    def _compute_record_count(self):
        for sync in self:
            sync.record_count = len(sync.content or sync.res_ids or [])

    @api.depends("content", "res_ids", "todo")
    def _compute_texts(self):
        for sync in self:
            data = sync.content or sync.res_ids
            sync.content_text = json.dumps(data, indent=2, ensure_ascii=False, default=str) if data else False
            sync.todo_text = json.dumps(sync.todo, indent=2, ensure_ascii=False, default=str) if sync.todo else False

    def _compute_related_count(self):
        counts = dict(
            self._read_group([("original_sync_id", "in", self.original_sync_id.ids)], ["original_sync_id"], ["__count"])
        )
        for sync in self:
            sync.related_count = counts.get(sync.original_sync_id, 0)

    @api.depends("integration_id", "step")
    def _compute_display_name(self):
        steps = dict(self._fields["step"]._description_selection(self.env))
        for sync in self:
            sync.display_name = f"{sync.integration_id.name} - {steps.get(sync.step)} #{sync.id}"

    @api.model_create_multi
    def create(self, vals_list):
        syncs = super().create(vals_list)
        for sync in syncs.filtered(lambda sync: not sync.original_sync_id):
            sync.original_sync_id = sync.parent_id.original_sync_id or sync.parent_id or sync
        return syncs

    # ------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------

    def action_retry(self):
        """Queue again synchronizations in error, as new ones (attempts reset)."""
        syncs = self.filtered(lambda sync: sync.state == "error")
        syncs.write({"state": "pending", "attempts": 0, "next_attempt": False, "end_date": False})
        syncs.parent_id._edi_update_state()
        self.env["edi.integration"]._edi_wake_up()

    def action_cancel(self):
        syncs = self.filtered(lambda sync: sync.state in ("pending", "error"))
        syncs.write({"state": "cancelled", "end_date": fields.Datetime.now()})
        syncs.parent_id._edi_update_state()

    def action_open_children(self):
        self.ensure_one()
        return self._edi_action(self.env._("Children of %s", self.display_name), [("parent_id", "=", self.id)])

    def action_open_related(self):
        self.ensure_one()
        return self._edi_action(
            self.env._("Synchronizations of %s", self.original_sync_id.display_name),
            [("original_sync_id", "=", self.original_sync_id.id)],
        )

    def action_open_records(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.display_name,
            "res_model": self.res_model,
            "view_mode": "list,form",
            "domain": [("id", "in", self.res_ids or [])],
            "context": {"active_test": False},
        }

    def _edi_action(self, name, domain):
        action = self.env["ir.actions.act_window"]._for_xml_id("edi_base.synchronizations_act_window")
        return dict(action, name=name, domain=domain, context={})

    # ------------------------------------------------------------
    # Queue
    # ------------------------------------------------------------

    @api.model
    def _get_due_domain(self):
        return (
            Domain("state", "=", "pending")
            & Domain("integration_id.active", "=", True)
            & (Domain("next_attempt", "=", False) | Domain("next_attempt", "<=", fields.Datetime.now()))
            # paused after server errors: one synchronization when the next try is due
            & (Domain("integration_id.paused_date", "=", False) | Domain("integration_id.next_probe", "<=", fields.Datetime.now()))
        )

    @api.model
    def _edi_take_next(self):
        """Take the next due synchronization, the highest priority first, then the ones never tried, then the
        oldest; it is locked and marked running (committed when run by the queue manager), so that several
        workers never run it twice."""
        candidates = self.search(self._get_due_domain(), order="priority, attempts, id", limit=10)
        sync = candidates.try_lock_for_update(limit=1)
        if sync:
            sync.write({"state": "running", "start_date": fields.Datetime.now()})
            if sync.integration_id.paused_date:
                # the try of a paused integration: the next one in an hour, if this one fails too
                sync.integration_id.sudo().next_probe = fields.Datetime.now() + timedelta(minutes=PROBE_MINUTES)
            if self.env.context.get("ir_cron_progress_id"):
                # visible to the other workers before it runs (the lock only lasts until this commit)
                self.env["ir.cron"]._commit_progress()
        return sync

    @api.model
    def _edi_recover_running(self):
        """Queue again the synchronizations left running by a worker that died (killed, server restart)."""
        timeout = config.get("limit_time_real_cron") or config.get("limit_time_real") or 3600
        if timeout <= 0:
            timeout = 3600
        limit_date = fields.Datetime.now() - timedelta(seconds=2 * timeout)
        stale = self.search([("state", "=", "running"), ("start_date", "<", limit_date)])
        stale.write({"state": "pending", "next_attempt": False})
        for sync in stale:
            sync._log("warning", self.env._("Interrupted (worker stopped), queued again."))

    @api.model
    def _edi_pending_keys(self, integration):
        """The records waiting in the queue of ``integration``: external IDs (incoming) or record IDs (outgoing)."""
        if integration.direction == "in":
            query = SQL(
                "SELECT DISTINCT jsonb_object_keys(content) FROM edi_synchronization"
                " WHERE integration_id = %s AND state = 'pending' AND content IS NOT NULL",
                integration.id,
            )
        else:
            query = SQL(
                "SELECT DISTINCT jsonb_array_elements(res_ids)::int FROM edi_synchronization"
                " WHERE integration_id = %s AND state = 'pending' AND res_ids IS NOT NULL",
                integration.id,
            )
        return {value for [value] in self.env.execute_query(query)}

    def _edi_spawn(self, content=None, res_ids=None, **vals):
        """Create child process synchronizations holding ``content`` (incoming) or ``res_ids`` (outgoing), in
        batches of the queue batch size of the integration.

        :return: the children
        """
        self.ensure_one()
        integration = self.integration_id
        size = integration.queue_batch_size
        if content:
            batches = [{"content": batch} for batch in EdiContent(content).batches(size)]
        else:
            res_ids = res_ids or []
            batches = [{"res_ids": res_ids[start : start + size]} for start in range(0, len(res_ids), size)]
        children = self.create(
            [
                {
                    "integration_id": integration.id,
                    "step": "process",
                    "mode": self.mode,
                    "trigger": self.trigger,
                    "trigger_options": self.trigger_options,
                    "priority": self.priority,
                    "parent_id": self.id,
                    "original_sync_id": self.original_sync_id.id or self.id,
                    **vals,
                    **batch,
                }
                for batch in batches
            ]
        )
        if children.filtered(lambda child: child.state == "pending"):
            integration._edi_wake_up()
        return children

    def _edi_requeue(self, attempts, error, final=False, delay=None, todo=None):
        """Queue the synchronization again (after ``delay`` minutes), or put it in error when ``final``."""
        self.ensure_one()
        now = fields.Datetime.now()
        if final:
            self.write({"state": "error", "attempts": attempts, "error": error, "todo": todo or None, "end_date": now})
            return
        self.write(
            {
                "state": "pending",
                "attempts": attempts,
                "error": error,
                "next_attempt": now + timedelta(minutes=delay or 0),
            }
        )

    def _edi_finish(self):
        """End of a run: a running synchronization becomes done or waiting (its children), and its parents are
        updated."""
        self.ensure_one()
        if self.state == "running":
            self._edi_update_state(force=True)
        elif self.state in FAILED_STATES:
            self.parent_id._edi_update_state()

    def _edi_update_state(self, force=False):
        """Recompute the state of synchronizations from the one of their children, up the chain."""
        for sync in self:
            if sync.state in ("pending", "running", "cancelled") and not force:
                continue
            states = set(sync.child_ids.mapped("state"))
            if states & set(UNFINISHED_STATES):
                state = "waiting"
            elif states <= {"done"}:
                state = "done"
            elif states <= {"error", "cancelled"} and not sync.done_count:
                state = "error"
            else:
                state = "partial"
            if state == sync.state:
                continue
            sync.write({"state": state, "end_date": False if state == "waiting" else fields.Datetime.now()})
            sync.parent_id._edi_update_state()

    # ------------------------------------------------------------
    # Logs
    # ------------------------------------------------------------

    def _log(self, level, message, details=None):
        """Add a line to the log of the synchronization.

        :param str level: info, warning or error
        :param details: the answer of the remote system, if any (bytes or str)
        """
        self.ensure_one()
        if isinstance(details, bytes):
            details = details.decode(errors="replace")
        return self.env["edi.synchronization.log"].create(
            {
                "synchronization_id": self.id,
                "level": level,
                "message": message,
                "details": details[:MAX_DETAILS_SIZE] if details else False,
            }
        )

    def _log_failed(self, errors, answers=(), final=True):
        """One line for the records that failed: their errors, and the answers of the remote system.

        :param dict errors: ``{external ID or record ID: error message}``
        :param bool final: given up (otherwise retried later)
        """
        messages = [f"{key}: {message}" for key, message in errors.items()]
        answers = [raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw) for raw in answers]
        if final:
            title = self.env._("%s records failed, given up:", len(errors))
        else:
            title = self.env._("%s records failed, retried later:", len(errors))
        shown = "\n".join(messages[:MAX_ERRORS_SHOWN] + (["..."] if len(messages) > MAX_ERRORS_SHOWN else []))
        self._log(
            "error" if final else "warning",
            f"{title}\n{shown}",
            details="\n".join(messages + list(dict.fromkeys(answers))) or None,
        )

    def _attach(self, name, raw, error=False):
        """Attach exchanged data to the synchronization, according to the setting of its integration."""
        self.ensure_one()
        store = self.integration_id.store_content
        if not raw or store == "none" or (store == "errors" and not error):
            return
        if isinstance(raw, str):
            raw = raw.encode()
        self.env["ir.attachment"].create(
            {
                "name": name.rsplit("/", 1)[-1] or name,
                "raw": BinaryBytes(raw),
                "res_model": self._name,
                "res_id": self.id,
            }
        )

    # ------------------------------------------------------------
    # Vacuum
    # ------------------------------------------------------------

    @api.autovacuum
    def _gc_synchronizations(self):
        """Remove the synchronizations done older than the integration keeps them, and the failed ones (error,
        partially done, cancelled) older than it keeps those; archived first (``_edi_archive``). At most
        ``GC_LIMIT`` per call: the autovacuum calls again while some remain.

        :return: ``(removed, remaining)``
        """
        now = fields.Datetime.now()
        integrations = self.env["edi.integration"].with_context(active_test=False).search([])
        expired = Domain.OR(
            [
                Domain("integration_id", "=", integration.id)
                & Domain.OR(
                    [
                        [("state", "=", "done"), ("end_date", "<", now - timedelta(days=integration.keep_done_days))],
                        [
                            ("state", "in", FAILED_STATES),
                            ("write_date", "<", now - timedelta(days=integration.keep_failed_days)),
                        ],
                    ]
                )
                for integration in integrations
            ]
        )
        removed = 0
        not_archived = []  # integrations whose archive failed: their synchronizations are kept until next time
        while removed < GC_LIMIT:
            limit = GC_LIMIT - removed
            syncs = self.search(expired & Domain("integration_id", "not in", not_archived), order="id", limit=limit)
            for integration, integration_syncs in syncs.grouped("integration_id").items():
                try:
                    with self.env.cr.savepoint():
                        integration._edi_archive(integration_syncs)
                except Exception:  # noqa: BLE001 - not archived: kept, to be archived next time
                    _logger.exception("Synchronizations of integration %s not archived, not removed", integration.id)
                    not_archived.append(integration.id)
                    continue
                self.env["ir.attachment"].search(
                    [("res_model", "=", self._name), ("res_id", "in", integration_syncs.ids)]
                ).unlink()
                integration_syncs.unlink()
                removed += len(integration_syncs)
            if len(syncs) < limit:
                return removed, False
        return removed, True


class EdiSynchronizationLog(models.Model):
    """A line of the log of a synchronization."""

    _name = "edi.synchronization.log"
    _description = "EDI Synchronization Log"
    _order = "id"

    synchronization_id = fields.Many2one("edi.synchronization", required=True, index=True, ondelete="cascade")
    integration_id = fields.Many2one(related="synchronization_id.integration_id", store=True, index=True)
    company_id = fields.Many2one(related="synchronization_id.company_id", store=True)
    level = fields.Selection([("info", "Info"), ("warning", "Warning"), ("error", "Error")], required=True)
    message = fields.Text(required=True)
    details = fields.Text(help="The errors of the records, and the answers of the remote system.")
