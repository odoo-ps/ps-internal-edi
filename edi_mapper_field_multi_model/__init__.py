# Part of Odoo. See LICENSE file for full copyright and licensing details.
from . import models


def _post_init_hook(env):
    """The existing mapping lines write the model of their integration."""
    for line in env["edi.field.mapping"].search([("model_id", "=", False)]):
        line.model_id = line.integration_id.model_id
