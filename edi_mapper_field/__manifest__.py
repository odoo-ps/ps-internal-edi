{
    "name": "Odoo PS EDI Field Mapping",
    "version": "20.0.1.0.0",
    "license": "OEEL-1",
    "summary": "Map received values to the fields of Odoo records, without code",
    "category": "Tools",
    "website": "https://www.odoo.com",
    "author": "Odoo PS",
    "depends": ["edi_base"],
    "data": [
        "security/ir.access.csv",
        "views/edi_integration_views.xml",
    ],
    "installable": True,
    "cloc_exclude": ["**/*"],
}
