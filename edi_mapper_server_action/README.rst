========================
edi_mapper_server_action
========================

The *Server Action* mapper of the EDI integrations: a server action (type *Execute Code*, on the model of
the integration) converts the data. Choose *Server Action* in the field *Mapper* of an integration, then
the server action.

-   Incoming, run once per batch, with the records received in ``env.context["edi_content"]``
    (``{external_id: {"operation": "write", "values": {...}}}``) and the records already linked in
    ``env.context["edi_linked"]`` (``{external_id: record ID}``; ``env.context["edi_links"]``: all the
    links, ``{external_id: [model, ID]}``). Set ``action`` to what to do: ``{external_id: (0, {values})}``
    to create, ``(1, [id], {values})`` to update, ``(3, [id])`` to delete, ``("method", [id],
    {arguments})`` to call a method. The options of the scheduled action are in
    ``env.context["edi_trigger_options"]``::

        todo = {}
        linked = env.context["edi_linked"]
        for external_id, entry in env.context["edi_content"].items():
            vals = {"name": entry["values"]["name"]}
            if external_id in linked:
                todo[external_id] = (1, [linked[external_id]], vals)
            else:
                todo[external_id] = (0, vals)
        action = todo

-   Outgoing, run on the records of a synchronization (``records``): set ``action`` to a list of dicts, one
    per record, in the same order (or ``(dict, remote object)`` to link a record in another remote object
    than the one of the integration)::

        action = [{"id": record.ref, "name": record.name} for record in records]

Without this module, the conversion is written in Python (mapper *Custom*), see the developer guide.
