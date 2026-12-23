# Part of Odoo. See LICENSE file for full copyright and licensing details.
import json
from datetime import timedelta
from unittest.mock import patch

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.edi_base.tools import EdiConfigurationError, EdiContent, EdiFormatError, EdiTransportError

from .common import EdiIntegrationCommon


def _customers(*customers):
    return json.dumps({"data": list(customers)})


@tagged("post_install", "-at_install")
class TestEdiIntegrationIn(EdiIntegrationCommon):
    def test_one_step(self):
        """Collect and process: the records received are applied by the collect itself."""
        self.patch_transport(
            [
                self.message(
                    _customers(
                        {"id": 1, "name": "Alice"},
                        {"id": 2, "name": "Bob"},
                        {"id": 1, "name": "Alice Doe", "email": "alice@example.com"},
                    )
                )
            ]
        )
        sync = self.collect(self.integration_in)
        self.assertEqual((sync.step, sync.mode, sync.trigger, sync.priority), ("collect", "one_step", "manual", 10))
        self.assertEqual((sync.state, sync.item_count, sync.done_count, sync.failed_count), ("done", 2, 2, 0))
        self.assertFalse(sync.child_ids)
        self.assertEqual(sync.original_sync_id, sync)
        self.assertEqual(self.acknowledged, [("customers", True)])
        alice = self.customer._get_records(["1"])["1"]
        self.assertEqual((alice.name, alice.email), ("Alice Doe", "alice@example.com"), "received twice: the last one")

        # received again: the linked record is updated
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice Smith"}))])
        self.collect(self.integration_in)
        self.assertEqual(alice.name, "Alice Smith")
        self.assertFalse(self.env["res.partner"].search([("name", "in", ("Alice", "Alice Doe"))]), "not duplicated")

    def test_two_steps(self):
        """Collect, then process: the content is queued in process synchronizations, run one per transaction."""
        self.integration_in.write({"use_queue": True, "queue_batch_size": 2})
        self.patch_transport([self.message(_customers(*({"id": i, "name": f"C{i}"} for i in range(5))))])
        sync = self.collect(self.integration_in)
        self.assertEqual((sync.mode, sync.state, sync.item_count), ("two_steps", "waiting", 5))
        children = sync.child_ids.sorted("id")
        self.assertEqual(children.mapped("record_count"), [2, 2, 1])
        self.assertEqual(set(children.mapped("state")), {"pending"})
        self.assertEqual(children[0].content["0"], {"operation": "write", "values": {"id": 0, "name": "C0"}})
        self.assertEqual(children.original_sync_id, sync)
        self.assertEqual(set(children.mapped("priority")), {10})
        self.assertFalse(self.customer.link_ids, "nothing applied yet")

        commits = self.dispatch()
        self.assertEqual(commits, [1, 1, 1], "one commit per synchronization")
        self.assertEqual(set(children.mapped("state")), {"done"}, "kept once done")
        self.assertEqual(sync.state, "done", "all its children done")
        self.assertEqual(len(self.customer.link_ids), 5)

    def test_mode_is_kept(self):
        """The mode is the one of the integration when queued: changing the integration does not affect it."""
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        sync = self.integration_in._edi_request_collect("manual")
        self.integration_in.use_queue = True
        self.assertEqual(sync.mode, "one_step")
        self.dispatch()
        self.assertEqual((sync.state, sync.child_ids, sync.done_count), ("done", sync.browse(), 1))

    def test_unreadable_message(self):
        self.patch_transport([self.message("{oops", name="bad.json"), self.message(_customers({"id": 1, "name": "A"}))])
        sync = self.collect(self.integration_in)
        self.assertEqual(self.acknowledged, [("bad.json", False), ("customers", True)])
        self.assertIn("bad.json cannot be read", sync.log_ids.message)
        self.assertEqual(sync.attachment_ids.name, "bad.json", "the unreadable data is kept")
        self.assertEqual(len(self.customer.link_ids), 1, "the readable message is applied")

    def test_missing_external_id(self):
        self.patch_transport([self.message(_customers({"id": 1, "name": "A"}, {"name": "B"}), name="a.json")])
        sync = self.collect(self.integration_in)
        self.assertIn("Record 2 has no external ID at id", sync.log_ids.message)
        self.assertEqual(self.acknowledged, [("a.json", False)])

    def test_acknowledge_failure(self):
        """A file that cannot be moved is received again next time (what it did is rolled back), the next ones
        are received."""
        self.patch_transport(
            [
                self.message(_customers({"id": 1, "name": "A"}), name="a.json"),
                self.message(_customers({"id": 2, "name": "B"}), name="b.json"),
            ],
            acknowledge_errors=lambda name: (
                EdiTransportError("done/a.json already exists") if name == "a.json" else None
            ),
        )
        sync = self.collect(self.integration_in)
        self.assertEqual(self.customer.link_ids.mapped("external_id"), ["2"], "a.json is rolled back")
        self.assertEqual(self.acknowledged, [("b.json", True)])
        self.assertIn("a.json: done/a.json already exists", sync.log_ids.mapped("message"))

    def test_collect_transient_failure(self):
        """The remote system does not answer: the collect is queued again, without counting an attempt."""

        def receive(path):
            raise EdiTransportError("503 Service Unavailable", b"maintenance", status=503)

        self.patch_transport(receive)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        self.assertEqual((sync.state, sync.attempts), ("pending", 0))
        self.assertTrue(sync.next_attempt)
        self.assertEqual(sync.log_ids.details, "maintenance")

    def test_collect_failure(self):
        """The remote system refuses the collect: retried until the maximum number of attempts, then in error."""
        self.integration_in.max_attempts = 2

        def receive(path):
            raise EdiTransportError("404 Not Found", status=404)

        self.patch_transport(receive)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
            self.assertEqual((sync.state, sync.attempts), ("pending", 1))
            self.dispatch()
        self.assertEqual((sync.state, sync.attempts), ("error", 2))
        self.assertIn("404", sync.error)

    def test_collect_access_refused(self):
        """The remote system refuses the credentials: critical, in error right away, without retry."""
        self.integration_in.max_attempts = 5

        def receive(path):
            raise EdiTransportError("401 Unauthorized", status=401)

        self.patch_transport(receive)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        self.assertEqual((sync.state, sync.attempts), ("error", 1))
        self.assertIn("401", sync.error)

    def test_fetch_access_refused(self):
        """Fetching the records is refused (403): critical, the records are in error right away."""
        self.customer._link([(self.env["res.partner"].create({"name": "P"}), "1")])
        record_integration = self._record_integration(max_attempts=5)

        def receive(path):
            raise EdiTransportError("403 Forbidden", status=403)

        self.patch_transport(receive)
        sync = self.collect(record_integration)
        self.assertEqual((sync.state, sync.child_ids.state, sync.child_ids.attempts), ("error", "error", 1))

    def test_failing_record(self):
        """Only the failing records are queued again, in a child; given up after the maximum number of attempts,
        with their content and todo; the collect is then partially done."""
        self.integration_in.max_attempts = 2
        self.patch_transport(
            [self.message(_customers({"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob", "fail": True}))]
        )
        sync = self.collect(self.integration_in)
        self.assertEqual(self.customer._get_records(["1"])["1"].name, "Alice")
        self.assertEqual((sync.state, sync.done_count, sync.failed_count), ("waiting", 1, 1))
        child = sync.child_ids
        self.assertEqual((child.step, list(child.content), child.attempts), ("process", ["2"], 1))
        self.assertEqual((child.parent_id, child.original_sync_id), (sync, sync))
        self.assertIn("999999999", child.error)
        self.assertEqual(self.integration_in.queued_record_count, 1)

        self.dispatch()
        self.assertEqual((child.state, child.attempts), ("error", 2), "nothing done: retried itself, then given up")
        self.assertEqual(child.content, {"2": {"operation": "write", "values": {"id": 2, "name": "Bob", "fail": True}}})
        self.assertEqual(child.todo, {"2": [1, [999999999], {"name": "Bob", "email": None}]})
        self.assertEqual(sync.state, "partial")
        self.assertEqual(self.integration_in.failed_record_count, 1)
        self.assertFalse(self.env["res.partner"].search([("name", "=", "Bob")]), "the failing record is rolled back")

        # fixed, retried by hand
        child.content = {"2": {"operation": "write", "values": {"id": 2, "name": "Bob"}}}
        child.action_retry()
        self.assertEqual((child.state, sync.state), ("pending", "waiting"))
        self.dispatch()
        self.assertEqual((child.state, sync.state), ("done", "done"))
        self.assertEqual(self.customer._get_records(["2"])["2"].name, "Bob")

    def test_retry_delay(self):
        self.integration_in.retry_delay = 10
        self.patch_transport([self.message(_customers({"id": 2, "name": "Bob", "fail": True}))])
        now = fields.Datetime.now()
        with freeze_time(now):
            child = self.collect(self.integration_in).child_ids
        self.assertEqual((child.attempts, child.next_attempt), (1, now + timedelta(minutes=10)))
        with freeze_time(now + timedelta(minutes=5)):
            self.dispatch()
        self.assertEqual(child.attempts, 1, "not due yet")
        with freeze_time(now + timedelta(minutes=11)):
            self.dispatch()
        self.assertEqual((child.state, child.attempts), ("pending", 2))
        self.assertEqual(child.next_attempt, now + timedelta(minutes=11 + 20), "delay doubled")

    def test_one_step_retried_as_process(self):
        """A collect in one step that received its data but failed to apply it is retried as a process, with the
        content received: the data is not received again."""
        calls = []

        def receive(path):
            calls.append(path)
            return [self.message(_customers({"id": 1, "name": "Alice"}))]

        self.patch_transport(receive)
        map_in = self.map_in

        def locked(integration, content):
            raise UserError("Locked by another transaction")

        self.map_in = locked
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        child = sync.child_ids
        self.assertEqual((child.step, list(child.content), child.attempts), ("process", ["1"], 1))
        self.map_in = map_in
        self.dispatch()
        self.assertEqual(calls, ["customers"], "received once")
        self.assertEqual((child.state, sync.state), ("done", "done"))
        self.assertEqual(self.customer._get_records(["1"])["1"].name, "Alice")

    def test_todo_operations(self):
        """Create in one go (one by one if it fails), update, unlink, call a method, several operations."""
        alice, bob = self.env["res.partner"].create([{"name": "Alice"}, {"name": "Bob"}])
        self.customer._link([(alice, "A"), (bob, "B")])
        todo = {
            "A": (Command.UPDATE, alice.ids, {"email": "alice@example.com"}),
            "B": (Command.UNLINK, bob.ids),
            "C": (Command.CREATE, {"name": "Carol"}),
            "D": (Command.CREATE, {"name": "Dan", "parent_id": 999999999}),  # fails: the creation is split
            "E": [(Command.CREATE, {"name": "Eve"}), ("message_post", [alice.id], {"body": "seen"})],
            "F": ("_private", alice.ids, {}),
        }
        content = {key: {"operation": "write", "values": {}} for key in todo}
        with mute_logger("odoo.sql_db", "odoo.addons.edi_base.models.edi_integration"):
            done, failed = self.integration_in._edi_execute(todo, content)
        self.assertEqual(alice.email, "alice@example.com")
        self.assertFalse(bob.exists())
        self.assertEqual(str(alice.message_ids[:1].body), "<p>seen</p>")
        self.assertEqual(set(done), {"A", "B", "C", "E"})
        self.assertEqual(set(failed), {"D", "F"})
        self.assertIn("not an operation", str(failed["F"]))
        records = self.customer._get_records(["A", "C", "E"])
        self.assertEqual([records[key].name for key in "ACE"], ["Alice", "Carol", "Eve"])
        self.assertEqual(done["C"], records["C"])

    def test_operations_with_model(self):
        """Without default model, each operation names its model: one remote object, several models."""
        self.integration_in.model_id = False
        todo = {
            "A": ("res.partner", Command.CREATE, {"name": "Alice"}),
            "B": ("res.country", Command.CREATE, {"name": "Testland", "code": "XZ"}),
            "C": (Command.CREATE, {"name": "No model"}),
        }
        content = {key: {"operation": "write", "values": {}} for key in todo}
        done, failed = self.integration_in._edi_execute(todo, content)
        self.assertEqual((done["A"]._name, done["B"]._name), ("res.partner", "res.country"))
        self.assertIn("names no model", str(failed["C"]))
        links = self.customer.link_ids
        self.assertEqual(sorted(links.mapped("model")), ["res.country", "res.partner"])
        self.assertEqual(self.customer._get_records(["A", "B"]), {"A": done["A"], "B": done["B"]})

    def test_object_and_model_required(self):
        with self.assertRaisesRegex(ValidationError, "needs a remote object"):
            self.integration_in.object_id = False
        with self.assertRaisesRegex(ValidationError, "needs an Odoo model"):
            self.integration_out.model_id = False
        other = self.connection.copy({"name": "Other"})
        with self.assertRaisesRegex(ValidationError, "must belong to its connection"):
            self.integration_in.connection_id = other

    def test_mapper_errors(self):
        """A configuration error (invalid todo): critical, in error right away, without retry."""
        self.map_in = lambda integration, content: {"unknown": (0, {"name": "X"})}
        self.integration_in.max_attempts = 5
        self.patch_transport([self.message(_customers({"id": 1, "name": "A"}))])
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        self.assertEqual((sync.state, sync.child_ids.state), ("error", "error"))
        self.assertIn("must return a dict of operations", sync.child_ids.error)
        self.assertEqual(sync.child_ids.attempts, 1)

    def test_critical_and_retried_records(self):
        """In the same batch, a record with a configuration error is given up, the others are retried."""
        self.map_in = lambda integration, content: {
            key: ("_private", [1], {}) if key == "1" else (1, [999999999], {"name": entry["values"]["name"]})
            for key, entry in content.items()
        }
        self.integration_in.max_attempts = 5
        self.patch_transport([self.message(_customers({"id": 1, "name": "A"}, {"id": 2, "name": "B"}))])
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        children = sync.child_ids.sorted("id")
        self.assertEqual(
            [(list(child.content), child.state) for child in children], [(["1"], "error"), (["2"], "pending")]
        )

    def test_trigger_options(self):
        """The options of the trigger reach the synchronizations it queues and the mapper."""

        def map_in(integration, content):
            prefix = integration.env.context["edi_trigger_options"]["prefix"]
            return {key: (0, {"name": prefix + entry["values"]["name"]}) for key, entry in content.items()}

        self.map_in = map_in
        self.integration_in.write({"use_queue": True})
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        sync = self.collect(self.integration_in, trigger="schedule", options={"prefix": "Ms "})
        self.assertEqual(sync.child_ids.trigger_options, {"prefix": "Ms "})
        self.dispatch()
        self.assertEqual(self.customer._get_records(["1"])["1"].name, "Ms Alice")

    def _record_integration(self, **vals):
        return self.env["edi.integration"].create(
            {
                "name": "Fetch Customers",
                "direction": "in",
                "connection_id": self.connection.id,
                "object_id": self.customer.id,
                "model_id": self.partner_model.id,
                "path": "customers/{external_id}",
                "integration_batch_size": 1,
                "items_path": "data",
                "external_id_path": "id",
                "retry_delay": 0,
                **vals,
            }
        )

    def test_list_then_records(self):
        """An integration lists the customers, the next one fetches each of them."""
        record_integration = self._record_integration()
        self.assertEqual(record_integration.collect_scope, "linked", "fetching records: collects the linked ones")
        copied = self.integration_in.copy({"path": "customers/{external_id}", "integration_batch_size": 1})
        self.assertEqual(copied.collect_scope, "linked", "given by the path, not copied")
        self.integration_in.write({"mapper": "none", "next_integration_id": record_integration.id})
        calls = []

        def receive(path):
            calls.append(path)
            if path == "customers":
                return [self.message(_customers({"id": "A/1"}, {"id": 2}))]
            external_id = path.removeprefix("customers/")
            return [self.message(json.dumps({"data": {"id": external_id, "name": f"Customer {external_id}"}}))]

        self.patch_transport(receive)
        self.collect(self.integration_in)
        self.assertFalse(self.customer.link_ids, "no mapping: nothing created by the list")
        self.assertEqual(self.queued(record_integration), ["A/1", "2"], "handed over to the next integration")
        self.assertEqual(self.syncs(record_integration).trigger, "code")
        self.dispatch()
        self.assertEqual(calls, ["customers", "customers/A%2F1", "customers/2"], "the values are quoted")
        self.assertEqual(self.customer._get_records(["A/1"])["A/1"].name, "Customer A%2F1")

    def test_linked_records_queued_once(self):
        """A linked records collect skips the records already waiting in the queue."""
        partners = self.env["res.partner"].create([{"name": f"P{i}"} for i in range(3)])
        self.customer._link([(partner, str(i)) for i, partner in enumerate(partners)])
        record_integration = self._record_integration(use_queue=True)
        self.patch_transport()
        self.collect(record_integration)
        self.assertEqual(self.queued(record_integration), ["0", "1", "2"])
        self.collect(record_integration)
        self.assertEqual(self.queued(record_integration), ["0", "1", "2"], "already waiting: not queued again")

    def test_records_by_calls(self):
        """The update integration: fetch again the data of every linked record, 2 per call."""
        partners = self.env["res.partner"].create([{"name": f"P{i}"} for i in range(3)])
        self.customer._link([(partner, str(i)) for i, partner in enumerate(partners)])
        record_integration = self._record_integration(
            path="customers?ids={external_ids}", integration_batch_size=2, max_attempts=1
        )
        calls = []

        def receive(path):
            calls.append(path)
            return [self.message(_customers({"id": 1, "name": "Bobby"}, {"id": 2, "name": "Carol"}))]

        self.patch_transport(receive)
        sync = self.collect(record_integration)
        self.assertEqual(calls, ["customers?ids=0,1", "customers?ids=2"])
        self.assertEqual(partners.mapped("name"), ["P0", "Bobby", "Carol"])
        self.assertEqual(sync.state, "partial")
        self.assertIn("0: No data received for 0.", sync.log_ids.mapped("message")[0])

    def test_fetch_refused_by_halves(self):
        """A call refused as a whole is made again by halves, to isolate the faulty records."""
        self.customer._link([(self.env["res.partner"].create({"name": f"P{i}"}), str(i)) for i in range(4)])
        record_integration = self._record_integration(
            path="customers?ids={external_ids}", integration_batch_size=4, max_attempts=1
        )
        calls = []

        def receive(path):
            calls.append(path)
            ids = path.removeprefix("customers?ids=").split(",")
            if "2" in ids:
                raise EdiTransportError("400 Bad Request", b"unknown id 2", status=400)
            return [self.message(_customers(*({"id": i, "name": f"N{i}"} for i in ids)))]

        self.patch_transport(receive)
        sync = self.collect(record_integration)
        self.assertEqual(
            calls,
            ["customers?ids=0,1,2,3", "customers?ids=0,1", "customers?ids=2,3", "customers?ids=2", "customers?ids=3"],
        )
        self.assertEqual(list(sync.child_ids.content), ["2"])
        self.assertIn("unknown id 2", sync.log_ids.details)

    def test_fetch_transient(self):
        """The remote system does not answer: the records are queued, without counting an attempt."""
        self.customer._link([(self.env["res.partner"].create({"name": "P"}), "1")])
        record_integration = self._record_integration()

        def receive(path):
            raise EdiTransportError("503 Service Unavailable", status=503)

        self.patch_transport(receive)
        sync = self.collect(record_integration)
        child = sync.child_ids
        self.assertEqual((list(child.content), child.attempts, child.state), (["1"], 0, "pending"))
        self.assertTrue(child.next_attempt)

    def test_received_then_sent(self):
        """The records received by an integration are handed to an outgoing integration, according to its
        domain."""
        self.integration_out.domain = "[('email', '!=', False)]"
        self.integration_in.next_integration_id = self.integration_out
        sent = self.patch_transport(
            [self.message(_customers({"id": 1, "name": "Alice", "email": "a@example.com"}, {"id": 2, "name": "Bob"}))]
        )
        self.collect(self.integration_in)
        self.dispatch()
        names = [[data["name"] for data in json.loads(raw)] for _location, raw, _name in sent]
        self.assertEqual(names, [["Alice"]])

    def test_next_integration_checks(self):
        record_integration = self._record_integration()
        self.integration_in.next_integration_id = record_integration
        with self.assertRaisesRegex(ValidationError, "loop"):
            record_integration.next_integration_id = self.integration_in
        other_object = self.customer.copy({"name": "Person"})
        with self.assertRaisesRegex(ValidationError, "same remote object"):
            self.integration_in.next_integration_id = self._record_integration(object_id=other_object.id)
        with self.assertRaisesRegex(ValidationError, "same remote object"):
            self.integration_in.next_integration_id = self.integration_in.copy()
        with self.assertRaisesRegex(ValidationError, "no mapping"):
            self.integration_in.write({"mapper": "none", "next_integration_id": False})
        with self.assertRaisesRegex(ValidationError, "no mapping"):
            self.integration_out.write({"mapper": "none", "next_integration_id": record_integration.id})

    def test_checks(self):
        with self.assertRaisesRegex(ValidationError, r"unknown placeholder \{name\}"):
            self.integration_in.path = "customers/{name}"
        with self.assertRaisesRegex(ValidationError, "unknown placeholder"):
            self.integration_in.path = "customers/{external_id}"  # 1 record per call only
        with self.assertRaisesRegex(ValidationError, "unknown placeholder"):
            self._record_integration(path="customers?ids={external_ids}")  # several records per call only
        with self.assertRaisesRegex(ValidationError, "path of their external ID"):
            self.integration_in.external_id_path = False

    def test_custom_mapper(self):
        """A remote object can have its own mapper, bound to its name."""

        def mapper(edi_object, integration, content):
            if edi_object.name != "Customer":
                return original(edi_object, integration, content)
            return {key: (Command.CREATE, {"name": entry["values"]["name"].upper()}) for key, entry in content.items()}

        original = self.registry["edi.object"]._edi_mapper
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        with patch.object(self.registry["edi.object"], "_edi_mapper", mapper):
            self.collect(self.integration_in)
        self.assertEqual(self.customer._get_records(["1"])["1"].name, "ALICE")
        with self.assertRaisesRegex(Exception, "cannot be changed"):
            self.customer.name = "Client"

    def test_custom_mapper_missing(self):
        """The mapper Custom, implemented by no module: a configuration error."""
        with self.assertRaisesRegex(EdiConfigurationError, r"no module implements it \(edi.object._edi_mapper\)"):
            self.integration_in._edi_map_content(EdiContent({"1": {"operation": "write", "values": {}}}))
        self.assertIn("edi.integration._edi_map_out", str(self.integration_out._edi_no_mapper()))


