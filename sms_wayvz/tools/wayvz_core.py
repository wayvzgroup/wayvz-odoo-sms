# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
"""Pure helpers for the WAYVZ SMS connector.

Nothing in this file imports Odoo, so it can be tested on its own
(see integrations/odoo/standalone_tests). The Odoo side
(tools/sms_api.py, controllers/main.py) only glues these helpers to
Odoo records.

Source of truth for the WAYVZ API: wwwroot/openapi.json of the
WAYVZ Messaging API (POST /v1/messages, x-webhooks.deliveryReport).
"""

import hashlib
import hmac
import re
import secrets
import time

DEFAULT_BASE_URL = 'https://api.wayvzgroup.com'

# Request limits from the OpenAPI spec (SendRequest / OutboundMessage).
MAX_MESSAGES_PER_REQUEST = 100
MAX_DESTINATIONS_PER_REQUEST = 1000
MAX_TEXT_LENGTH = 1600
# options.type values accepted by POST /v1/messages (SendOptions.type in the spec).
MESSAGE_TYPES = ('transactional', 'marketing')

# Destination.messageId pattern from the spec.
MESSAGE_ID_RE = re.compile(r'^[A-Za-z0-9._:-]{1,200}$')

# Our messageId: "odoo-<sms.sms uuid>-<8 hex nonce>". The nonce makes every
# attempt unique, because WAYVZ refuses a messageId it has already seen
# (DUPLICATE_MESSAGE_ID) and Odoo keeps the same uuid when an SMS is resent.
_OUR_MESSAGE_ID_RE = re.compile(r'^odoo-([0-9a-f]{32})-[0-9a-f]{8}$')

# Sender rule from the spec: up to 11 letters or digits, or a number of up to 15 digits.
_SENDER_ALNUM_RE = re.compile(r'^[A-Za-z0-9]{1,11}$')
_SENDER_NUMERIC_RE = re.compile(r'^\+?[0-9]{1,15}$')

SIGNATURE_TOLERANCE_SECONDS = 300

# ---------------------------------------------------------------------------
# Provider state keys. These are the "state" values our _send_sms_batch returns
# to Odoo. Success keys are the ones Odoo knows in SmsSms.IAP_TO_SMS_STATE_SUCCESS
# ('success' -> pending/"Sent", 'delivered' -> sent/"Delivered"). Failure keys are
# looked up in SmsApiWayvz.PROVIDER_TO_SMS_FAILURE_TYPE.
# ---------------------------------------------------------------------------
STATE_SUCCESS = 'success'
STATE_DELIVERED = 'delivered'
STATE_SERVER_ERROR = 'server_error'
STATE_WRONG_NUMBER = 'wrong_number_format'
STATE_NUMBER_MISSING = 'sms_number_missing'
STATE_CREDIT = 'insufficient_credit'
STATE_ACCOUNT = 'unregistered'
STATE_COUNTRY = 'country_not_supported'
STATE_TEXT = 'wayvz_invalid_text'

# Provider state key -> Odoo sms.sms failure_type (all values exist in Odoo 17/18).
PROVIDER_TO_SMS_FAILURE_TYPE = {
    STATE_SERVER_ERROR: 'sms_server',
    STATE_NUMBER_MISSING: 'sms_number_missing',
    STATE_WRONG_NUMBER: 'sms_number_format',
    STATE_CREDIT: 'sms_credit',
    STATE_ACCOUNT: 'sms_acc',
    STATE_COUNTRY: 'sms_country_not_supported',
    STATE_TEXT: 'sms_server',
}

# WAYVZ error code (per destination, or for the whole request) -> provider state key.
WAYVZ_CODE_TO_STATE = {
    'INVALID_DESTINATION': STATE_WRONG_NUMBER,
    'SMSC_HLR_UNREACHABLE': STATE_WRONG_NUMBER,
    'UNSUPPORTED_DESTINATION': STATE_COUNTRY,
    'SMSC_NO_RATE': STATE_COUNTRY,
    'SMSC_NO_COST': STATE_COUNTRY,
    'SMSC_NO_ROUTE': STATE_COUNTRY,
    'INSUFFICIENT_BALANCE': STATE_CREDIT,
    'UNAUTHORIZED': STATE_ACCOUNT,
    'IP_NOT_ALLOWED': STATE_ACCOUNT,
    'NO_ACCOUNT': STATE_ACCOUNT,
    'INVALID_SENDER': STATE_ACCOUNT,
    'SUBMISSION_NOT_CONFIGURED': STATE_ACCOUNT,
    'SUBMISSION_NOT_ENABLED_FOR_CLIENT': STATE_ACCOUNT,
    'PREPAID_CURRENCY_MISMATCH': STATE_ACCOUNT,
    'INVALID_TEXT': STATE_TEXT,
    'TEXT_TOO_LONG': STATE_TEXT,
    'UNSUPPORTED_TEXT': STATE_TEXT,
    # Everything else (RATE_LIMITED, SERVICE_UNAVAILABLE, PREPAID_UNAVAILABLE,
    # DUPLICATE_MESSAGE_ID, INVALID_JSON, ...) falls back to server_error.
}

