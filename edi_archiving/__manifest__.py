{
    "name": "Odoo PS EDI Archiving",
    "version": "20.0.1.0.0",
    "license": "OEEL-1",
    "summary": "Archive the synchronizations in the Documents app before they are removed",
    "category": "Tools",
    "website": "https://www.odoo.com",
    "author": "Odoo PS",
    "depends": ["edi_base", "documents"],
    "data": ["views/edi_integration_views.xml"],
    "installable": True,
    "cloc_exclude": ["**/*"],
}