@tagged("post_install", "-at_install")
class TestEdiIntegrationQueue(EdiIntegrationCommon):
    def test_crons(self):
        """A scheduled trigger is a scheduled action of the integration, queuing a collect with its options."""
        integration = self.integration_in
        self.assertFalse(integration.operational, "no trigger")
        integration.write(
            {
                "trigger_schedule": True,
                "priority": 7,
                "cron_ids": [
                    Command.create(
                        {"interval_number": 2, "interval_type": "hours", "trigger_options_text": '{"days": 1}'}
                    )
                ],
            }
        )
        cron = integration.cron_ids
        self.assertEqual(cron.model_id.model, "edi.integration")
        self.assertEqual(cron.code, f"model.browse({integration.id})._edi_cron_trigger()")
        self.assertEqual(cron.name, "EDI: Import Customers")
        self.assertEqual(cron.trigger_options, {"days": 1})
        self.assertTrue(integration.operational)

        with patch.object(self.registry["ir.cron"], "_trigger"):
            integration.with_context(cron_id=cron.id)._edi_cron_trigger()
            integration.with_context(cron_id=cron.id)._edi_cron_trigger()
        sync = self.syncs(integration)
        self.assertEqual(len(sync), 1, "one collect waiting at a time")
        self.assertEqual((sync.trigger, sync.trigger_options, sync.priority), ("schedule", {"days": 1}, 7))

        integration.name = "Import Clients"
        self.assertEqual(cron.name, "EDI: Import Clients")
        cron.active = False
        integration.invalidate_recordset(["operational"])
        self.assertFalse(integration.operational, "no active scheduled action")
        with self.assertRaisesRegex(ValidationError, "JSON object"):
            cron.trigger_options_text = "[1]"
        with self.assertRaisesRegex(ValidationError, "must be JSON"):
            cron.trigger_options_text = "{oops"

    def test_run_now_priority(self):
        """Run Now queues with the highest priority, inherited by the children."""
        self.integration_in.write({"priority": 7, "use_queue": True})
        scheduled = self.integration_in._edi_request_collect("schedule")
        self.assertEqual(scheduled.priority, 7)
        with patch.object(self.registry["ir.cron"], "_trigger") as trigger:
            self.integration_in.action_run()
        trigger.assert_called_with()
        self.assertEqual((len(self.syncs(self.integration_in)), scheduled.priority), (1, 0), "raised to the highest")

        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        other = self.integration_out._edi_request_collect("schedule")  # priority 10
        Sync = self.env["edi.synchronization"]
        self.assertEqual(Sync._edi_take_next(), scheduled, "the highest priority first")
        self.integration_in._edi_run(scheduled)
        self.assertEqual(scheduled.child_ids.priority, 0)
        self.assertEqual(Sync._edi_take_next(), scheduled.child_ids)
        self.assertEqual(other.state, "pending")

    def test_recover_running(self):
        sync = self.integration_in._edi_request_collect("manual")
        sync.write({"state": "running", "start_date": fields.Datetime.now() - timedelta(days=1)})
        self.env["edi.synchronization"]._edi_recover_running()
        self.assertEqual(sync.state, "pending")

    def test_cancel(self):
        self.integration_in.use_queue = True
        self.patch_transport([self.message(_customers({"id": 1, "name": "Alice"}))])
        sync = self.collect(self.integration_in)
        sync.child_ids.action_cancel()
        self.assertEqual((sync.child_ids.state, sync.state), ("cancelled", "error"))

    def test_vacuum(self):
        integration = self.integration_in
        integration.write({"keep_done_days": 7, "keep_failed_days": 60})
        Sync = self.env["edi.synchronization"]
        now = fields.Datetime.now()
        done, failed, pending = Sync.create(
            [{"integration_id": integration.id, "step": "process", "mode": "one_step"} for _i in range(3)]
        )
        done.write({"state": "done", "end_date": now})
        failed.write({"state": "error", "end_date": now})
        with freeze_time(now + timedelta(days=8)):
            Sync._gc_synchronizations()
        self.assertEqual((done.exists(), failed.exists(), pending.exists()), (Sync, failed, pending))
        with (
            freeze_time(now + timedelta(days=61)),
            patch.object(self.registry["edi.integration"], "_edi_archive", side_effect=ValueError("no folder")),
            mute_logger("odoo.addons.edi_base.models.edi_synchronization"),
        ):
            Sync._gc_synchronizations()
        self.assertTrue(failed.exists(), "not archived: kept")
        with freeze_time(now + timedelta(days=61)):
            Sync._gc_synchronizations()
        self.assertEqual((failed.exists(), pending.exists()), (Sync, pending), "the pending ones are never removed")

    def test_vacuum_archive_failure(self):
        """An integration whose archive fails keeps its synchronizations, even a full batch of them, without
        blocking the vacuum of the others."""
        Sync = self.env["edi.synchronization"]
        now = fields.Datetime.now()
        kept, removed = Sync.create(
            [
                {"integration_id": integration.id, "step": "process", "mode": "one_step"}
                for integration in (self.integration_in, self.integration_out)
            ]
        )
        (kept | removed).write({"state": "done", "end_date": now})

        def archive(integration, synchronizations):
            if integration == self.integration_in:
                raise ValueError("no folder")

        with (
            freeze_time(now + timedelta(days=30)),
            patch("odoo.addons.edi_base.models.edi_synchronization.GC_LIMIT", 1),
            patch.object(self.registry["edi.integration"], "_edi_archive", autospec=True, side_effect=archive),
            mute_logger("odoo.addons.edi_base.models.edi_synchronization"),
        ):
            self.assertEqual(Sync._gc_synchronizations(), (1, True))
        self.assertEqual((kept.exists(), removed.exists()), (kept, Sync))


