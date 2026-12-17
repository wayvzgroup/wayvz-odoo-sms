# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
import logging

import requests

from odoo import _
from odoo.addons.sms.tools.sms_api import SmsApiBase

from . import wayvz_core as core

_logger = logging.getLogger(__name__)

SEND_TIMEOUT = 20
TEST_TIMEOUT = 10


class SmsApiWayvz(SmsApiBase):
    """Odoo SMS API implementation that sends through WAYVZ.

    Plugs in the same way as Odoo's own sms_twilio addon: the company returns
    this class from res.company._get_sms_api_class(), and sms.sms._split_by_api()
    hands it the SMS of companies that have WAYVZ switched on. Odoo then calls
    _send_sms_batch() and processes the returned list of results with
    SmsSms._send_with_api().
    """

    PROVIDER_TO_SMS_FAILURE_TYPE = SmsApiBase.PROVIDER_TO_SMS_FAILURE_TYPE | core.PROVIDER_TO_SMS_FAILURE_TYPE

    def __init__(self, env, account=None):
        # Odoo 18 SmsApiBase takes (env, account=None), Odoo 17 takes (env).
        super().__init__(env)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def _wayvz_company(self):
        return (self.company or self.env.company).sudo()

    @staticmethod
    def _wayvz_headers(api_key):
        return {
            'Authorization': 'Bearer %s' % api_key.strip(),
            'Accept': 'application/json',
            'User-Agent': 'WAYVZ-Odoo/1.0',
        }

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def _wayvz_post(self, session, url, api_key, body):
        """POST one request body. Returns (status_code or None, payload or None)."""
        try:
            response = session.post(url, json=body, headers=self._wayvz_headers(api_key), timeout=SEND_TIMEOUT)
        except requests.exceptions.RequestException as e:
            _logger.warning('WAYVZ SMS: request failed: %s', e)
            return None, None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return response.status_code, payload

    def _send_sms_batch(self, messages, delivery_reports_url=False):
        """Send a batch of SMS through WAYVZ.

        See SmsApi._send_sms_batch in addons/sms/tools/sms_api.py for the format of
        `messages` and of the returned list. `delivery_reports_url` points at Odoo's
        IAP route and is ignored: WAYVZ reports go to /sms_wayvz/status/<company id>.
        """
        company = self._wayvz_company()
        all_numbers = [info for message in messages for info in (message.get('numbers') or [])]
        api_key = (company.sms_wayvz_api_key or '').strip()
        sender = (company.sms_wayvz_sender or '').strip()
        if not api_key or not core.is_valid_sender(sender):
            reason = (_('No WAYVZ API key is set. Add it in Settings > General Settings > SMS.') if not api_key
                      else _('The WAYVZ sender name is missing or invalid: up to 11 letters or digits, '
                             'or a number of up to 15 digits.'))
            return [{'uuid': info['uuid'], 'state': core.STATE_ACCOUNT, 'failure_reason': reason}
                    for info in all_numbers]

        delivery_url = company._sms_wayvz_delivery_url() if company.sms_wayvz_webhook_secret else None
        # SMS from an SMS Marketing campaign (sms.sms.mailing_id, added by mass_mailing_sms) is sent
        # as marketing so each country's sending hours and opt-out rules apply; the rest is transactional.
        marketing_uuids = self._wayvz_marketing_uuids([info['uuid'] for info in all_numbers])
        marketing, transactional = core.split_by_uuid(messages, marketing_uuids)
        bodies, results, id_map = core.build_requests(transactional, sender, delivery_url=delivery_url)
        if marketing:
            m_bodies, m_results, m_id_map = core.build_requests(
                marketing, sender, delivery_url=delivery_url, message_type='marketing')
            bodies += m_bodies
            results += m_results
            id_map.update(m_id_map)
        url = core.normalize_base_url(company.sms_wayvz_base_url) + '/v1/messages'

        session = requests.Session()
        for body in bodies:
            status_code, payload = self._wayvz_post(session, url, api_key, body)
            if status_code != 202:
                _logger.info('WAYVZ SMS: request of %s SMS refused with HTTP %s', len(core.body_message_ids(body)), status_code)
            results.extend(core.parse_send_response(status_code, payload, body, id_map))
        return results

    def _wayvz_marketing_uuids(self, uuids):
        """Return the uuids of SMS that belong to an SMS Marketing mailing."""
        sms_model = self.env['sms.sms'].sudo()
        if not uuids or 'mailing_id' not in sms_model._fields:
            return set()
        records = sms_model.search([('uuid', 'in', uuids), ('mailing_id', '!=', False)])
        return set(records.mapped('uuid'))

    def _get_sms_api_error_messages(self):
        error_dict = super()._get_sms_api_error_messages()
        error_dict.update({
            core.STATE_SERVER_ERROR: _('WAYVZ could not accept the SMS right now. It can be resent.'),
            core.STATE_WRONG_NUMBER: _("The number you're trying to reach is not correctly formatted."),
            core.STATE_NUMBER_MISSING: _('The SMS has no phone number.'),
            core.STATE_CREDIT: _('Your WAYVZ prepaid balance is too low. Top up, then resend.'),
            core.STATE_ACCOUNT: _('The WAYVZ account refused the request. Check the API key, sender name and IP allowlist.'),
            core.STATE_COUNTRY: _('This destination is not covered on your WAYVZ account.'),
            core.STATE_TEXT: _('The text cannot be sent: it is empty or longer than 1600 characters.'),
        })
        return error_dict

    # ------------------------------------------------------------------
    # Connection test
    # ------------------------------------------------------------------

    def _wayvz_test_connection(self):
        """GET /v1/messages?limit=1. Returns (ok: bool, message: str)."""
        company = self._wayvz_company()
        api_key = (company.sms_wayvz_api_key or '').strip()
        if not api_key:
            return False, _('Add a WAYVZ API key first.')
        url = core.normalize_base_url(company.sms_wayvz_base_url) + '/v1/messages'
        try:
            response = requests.get(url, params={'limit': 1}, headers=self._wayvz_headers(api_key), timeout=TEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return False, _('WAYVZ could not be reached: %s', e)
        if response.status_code == 200:
            mode = _('sandbox key: messages are simulated, never sent or charged') if core.is_sandbox_key(api_key) \
                else _('live key')
            return True, _('Connected to WAYVZ (%s).', mode)
        try:
            error = (response.json() or {}).get('error') or {}
        except ValueError:
            error = {}
        detail = error.get('message') or error.get('code') or ''
        if response.status_code == 401:
            return False, _('WAYVZ did not accept this API key. %s', detail)
        if response.status_code == 403:
            return False, _('WAYVZ refused the request (HTTP 403). If your account uses an IP allowlist, '
                            'add this server. %s', detail)
        return False, _('WAYVZ answered HTTP %(status)s. %(detail)s', status=response.status_code, detail=detail)
