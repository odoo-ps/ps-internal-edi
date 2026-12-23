{
    "name": "Odoo PS EDI Field Mapping: Multiple Models",
    "version": "20.0.1.0.0",
    "license": "OEEL-1",
    "summary": "Map the fields of one received record to several Odoo models",
    "category": "Tools",
    "website": "https://www.odoo.com",
    "author": "Odoo PS",
    "depends": ["edi_mapper_field"],
    "data": [
        "security/ir.access.csv",
        "views/edi_integration_views.xml",
    ],
    "post_init_hook": "_post_init_hook",
    "installable": True,
    "cloc_exclude": ["**/*"],
}