@tagged("post_install", "-at_install")
class TestEdiIntegrationOut(EdiIntegrationCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partners = cls.env["res.partner"].create(
            [{"name": f"Partner {i}", "ref": f"TEST{i:03}"} for i in range(120)]
        )

    def _sent_names(self, sent):
        return [[data["name"] for data in json.loads(raw)] for _location, raw, _name in sent]

    def test_batches(self):
        self.integration_out.write({"queue_batch_size": 50})
        sent = self.patch_transport()
        sync = self.collect(self.integration_out)
        self.assertEqual((sync.mode, sync.item_count), ("two_steps", 120))
        self.assertEqual(sync.child_ids.sorted("id").mapped("record_count"), [50, 50, 20])
        commits = self.dispatch()
        self.assertEqual([len(names) for names in self._sent_names(sent)], [50, 50, 20], "no limit per call")
        self.assertEqual(commits, [1, 1, 1], "one commit per synchronization")
        self.assertEqual(sync.state, "done")
        self.assertEqual(self.customer._get_external_ids(self.partners[:1]), {self.partners[0].id: "TEST000"})

        # sent again: the records never sent only
        new = self.env["res.partner"].create({"name": "New", "ref": "TEST999"})
        self.integration_out.collect_scope = "new"
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(json.loads(sent[-1][1]), [{"id": "TEST999", "name": "New"}])
        self.assertEqual(self.customer._get_external_ids(new), {new.id: "TEST999"})

    def test_no_remote_object(self):
        """Outgoing without remote object: the records are sent, not linked."""
        self.integration_out.write({"object_id": False, "domain": "[('ref', '=', 'TEST000')]"})
        sent = self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(len(sent), 1)
        self.assertFalse(self.customer.link_ids)
        with self.assertRaisesRegex(ValidationError, "needs a remote object"):
            self.integration_out.collect_scope = "new"

    def test_remote_object_chosen_by_mapper(self):
        """The mapper links each record in the remote object it chooses."""
        person = self.env["edi.object"].create({"name": "Person", "connection_id": self.connection.id})
        self.map_out = lambda integration, records: [
            ({"id": r.ref, "name": r.name}, "Person" if r.ref == "TEST001" else integration.env["edi.object"])
            for r in records
        ]
        self.integration_out.domain = "[('ref', 'in', ('TEST000', 'TEST001'))]"
        self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(person._get_external_ids(self.partners[1]), {self.partners[1].id: "TEST001"})
        self.assertFalse(self.customer.link_ids, "an empty remote object: not linked")
        self.assertFalse(person._get_external_ids(self.partners[0]))

    def test_integration_batch_size(self):
        """Synchronizations of 100 records, sent 30 per call."""
        self.integration_out.write({"queue_batch_size": 100, "integration_batch_size": 30})
        sent = self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual([len(names) for names in self._sent_names(sent)], [30, 30, 30, 10, 20])

    def test_queued_once(self):
        self.patch_transport()
        self.collect(self.integration_out)
        self.collect(self.integration_out)
        self.assertEqual(len(self.queued(self.integration_out)), 120, "a record waits once")

    def test_enqueue_fills_the_open_synchronization(self):
        self.integration_out.queue_batch_size = 2
        self.patch_transport()
        with patch.object(self.registry["ir.cron"], "_trigger") as trigger:
            for partner in self.partners[:3]:
                self.integration_out._edi_enqueue(partner)
        trigger.assert_called_with()
        syncs = self.syncs(self.integration_out)
        self.assertEqual(syncs.mapped("record_count"), [2, 1])
        self.assertEqual(set(syncs.mapped("trigger")), {"code"})

    def test_failing_record(self):
        """A record failing to be converted is isolated, the others of its synchronization are sent."""
        self.integration_out.write({"queue_batch_size": 50, "max_attempts": 1})
        self.partners[1].name = "Broken"
        sent = self.patch_transport()
        self.collect(self.integration_out)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            self.dispatch()
        self.assertEqual(len(self._sent_names(sent)[0]), 49, "the 49 other records")
        failed = self.syncs(self.integration_out, state="error")
        self.assertEqual(failed.res_ids, [self.partners[1].id])
        self.assertEqual(failed.parent_id.state, "partial")
        self.assertIn("Cannot send Broken", failed.error)

    def test_call_refused_by_halves(self):
        """A call refused as a whole is made again by halves: only the faulty record fails."""
        refs = [f"TEST{i:03}" for i in range(8)]
        self.integration_out.write({"domain": f"[('ref', 'in', {refs})]", "max_attempts": 1})
        self.partners[5].name = "Reject"

        def refuse(path, raw):
            if b"Reject" in raw:
                return EdiTransportError("400 Bad Request", b'{"error": "Reject is refused"}', status=400)
            return None

        sent = self.patch_transport(send_errors=refuse)
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(
            self._sent_names(sent), [[f"Partner {i}" for i in range(4)], ["Partner 4"], ["Partner 6", "Partner 7"]]
        )
        failed = self.syncs(self.integration_out, state="error")
        self.assertEqual(failed.res_ids, [self.partners[5].id])
        self.assertIn('{"error": "Reject is refused"}', failed.parent_id.log_ids.details)

    def test_transient_error(self):
        """The remote system stops answering: the records not sent wait, without counting an attempt."""
        self.integration_out.write({"queue_batch_size": 120, "integration_batch_size": 50, "max_attempts": 1})
        errors = [None, EdiTransportError("503 Service Unavailable", status=503)]
        sent = self.patch_transport(send_errors=lambda path, raw: errors.pop(0) if errors else None)
        collect = self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(len(sent), 1, "the first call went through")
        process = collect.child_ids
        postponed = process.child_ids
        self.assertEqual((process.state, process.done_count), ("waiting", 50))
        self.assertEqual((postponed.state, postponed.attempts, postponed.record_count), ("pending", 0, 70))
        postponed.next_attempt = False
        self.dispatch()
        self.assertEqual((postponed.state, process.state, collect.state), ("done", "done", "done"))
        self.assertEqual(len(sent), 3)

    def test_one_record_per_call(self):
        self.customer._link([(self.partners[0], "C0")])
        self.integration_out.write(
            {
                "integration_batch_size": 1,
                "path": "customers/{external_id}",
                "http_method": "put",
                "domain": "[('ref', 'in', ('TEST000', 'TEST001'))]",
                "max_attempts": 1,
            }
        )
        sent = self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertEqual(
            [(path, json.loads(raw)) for path, raw, _name in sent],
            [("customers/C0", {"id": "TEST000", "name": "Partner 0"})],
            "one record: sent as an object",
        )
        self.assertIn("has no external ID yet", self.syncs(self.integration_out, state="error").error)
        self.assertEqual(self.customer._get_external_ids(self.partners[0]), {self.partners[0].id: "TEST000"})

    def test_files(self):
        if "ftp" not in dict(self.env["edi.connection"]._fields["transport"].selection):
            self.skipTest("no file based transport installed")
        self.connection.write({"transport": "ftp", "url": "ftp://ftp.example.com/edi"})
        self.integration_out.write(
            {"file_name": "{integration}_{date}.{ext}", "domain": "[('ref', '=', 'TEST000')]"}
        )
        sent = self.patch_transport()
        with freeze_time("2026-10-21 12:00:00"):
            self.collect(self.integration_out)
            self.dispatch()
        self.assertEqual(
            sent,
            [("customers", b'[{"id": "TEST000", "name": "Partner 0"}]', "Export_Customers_20261021-120000-000000.json")],
        )

    def test_deleted_record(self):
        self.integration_out.domain = "[('ref', '=', 'TEST000')]"
        sent = self.patch_transport()
        sync = self.collect(self.integration_out)
        self.partners[0].unlink()
        self.dispatch()
        self.assertFalse(sent)
        self.assertEqual(sync.child_ids.state, "done")
        self.assertIn("do not exist anymore", sync.child_ids.log_ids.message)

    def test_run_now(self):
        """Run Now only queues a collect: the queue manager runs it."""
        sent = self.patch_transport()
        self.integration_out.domain = "[('ref', '=', 'TEST000')]"
        with patch.object(self.registry["ir.cron"], "_trigger") as trigger:
            self.integration_out.action_run()
        trigger.assert_called_once_with()
        sync = self.syncs(self.integration_out)
        self.assertEqual((sync.step, sync.state, sync.priority, sync.trigger), ("collect", "pending", 0, "manual"))
        self.assertFalse(sent, "nothing done in the transaction of the trigger")
        self.dispatch()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sync.state, "done")

    def test_collect_scope(self):
        self.assertEqual(self.integration_out.collect_scope, "domain")
        self.assertEqual(self.integration_in.collect_scope, "fetch")
        with self.assertRaisesRegex(ValidationError, "not available in this direction"):
            self.integration_out.collect_scope = "fetch"
        with self.assertRaisesRegex(ValidationError, "only with the endpoint of a record"):
            self.integration_in.collect_scope = "linked"

    def test_invalid_domain(self):
        with self.assertRaisesRegex(ValidationError, "domain of integration"):
            self.integration_out.domain = "[('no_such_field', '=', 1)]"

    def test_format_error_on_send(self):
        loop = {}
        loop["loop"] = loop
        self.map_out = lambda integration, records: [{"id": r.ref, "loop": loop} for r in records]
        self.integration_out.write({"domain": "[('ref', '=', 'TEST000')]", "max_attempts": 1})
        self.patch_transport()
        self.collect(self.integration_out)
        self.dispatch()
        self.assertIn("Circular reference", self.syncs(self.integration_out, state="error", step="process").error)
        self.assertIsInstance(EdiFormatError("x"), ValueError)

    def test_server_errors_pause(self):
        """Server errors in a row pause the integration; while paused, one try an hour; a success resumes it."""
        integration = self.integration_in
        integration.max_server_errors = 2

        def receive(path):
            raise EdiTransportError("503 Service Unavailable", status=503)

        self.patch_transport(receive)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(integration)
            self.assertEqual((sync.state, sync.attempts, integration.server_error_count), ("pending", 0, 1))
            self.assertFalse(integration.paused_date)
            sync.next_attempt = False
            self.dispatch()
        self.assertEqual((sync.state, sync.attempts, integration.server_error_count), ("pending", 0, 2))
        self.assertTrue(integration.paused_date)
        self.assertTrue(integration.next_probe)
        notice = integration.message_ids[:1]
        self.assertIn("Paused after 2 server errors", notice.body)
        self.assertIn(self.env.ref("base.user_admin").partner_id, notice.partner_ids)

        # paused: not run, even when due
        sync.next_attempt = False
        self.assertEqual(self.dispatch(), [])
        self.assertEqual(sync.state, "pending")

        # the try of the hour: the server is back
        self.patch_transport([self.message(json.dumps({"data": []}))])
        integration.next_probe = fields.Datetime.now() - timedelta(minutes=1)
        self.dispatch()
        self.assertEqual(sync.state, "done")
        self.assertFalse(integration.paused_date)
        self.assertEqual(integration.server_error_count, 0)

    def test_server_error_500(self):
        """A 500 may come from the request: it counts an attempt, and no server error."""
        self.integration_in.max_attempts = 3

        def receive(path):
            raise EdiTransportError("500 Internal Server Error", status=500)

        self.patch_transport(receive)
        with mute_logger("odoo.addons.edi_base.models.edi_integration"):
            sync = self.collect(self.integration_in)
        self.assertEqual((sync.state, sync.attempts), ("pending", 1))
        self.assertEqual(self.integration_in.server_error_count, 0)

    def test_resume(self):
        self.integration_in.write(
            {"paused_date": fields.Datetime.now(), "next_probe": fields.Datetime.now(), "server_error_count": 5}
        )
        self.integration_in.action_resume()
        self.assertRecordValues(self.integration_in, [{"paused_date": False, "next_probe": False, "server_error_count": 0}])
