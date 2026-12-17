# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
from odoo import fields, models

from odoo.addons.sms_wayvz.tools import wayvz_core as core
from odoo.addons.sms_wayvz.tools.sms_api import SmsApiWayvz


class ResCompany(models.Model):
    _inherit = 'res.company'

    sms_wayvz_enabled = fields.Boolean(
        'Send SMS through WAYVZ',
        help='When set, every SMS this company sends (notifications, SMS marketing, mass SMS) '
             'goes through WAYVZ instead of Odoo IAP.')
    sms_wayvz_api_key = fields.Char('WAYVZ API key', groups='base.group_system', copy=False)
    sms_wayvz_sender = fields.Char(
        'WAYVZ sender name', copy=False,
        help='Up to 11 letters or digits, or a number of up to 15 digits. '
             'Use a sender name registered on your WAYVZ account.')
    sms_wayvz_webhook_secret = fields.Char('WAYVZ webhook secret', groups='base.group_system', copy=False)
    sms_wayvz_base_url = fields.Char('WAYVZ base URL', default=core.DEFAULT_BASE_URL)

    def _get_sms_api_class(self):
        self.ensure_one()
        if self.sms_wayvz_enabled:
            return SmsApiWayvz
        return super()._get_sms_api_class()

    def _sms_wayvz_delivery_url(self):
        """Public URL WAYVZ posts delivery reports to for this company."""
        self.ensure_one()
        return '%s/sms_wayvz/status/%d' % ((self.get_base_url() or '').rstrip('/'), self.id)
