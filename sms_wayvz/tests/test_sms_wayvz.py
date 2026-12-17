# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
import json
import time
from unittest.mock import MagicMock, patch

import requests

from odoo.addons.sms.tools.sms_api import SmsApi
from odoo.addons.sms_wayvz.tools import wayvz_core as core
from odoo.addons.sms_wayvz.tools.sms_api import SmsApiWayvz
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

NUMBER = '+971501234567'
SECRET = 'whsec_test_secret'


def _response(status_code, payload):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def _accept_all(url, json=None, headers=None, timeout=None):
    """Fake WAYVZ: 202, every destination PENDING."""
    results = [{
        'messageId': d['messageId'],
        'wayvzMessageId': '6f1c1f0e-0000-4000-8000-000000000000',
        'to': d['to'],
        'status': {'groupId': 1, 'groupName': 'PENDING', 'id': 26, 'name': 'PENDING_ACCEPTED'},
        'error': None,
        'smsCount': 1,
        'encoding': 'GSM7',
    } for m in json['messages'] for d in m['destinations']]
    return _response(202, {'bulkId': 'b-1', 'messages': results})


@tagged('post_install', '-at_install', 'sms_wayvz')
class TestSmsWayvz(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.sudo().write({
            'sms_wayvz_enabled': True,
            'sms_wayvz_api_key': 'sk_test_odoo_unit_tests',
            'sms_wayvz_sender': 'WAYVZ',
            'sms_wayvz_webhook_secret': SECRET,
            'sms_wayvz_base_url': 'https://api.wayvzgroup.com/',
        })
        cls.partner = cls.env['res.partner'].create({'name': 'WAYVZ test partner'})

    def _create_sms(self, count=1, body='Hello from Odoo'):
        return self.env['sms.sms'].sudo().create([
            {'number': NUMBER, 'body': body if count == 1 else '%s %s' % (body, i)} for i in range(count)
        ])

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def test_api_class_follows_company_setting(self):
        self.assertIs(self.company._get_sms_api_class(), SmsApiWayvz)
        self.company.sudo().sms_wayvz_enabled = False
        self.assertIs(self.company._get_sms_api_class(), SmsApi)

    def test_send_goes_to_wayvz(self):
        sms = self._create_sms()
        with patch.object(requests.Session, 'post', side_effect=_accept_all) as post:
            sms.send()
        self.assertEqual(post.call_count, 1)
        url = post.call_args.args[0]
        body = post.call_args.kwargs['json']
        headers = post.call_args.kwargs['headers']
        self.assertEqual(url, 'https://api.wayvzgroup.com/v1/messages')
        self.assertEqual(headers['Authorization'], 'Bearer sk_test_odoo_unit_tests')
        message = body['messages'][0]
        self.assertEqual(message['sender'], 'WAYVZ')
        self.assertEqual(message['content']['text'], 'Hello from Odoo')
        destination = message['destinations'][0]
        self.assertEqual(destination['to'], '971501234567')
        self.assertEqual(core.uuid_from_message_id(destination['messageId']), sms.uuid)
        self.assertTrue(message['webhooks']['delivery']['url'].endswith('/sms_wayvz/status/%d' % self.company.id))
        self.assertEqual(sms.state, 'pending')
        self.assertFalse(sms.failure_type)

    def test_no_webhook_without_secret(self):
        self.company.sudo().sms_wayvz_webhook_secret = False
        sms = self._create_sms()
        with patch.object(requests.Session, 'post', side_effect=_accept_all) as post:
            sms.send()
        self.assertNotIn('webhooks', post.call_args.kwargs['json']['messages'][0])

    def test_batches_of_100_messages(self):
        sms = self._create_sms(count=150)
        with patch.object(requests.Session, 'post', side_effect=_accept_all) as post:
            sms.send()
        self.assertEqual(post.call_count, 2)
        sizes = sorted(len(call.kwargs['json']['messages']) for call in post.call_args_list)
        self.assertEqual(sizes, [50, 100])
        self.assertEqual(set(sms.mapped('state')), {'pending'})

    # ------------------------------------------------------------------
    # Errors
    # ------------------------------------------------------------------

    def test_rejected_destination(self):
        sms = self._create_sms()

        def reject(url, json=None, headers=None, timeout=None):
            d = json['messages'][0]['destinations'][0]
            return _response(202, {'messages': [{
                'messageId': d['messageId'], 'to': d['to'],
                'status': {'groupId': 5, 'groupName': 'REJECTED', 'name': 'REJECTED_DESTINATION'},
                'error': {'code': 'INVALID_DESTINATION', 'description': 'The destination number is not valid.',
                          'permanent': True},
            }]})

        with patch.object(requests.Session, 'post', side_effect=reject):
            sms.send(unlink_failed=False)
        self.assertEqual(sms.state, 'error')
        self.assertEqual(sms.failure_type, 'sms_number_format')

    def test_insufficient_balance(self):
        sms = self._create_sms(count=2)
        refused = _response(402, {'error': {'code': 'INSUFFICIENT_BALANCE', 'message': 'Top up.'}})
        with patch.object(requests.Session, 'post', return_value=refused):
            sms.send()
        self.assertEqual(set(sms.mapped('failure_type')), {'sms_credit'})

    def test_bad_key(self):
        sms = self._create_sms()
        refused = _response(401, {'error': {'code': 'UNAUTHORIZED', 'message': 'A valid API key is required.'}})
        with patch.object(requests.Session, 'post', return_value=refused):
            sms.send()
        self.assertEqual(sms.failure_type, 'sms_acc')

    def test_network_error(self):
        sms = self._create_sms()
        with patch.object(requests.Session, 'post', side_effect=requests.exceptions.ConnectionError('down')):
            sms.send()
        self.assertEqual(sms.state, 'error')
        self.assertEqual(sms.failure_type, 'sms_server')

    def test_missing_settings_never_call_api(self):
        self.company.sudo().sms_wayvz_api_key = False
        sms = self._create_sms()
        with patch.object(requests.Session, 'post') as post:
            sms.send()
        post.assert_not_called()
        self.assertEqual(sms.failure_type, 'sms_acc')

    # ------------------------------------------------------------------
    # Delivery reports
    # ------------------------------------------------------------------

    def _send_tracked(self):
        with patch.object(requests.Session, 'post', side_effect=_accept_all) as post:
            self.partner._message_sms('Your order has shipped', sms_numbers=[NUMBER])
        message_id = post.call_args.kwargs['json']['messages'][0]['destinations'][0]['messageId']
        uuid = core.uuid_from_message_id(message_id)
        tracker = self.env['sms.tracker'].sudo().search([('sms_uuid', '=', uuid)])
        self.assertTrue(tracker.mail_notification_id)
        self.assertEqual(tracker.mail_notification_id.notification_status, 'pending')
        return message_id, tracker.mail_notification_id

    def test_report_delivered(self):
        message_id, notification = self._send_tracked()
        payload = {'results': [{
            'messageId': message_id,
            'status': {'groupId': 3, 'groupName': 'DELIVERED', 'name': 'DELIVERED_TO_HANDSET'},
            'error': None,
        }]}
        matched = self.env['sms.sms']._sms_wayvz_process_reports(core.extract_reports(payload))
        self.assertEqual(matched, 1)
        self.assertEqual(notification.notification_status, 'sent')

    def test_report_rejected_bounces(self):
        message_id, notification = self._send_tracked()
        payload = {'results': [{
            'messageId': message_id,
            'status': {'groupId': 5, 'groupName': 'REJECTED', 'name': 'REJECTED_DESTINATION'},
            'error': {'code': 'INVALID_DESTINATION', 'description': 'Not a valid number.', 'permanent': True},
        }]}
        self.env['sms.sms']._sms_wayvz_process_reports(core.extract_reports(payload))
        self.assertEqual(notification.notification_status, 'bounce')
        self.assertEqual(notification.failure_type, 'sms_invalid_destination')
        self.assertEqual(notification.failure_reason, 'Not a valid number.')

    def test_report_unknown_message_ignored(self):
        payload = {'results': [{'messageId': 'someone-else-123', 'status': {'groupName': 'DELIVERED'}}]}
        self.assertEqual(self.env['sms.sms']._sms_wayvz_process_reports(core.extract_reports(payload)), 0)

    def test_signature_check(self):
        raw = json.dumps({'results': []}).encode()
        now = int(time.time())
        header = core.sign(SECRET, now, raw)
        self.assertTrue(core.verify_signature(SECRET, header, raw, now=now))
        self.assertFalse(core.verify_signature('wrong', header, raw, now=now))
        self.assertFalse(core.verify_signature(SECRET, header, raw, now=now + 301))

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def test_test_connection(self):
        settings = self.env['res.config.settings'].create({})
        with patch('requests.get', return_value=_response(200, {'results': [], 'nextCursor': None})) as get:
            action = settings.action_sms_wayvz_test_connection()
        self.assertEqual(get.call_args.args[0], 'https://api.wayvzgroup.com/v1/messages')
        self.assertEqual(get.call_args.kwargs['params'], {'limit': 1})
        self.assertEqual(action['params']['type'], 'success')
        self.assertIn('sandbox', action['params']['message'])

        with patch('requests.get', return_value=_response(401, {'error': {'code': 'UNAUTHORIZED'}})):
            action = settings.action_sms_wayvz_test_connection()
        self.assertEqual(action['params']['type'], 'danger')
