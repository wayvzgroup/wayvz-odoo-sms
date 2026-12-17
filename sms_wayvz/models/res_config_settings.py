# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
from odoo import api, fields, models

from odoo.addons.sms_wayvz.tools import wayvz_core as core
from odoo.addons.sms_wayvz.tools.sms_api import SmsApiWayvz


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sms_wayvz_enabled = fields.Boolean(related='company_id.sms_wayvz_enabled', readonly=False)
    sms_wayvz_api_key = fields.Char(related='company_id.sms_wayvz_api_key', readonly=False)
    sms_wayvz_sender = fields.Char(related='company_id.sms_wayvz_sender', readonly=False)
    sms_wayvz_webhook_secret = fields.Char(related='company_id.sms_wayvz_webhook_secret', readonly=False)
    sms_wayvz_base_url = fields.Char(related='company_id.sms_wayvz_base_url', readonly=False)
    sms_wayvz_is_sandbox = fields.Boolean(compute='_compute_sms_wayvz_is_sandbox')

    @api.depends('sms_wayvz_api_key')
    def _compute_sms_wayvz_is_sandbox(self):
        for settings in self:
            settings.sms_wayvz_is_sandbox = core.is_sandbox_key(settings.sms_wayvz_api_key)

    def action_sms_wayvz_test_connection(self):
        self.ensure_one()
        company = self.company_id
        sms_api = SmsApiWayvz(self.env)
        sms_api._set_company(company)
        ok, message = sms_api._wayvz_test_connection()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'WAYVZ',
                'message': message,
                'type': 'success' if ok else 'danger',
                'sticky': not ok,
            },
        }