# HTTP status of a whole-request failure -> provider state key, used when the
# body carries no error code we know.
HTTP_STATUS_TO_STATE = {
    401: STATE_ACCOUNT,
    402: STATE_CREDIT,
    403: STATE_ACCOUNT,
}


def map_error_code(code, http_status=None):
    """Return the provider state key for a WAYVZ error code (or an HTTP status)."""
    if code and code in WAYVZ_CODE_TO_STATE:
        return WAYVZ_CODE_TO_STATE[code]
    if http_status in HTTP_STATUS_TO_STATE:
        return HTTP_STATUS_TO_STATE[http_status]
    return STATE_SERVER_ERROR


def normalize_base_url(base_url):
    base_url = (base_url or '').strip() or DEFAULT_BASE_URL
    return base_url.rstrip('/')


def is_sandbox_key(api_key):
    return bool(api_key) and api_key.strip().startswith('sk_test_')


def is_valid_sender(sender):
    sender = (sender or '').strip()
    return bool(_SENDER_ALNUM_RE.match(sender) or _SENDER_NUMERIC_RE.match(sender))


def to_digits(number):
    """WAYVZ accepts +, 00 or bare digits. We send bare international digits."""
    digits = re.sub(r'\D', '', number or '')
    if digits.startswith('00'):
        digits = digits[2:]
    return digits


def make_message_id(sms_uuid, nonce=None):
    nonce = nonce or secrets.token_hex(4)
    message_id = 'odoo-%s-%s' % (sms_uuid, nonce)
    if not MESSAGE_ID_RE.match(message_id):
        raise ValueError('Invalid messageId %r' % message_id)
    return message_id


def uuid_from_message_id(message_id):
    """Return the Odoo sms.sms uuid inside one of our messageIds, or None."""
    match = _OUR_MESSAGE_ID_RE.match(message_id or '')
    return match.group(1) if match else None


def split_by_uuid(messages, marketing_uuids):
    """Split Odoo's grouped messages into (marketing, transactional) by sms uuid.

    The API sets options.type per request, so the two kinds go in separate requests.
    """
    marketing, transactional = [], []
    for message in messages:
        numbers = message.get('numbers') or []
        m = [n for n in numbers if n.get('uuid') in marketing_uuids]
        t = [n for n in numbers if n.get('uuid') not in marketing_uuids]
        if m:
            marketing.append(dict(message, numbers=m))
        if t:
            transactional.append(dict(message, numbers=t))
    return marketing, transactional


