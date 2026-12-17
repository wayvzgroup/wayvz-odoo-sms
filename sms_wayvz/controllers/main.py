# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
import json
import logging

from odoo.http import Controller, request, route

from odoo.addons.sms_wayvz.tools import wayvz_core as core

_logger = logging.getLogger(__name__)


class SmsWayvzController(Controller):

    @route('/sms_wayvz/status/<int:company_id>', type='http', auth='public', methods=['POST'], csrf=False,
           save_session=False)
    def wayvz_delivery_report(self, company_id, **kwargs):
        """Receive WAYVZ delivery reports (x-webhooks.deliveryReport in the WAYVZ OpenAPI spec).

        The signature is checked against the raw body before anything is read from it:
        X-Wayvz-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">.
        """
        company = request.env['res.company'].sudo().browse(company_id).exists()
        if not company or not company.sms_wayvz_enabled or not company.sms_wayvz_webhook_secret:
            _logger.warning('WAYVZ SMS: delivery report for company %s, which has no WAYVZ webhook secret', company_id)
            return request.make_response('Not found', status=404)

        raw_body = request.httprequest.get_data(cache=True)
        header = request.httprequest.headers.get('X-Wayvz-Signature', '')
        if not core.verify_signature(company.sms_wayvz_webhook_secret, header, raw_body):
            _logger.warning('WAYVZ SMS: delivery report with a missing, wrong or old signature (company %s)', company_id)
            return request.make_response('Invalid signature', status=401)

        try:
            payload = json.loads(raw_body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            _logger.warning('WAYVZ SMS: delivery report body is not JSON (company %s)', company_id)
            return request.make_response('Bad request', status=400)

        pairs = core.extract_reports(payload)
        matched = request.env['sms.sms'].sudo()._sms_wayvz_process_reports(pairs)
        _logger.info('WAYVZ SMS: %s delivery report(s) received, %s matched', len(pairs), matched)
        # 200 also for reports we do not know, so WAYVZ does not keep retrying them.
        return request.make_response('OK', headers=[('Content-Type', 'text/plain')], status=200)
