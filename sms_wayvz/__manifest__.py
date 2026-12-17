# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
{
    'name': 'WAYVZ SMS',
    'version': '18.0.1.0.0',
    'summary': 'Send every Odoo SMS through WAYVZ instead of Odoo IAP',
    'description': """
WAYVZ SMS gateway for Odoo
==========================
Makes WAYVZ the SMS provider for Odoo's standard SMS features: SMS marketing,
mass SMS, and the SMS notifications sent by Sales, Inventory, CRM and any other
app that uses Odoo's sms module. Delivery reports come back to Odoo and update
the message, the chatter notification and the SMS marketing statistics.
""",
    'author': 'WAYVZ',
    'maintainer': 'WAYVZ',
    'support': 'support@wayvzgroup.com',
    'website': 'https://api.wayvzgroup.com/docs',
    'category': 'Marketing/SMS',
    'depends': ['sms'],
    'data': [
        'security/ir.model.access.csv',
        'views/res_config_settings_views.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}
