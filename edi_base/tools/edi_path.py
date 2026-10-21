# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Dotted paths in the data exchanged with remote systems, whatever their format.

``customer.vat`` is ``data["customer"]["vat"]``, ``lines.0.qty`` is ``data["lines"][0]["qty"]``.
"""


def is_empty(value):
    """No value: ``None``, ``False`` or ``""`` (but ``0`` is a value, e.g. an external ID)."""
    return value is None or value is False or value == ""


def get_path(data, path, default=None):
    """Value at ``path`` in ``data``, ``default`` if there is none. An empty path is ``data`` itself."""
    if not path:
        return data
    value = data
    for key in path.split("."):
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            return default
    return value


def set_path(data, path, value):
    """Set ``value`` at ``path`` in the dict ``data``, creating the intermediate dicts.

    :return: ``data``
    """
    *parents, last = path.split(".")
    target = data
    for key in parents:
        target = target.setdefault(key, {})
    target[last] = value
    return data