def build_requests(messages, sender, delivery_url=None, nonce_factory=None, message_type=None):
    """Turn Odoo's grouped messages into WAYVZ request bodies.

    :param messages: Odoo format, [{'content': str, 'numbers': [{'uuid', 'number'}]}]
    :param sender: sender name or number
    :param delivery_url: public https URL for delivery reports, or None for no webhook
    :param nonce_factory: optional callable returning the 8 hex nonce (tests)
    :param message_type: 'marketing' or 'transactional' (sent as options.type), or None for
        the API default (transactional). Marketing traffic follows each country's sending
        hours and opt-out rules, so SMS Marketing campaigns must say so.
    :return: (bodies, local_results, id_map)
        bodies: list of JSON bodies for POST /v1/messages, each with at most
            100 messages and 1000 destinations
        local_results: Odoo results for SMS refused before any call
            (missing number, empty or too long text)
        id_map: messageId -> sms uuid, for everything placed in a body
    """
    make_nonce = nonce_factory or (lambda: secrets.token_hex(4))
    local_results = []
    id_map = {}
    # (text, [destination dicts]) with each chunk holding at most 1000 destinations
    chunks = []
    for message in messages:
        text = message.get('content') or ''
        numbers = message.get('numbers') or []
        if not text.strip() or len(text) > MAX_TEXT_LENGTH:
            reason = ('The message is empty.' if not text.strip() else
                      'The message is longer than %s characters.' % MAX_TEXT_LENGTH)
            for info in numbers:
                local_results.append({'uuid': info['uuid'], 'state': STATE_TEXT, 'failure_reason': reason})
            continue
        destinations = []
        for info in numbers:
            digits = to_digits(info.get('number'))
            if not digits:
                local_results.append({'uuid': info['uuid'], 'state': STATE_NUMBER_MISSING,
                                      'failure_reason': 'The SMS has no phone number.'})
                continue
            message_id = make_message_id(info['uuid'], make_nonce())
            id_map[message_id] = info['uuid']
            destinations.append({'to': digits, 'messageId': message_id})
        for start in range(0, len(destinations), MAX_DESTINATIONS_PER_REQUEST):
            chunks.append((text, destinations[start:start + MAX_DESTINATIONS_PER_REQUEST]))

    def make_body(outbounds):
        body = {'messages': outbounds}
        if message_type in MESSAGE_TYPES:
            body['options'] = {'type': message_type}
        return body

    bodies = []
    current, current_destinations = [], 0
    for text, destinations in chunks:
        if current and (len(current) >= MAX_MESSAGES_PER_REQUEST
                        or current_destinations + len(destinations) > MAX_DESTINATIONS_PER_REQUEST):
            bodies.append(make_body(current))
            current, current_destinations = [], 0
        outbound = {
            'sender': sender,
            'destinations': destinations,
            'content': {'text': text},
        }
        if delivery_url:
            outbound['webhooks'] = {'delivery': {'url': delivery_url}}
        current.append(outbound)
        current_destinations += len(destinations)
    if current:
        bodies.append(make_body(current))
    return bodies, local_results, id_map


def body_message_ids(body):
    return [d['messageId'] for m in body['messages'] for d in m['destinations']]


def parse_send_response(status_code, payload, body, id_map):
    """Turn one WAYVZ response into Odoo results for every SMS in that body.

    :param status_code: HTTP status, or None when no response was received
    :param payload: parsed JSON body (dict) or None
    :param body: the request body that was sent
    :param id_map: messageId -> sms uuid
    """
    sent_ids = body_message_ids(body)
    payload = payload if isinstance(payload, dict) else {}

    if status_code != 202:
        error = payload.get('error') if isinstance(payload.get('error'), dict) else {}
        code = error.get('code')
        state = map_error_code(code, status_code)
        if status_code is None:
            reason = 'WAYVZ could not be reached.'
        else:
            reason = error.get('message') or ('WAYVZ answered HTTP %s.' % status_code)
            if code:
                reason = '%s (%s)' % (reason, code)
        return [{'uuid': id_map[mid], 'state': state, 'failure_reason': reason} for mid in sent_ids]

    by_id = {}
    for item in payload.get('messages') or []:
        if isinstance(item, dict) and item.get('messageId'):
            by_id[item['messageId']] = item

    results = []
    for mid in sent_ids:
        uuid = id_map[mid]
        item = by_id.get(mid)
        if item is None:
            results.append({'uuid': uuid, 'state': STATE_SERVER_ERROR,
                            'failure_reason': 'WAYVZ did not return a result for this SMS.'})
            continue
        status = item.get('status') if isinstance(item.get('status'), dict) else {}
        group = status.get('groupName')
        error = item.get('error') if isinstance(item.get('error'), dict) else None
        result = {'uuid': uuid, 'wayvz_message_id': item.get('wayvzMessageId')}
        if group == 'DELIVERED':
            result['state'] = STATE_DELIVERED
        elif group == 'PENDING' or (group is None and not error):
            result['state'] = STATE_SUCCESS
        else:
            code = error.get('code') if error else None
            result['state'] = map_error_code(code)
            result['failure_reason'] = (error.get('description') if error else None) or \
                status.get('description') or code or group
        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Delivery reports
# ---------------------------------------------------------------------------

def sign(secret, timestamp, raw_body):
    """X-Wayvz-Signature value for a body, as WAYVZ computes it."""
    if isinstance(raw_body, str):
        raw_body = raw_body.encode('utf-8')
    signed = str(int(timestamp)).encode('ascii') + b'.' + raw_body
    mac = hmac.new(secret.encode('utf-8'), signed, hashlib.sha256).hexdigest()
    return 't=%d,v1=%s' % (int(timestamp), mac)


