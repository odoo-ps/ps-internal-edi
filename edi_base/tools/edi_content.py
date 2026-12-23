# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo.fields import Command

CONTENT_OPERATIONS = ("write", "unlink", "command")


class EdiContent(dict):
    """Records received from a remote system, by external ID: what a parser makes of a message, and what a
    process synchronization holds (its batch).

    ``{external_id: {"operation": "write" | "unlink" | "command", "values": dict | None}}``

    - ``write``: create or update the record (the mapper decides which, with the links);
    - ``unlink``: delete it;
    - ``command``: call a method, named in ``"command"``.

    ``values`` is ``None`` when the data of the record is still to be fetched (endpoint of a record). A dict,
    so that it is stored as is in the ``content`` of a synchronization (JSON).
    """

    @classmethod
    def from_external_ids(cls, external_ids):
        """Content of records whose data is to be fetched: ``write`` operations without values."""
        return cls((str(external_id), {"operation": "write", "values": None}) for external_id in external_ids)

    def add(self, external_id, values, operation="write", **extra):
        """Add a record; a record received twice is kept once, with its last values, at its last place."""
        key = str(external_id)
        self.pop(key, None)
        self[key] = {"operation": operation, "values": values, **extra}

    def invalid_keys(self):
        """The external IDs whose entry is not a valid operation."""
        return [
            key
            for key, entry in self.items()
            if not isinstance(entry, dict) or entry.get("operation") not in CONTENT_OPERATIONS
        ]

    def subset(self, keys):
        """The content of the records ``keys``, in their order."""
        return EdiContent((key, self[key]) for key in keys)

    def batches(self, size):
        """Split into contents of ``size`` records at most (0: one batch)."""
        items = list(self.items())
        size = size or len(items) or 1
        return [EdiContent(items[start : start + size]) for start in range(0, len(items), size)]


class EdiTodo(dict):
    """What to do in Odoo for each record of an :class:`EdiContent`: the output of a mapper.

    ``{external_id: operation}``, or a list of operations, an operation being one of::

        (Command.CREATE, {values})
        (Command.UPDATE, ids, {values})
        (Command.UNLINK, ids)
        ("method_name", ids, {keyword arguments})   # a public method of the model
        ("crm.lead", Command.CREATE, {values})      # any of them on another model than the default one

    A record of the content left out has nothing to do. A record the mapper cannot convert is failed with
    ``todo.fail(external_id, error)`` (an exception), without failing the other records of the batch. A mapper
    may return a plain dict of the same shape; the builders below are a convenience (each one adds an operation
    to the record)::

        todo = EdiTodo()
        todo.create("C42", {"name": "Acme"})
        todo.update("C43", partner.ids, {"name": "Beta"}, model="res.partner")
    """

    def add(self, external_id, operation):
        """Add an operation to the record (its operations are then a list)."""
        key = str(external_id)
        if key in self:
            self[key] = [*self.operations(key), tuple(operation)]
        else:
            self[key] = tuple(operation)

    def create(self, external_id, values, model=None):
        self.add(external_id, _with_model(model, (Command.CREATE, values)))

    def update(self, external_id, ids, values, model=None):
        self.add(external_id, _with_model(model, (Command.UPDATE, list(ids), values)))

    def unlink(self, external_id, ids, model=None):
        self.add(external_id, _with_model(model, (Command.UNLINK, list(ids))))

    def call(self, external_id, method, ids, kwargs=None, model=None):
        self.add(external_id, _with_model(model, (method, list(ids), kwargs or {})))

    def fail(self, external_id, error):
        """Fail the record with ``error`` (an exception): it is retried like a record failing to be written."""
        self[str(external_id)] = error

    def error(self, external_id):
        """The error the record was failed with, if any."""
        value = self.get(external_id)
        return value if isinstance(value, Exception) else None

    def operations(self, external_id):
        """The operations of a record: one operation, or a list of them."""
        value = self[external_id]
        if isinstance(value, (list, tuple)) and value and isinstance(value[0], (list, tuple)):
            return list(value)
        return [value]


def _with_model(model, operation):
    return (model, *operation) if model else operation
