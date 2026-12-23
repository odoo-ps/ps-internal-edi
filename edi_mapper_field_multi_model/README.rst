=====================================
EDI Field Mapping: Multiple Models
=====================================

With ``edi_mapper_field``, every mapping line writes the model of the integration. With this module, each
line has its own **Odoo Model**, so one received record can write several records: e.g. an order whose
customer fields go to a contact and the other fields to a sale order.

-   A new line takes the model of the last line changed, so mapping a second model means choosing it once.
-   The model of the integration is hidden for the field mapping: when the module is installed, the
    existing lines get the model of their integration.
-   **Linked By** (tab *Mapping*): for each model, the remote object and the **External ID Path** of its
    records in the received record (``customer.id``). A model not listed is linked to the external ID of
    the received record, in the remote object of the integration; two models cannot be linked the same way.
-   A received record without a value at the external ID path of a model writes nothing in that model.
-   Keys, value maps and the other options of the lines work model by model. A deletion (``unlink``) or a
    method call applies to the record of the first model only.