def parse_signature_header(header):
    """Return (timestamp:int, [v1 signatures]) or (None, [])."""
    timestamp, signatures = None, []
    for part in (header or '').split(','):
        key, _sep, value = part.strip().partition('=')
        if key == 't':
            try:
                timestamp = int(value)
            except ValueError:
                return None, []
        elif key == 'v1' and value:
            signatures.append(value.strip().lower())
    return timestamp, signatures


def verify_signature(secret, header, raw_body, now=None, tolerance=SIGNATURE_TOLERANCE_SECONDS):
    """True when the header carries a valid v1 signature made in the last 5 minutes."""
    if not secret or not header:
        return False
    timestamp, signatures = parse_signature_header(header)
    if timestamp is None or not signatures:
        return False
    now = int(time.time()) if now is None else int(now)
    if abs(now - timestamp) > tolerance:
        return False
    expected = sign(secret, timestamp, raw_body).split('v1=', 1)[1]
    return any(hmac.compare_digest(expected, candidate) for candidate in signatures)


# Report outcome kinds.
OUTCOME_STATE = 'state'            # update trackers with an Odoo sms state
OUTCOME_DELIVERY_ERROR = 'delivery_error'  # update trackers with a delivery error


def report_outcome(report):
    """Map one WAYVZ delivery report to what Odoo must record.

    Returns a dict:
      {'kind': 'state', 'sms_state': 'sent' | 'pending' | 'canceled'}
      {'kind': 'state', 'sms_state': 'error', 'failure_type': 'sms_credit' | ...}
      {'kind': 'delivery_error', 'provider_error': 'rejected' | 'expired' | ...}
    'provider_error' values give Odoo's sms_<value> delivery failure types
    (sms_expired, sms_invalid_destination, sms_not_allowed, sms_not_delivered,
    sms_rejected). A 'reason' key carries WAYVZ's own words when there are any.
    """
    status = report.get('status') if isinstance(report.get('status'), dict) else {}
    error = report.get('error') if isinstance(report.get('error'), dict) else {}
    group = status.get('groupName')
    code = error.get('code')
    reason = error.get('description') or status.get('description') or code

    if group == 'DELIVERED':
        return {'kind': OUTCOME_STATE, 'sms_state': 'sent'}
    if group == 'PENDING' or not group:
        return {'kind': OUTCOME_STATE, 'sms_state': 'pending'}
    if code in ('CANCELLED', 'CANCELED') or status.get('name') == 'REJECTED_CANCELLED':
        return {'kind': OUTCOME_STATE, 'sms_state': 'canceled'}
    if group == 'EXPIRED':
        return {'kind': OUTCOME_DELIVERY_ERROR, 'provider_error': 'expired', 'reason': reason}
    if group == 'UNDELIVERABLE':
        return {'kind': OUTCOME_DELIVERY_ERROR, 'provider_error': 'not_delivered', 'reason': reason}
    # REJECTED
    if code in ('INVALID_DESTINATION', 'SMSC_HLR_UNREACHABLE'):
        return {'kind': OUTCOME_DELIVERY_ERROR, 'provider_error': 'invalid_destination', 'reason': reason}
    if code in ('UNSUPPORTED_DESTINATION', 'SMSC_NO_RATE', 'SMSC_NO_COST', 'SMSC_NO_ROUTE'):
        return {'kind': OUTCOME_DELIVERY_ERROR, 'provider_error': 'not_allowed', 'reason': reason}
    if code == 'INSUFFICIENT_BALANCE':
        return {'kind': OUTCOME_STATE, 'sms_state': 'error', 'failure_type': 'sms_credit', 'reason': reason}
    return {'kind': OUTCOME_DELIVERY_ERROR, 'provider_error': 'rejected', 'reason': reason}


def extract_reports(payload):
    """The reports in a webhook body ({"results": [...]}), keeping ours only.

    Returns a list of (sms_uuid, report) pairs.
    """
    if not isinstance(payload, dict):
        return []
    pairs = []
    for report in payload.get('results') or []:
        if not isinstance(report, dict):
            continue
        uuid = uuid_from_message_id(report.get('messageId'))
        if uuid:
            pairs.append((uuid, report))
    return pairs
