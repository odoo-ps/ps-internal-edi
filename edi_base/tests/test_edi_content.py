# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo.fields import Command
from odoo.tests import BaseCase, tagged

from ..tools import EdiContent, EdiTodo


@tagged("post_install", "-at_install")
class TestEdiContent(BaseCase):
    def test_content(self):
        content = EdiContent()
        content.add(1, {"name": "A"})
        content.add("2", {"name": "B"})
        content.add("1", {"name": "A2"})
        self.assertEqual(list(content), ["2", "1"], "received twice: kept once, at its last place")
        self.assertEqual(content["1"], {"operation": "write", "values": {"name": "A2"}})
        self.assertEqual(content.invalid_keys(), [])
        content["3"] = {"operation": "merge"}
        self.assertEqual(content.invalid_keys(), ["3"])

    def test_content_batches(self):
        content = EdiContent.from_external_ids(["a", "b", "c"])
        self.assertEqual(content["a"], {"operation": "write", "values": None}, "data to fetch")
        batches = content.batches(2)
        self.assertEqual([list(batch) for batch in batches], [["a", "b"], ["c"]])
        self.assertIsInstance(batches[0], EdiContent)
        self.assertEqual([list(batch) for batch in content.batches(0)], [["a", "b", "c"]], "0: no limit")
        self.assertEqual(list(content.subset(["c", "a"])), ["c", "a"])

    def test_todo(self):
        todo = EdiTodo()
        todo.create("1", {"name": "A"})
        todo.update("2", [5], {"name": "B"}, model="res.partner")
        todo.unlink("2", [6])
        todo.call("3", "action_archive", [7])
        self.assertEqual(todo["1"], (Command.CREATE, {"name": "A"}))
        self.assertEqual(todo.operations("1"), [(Command.CREATE, {"name": "A"})], "one operation")
        self.assertEqual(
            todo.operations("2"),
            [("res.partner", Command.UPDATE, [5], {"name": "B"}), (Command.UNLINK, [6])],
            "several operations: a list",
        )
        self.assertEqual(todo["3"], ("action_archive", [7], {}))
        self.assertEqual(EdiTodo({"4": [[Command.UNLINK, [8]]]}).operations("4"), [[Command.UNLINK, [8]]], "from JSON")
