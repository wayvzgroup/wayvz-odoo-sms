# WAYVZ SMS for Odoo (`sms_wayvz`)

This Odoo module makes WAYVZ the SMS provider for Odoo. Once it is switched on
for a company, every SMS that company sends goes through the WAYVZ API instead
of Odoo IAP:

- SMS Marketing campaigns and mass SMS from list views
- SMS notifications from Sales, Inventory, CRM and other apps that use Odoo's `sms` module
- SMS templates, automated actions and the chatter "Send SMS" button

Target: **Odoo 18.0**. Notes for 17.0 are at the end.

## Setup

1. Copy the `sms_wayvz` folder into your Odoo addons path and restart Odoo.
2. Apps > Update Apps List, then install **WAYVZ SMS**.
3. Settings > General Settings > SMS. Tick **Send SMS through WAYVZ** and fill in:
   - **API key**: `sk_live_...` sends real messages. `sk_test_...` is the sandbox: WAYVZ simulates
     every message and never sends or charges. Start with a sandbox key.
   - **Sender name**: up to 11 letters or digits, or a number of up to 15 digits. Use a sender
     that is registered on your WAYVZ account.
   - **Webhook secret**: the secret WAYVZ signs delivery reports with. Without it, Odoo does not
     ask for delivery reports and messages stay at "Sent" instead of moving to "Delivered".
   - **Base URL**: leave `https://api.wayvzgroup.com` unless WAYVZ tells you otherwise.
4. Click **Test connection** (it calls `GET /v1/messages?limit=1`, which sends nothing), then **Save**.

In a multi-company database each company has its own switch, key, sender and secret.
Companies that leave WAYVZ off keep using Odoo IAP.

### Delivery reports

For each request Odoo tells WAYVZ where to post delivery reports:
`<your Odoo URL>/sms_wayvz/status/<company id>`. That address must be reachable
from the internet over https, so check **Settings > Technical > System Parameters >
web.base.url** is your public address (not `localhost`). Each report is checked
before Odoo reads it: the `X-Wayvz-Signature` header must carry a valid
HMAC-SHA256 of `"<t>.<raw body>"` with your webhook secret, and `t` must be within
5 minutes of the server clock. Reports that fail the check get HTTP 401 and change nothing.

## What happens to a message

| WAYVZ says | Odoo shows |
|---|---|
| Accepted (PENDING) | SMS "Sent", notification "Sent" |
| Delivery report DELIVERED | notification "Delivered", SMS Marketing counts it as received |
| Report EXPIRED | error "Expired" |
| Report UNDELIVERABLE | error "Not Delivered" |
| Report REJECTED, bad number | bounce "Invalid Destination" |
| Report REJECTED, network not covered | bounce "Not Allowed" |
| Report REJECTED, operator refused | bounce "Rejected" |
| `INVALID_DESTINATION` when sending | "Wrong Number Format" |
| `UNSUPPORTED_DESTINATION`, no route or rate | "Country Not Supported" |
| `INSUFFICIENT_BALANCE` (HTTP 402) | "Insufficient Credit" |
| `UNAUTHORIZED` (401), `IP_NOT_ALLOWED` (403), `INVALID_SENDER` | "Unregistered Account" |
| Rate limit, outage, timeout, anything unknown | "Server Error" (can be resent) |

The message from WAYVZ is shown as the failure reason. Failed SMS can be resent
from Odoo as usual.

## How it works (for developers)

The module plugs into Odoo exactly the way Odoo's own `sms_twilio` addon does
(checked against the 18.0 source on GitHub):

- `res.company._get_sms_api_class()` returns `SmsApiWayvz` (a subclass of
  `odoo.addons.sms.tools.sms_api.SmsApiBase`) when WAYVZ is on.
- `sms.sms._split_by_api()` groups SMS by sending company and gives WAYVZ the
  ones from WAYVZ companies; everything else goes to `super()` (IAP, or another
  provider module).
- `SmsApiWayvz._send_sms_batch(messages)` receives Odoo's batch (messages grouped
  by text) and returns one result per SMS (`uuid`, `state`, `failure_reason`).
  Odoo's `SmsSms._send_with_api()` turns those into SMS states, notification
  states and mailing traces. Success states are `success` (Sent) and
  `delivered` (Delivered); failures are looked up in `PROVIDER_TO_SMS_FAILURE_TYPE`.
- Each Odoo SMS becomes one WAYVZ destination with
  `messageId = "odoo-<sms uuid>-<8 hex>"`. WAYVZ refuses a messageId it has
  seen before, and Odoo keeps the same uuid when it resends a failed SMS, so the
  random suffix makes each attempt unique. Delivery reports are matched back by
  reading the uuid out of the messageId. Other messageIds are ignored.
- A request carries at most 100 messages and 1,000 destinations (API limits).
  Odoo hands over up to 500 SMS per batch (`sms.session.batch.size`), which is
  split into as many requests as needed. One failed request does not stop the others.
- Texts that are empty or over 1,600 characters are failed locally and never sent,
  because WAYVZ would refuse the whole request for one bad text.
- The pure logic (batching, response parsing, error mapping, signature check)
  is in `tools/wayvz_core.py`, which does not import Odoo.

Files:

```
sms_wayvz/
  __manifest__.py
  controllers/main.py           /sms_wayvz/status/<company id> (delivery reports)
  models/res_company.py         settings fields, _get_sms_api_class
  models/res_config_settings.py General Settings fields, Test connection
  models/sms_sms.py             _split_by_api, delivery report processing
  tools/sms_api.py              SmsApiWayvz (HTTP calls)
  tools/wayvz_core.py           pure helpers, no Odoo import
  views/res_config_settings_views.xml
  security/ir.model.access.csv  header only: the module adds no new models
  data/neutralize.sql           switches WAYVZ off on neutralized copies
  tests/test_sms_wayvz.py       Odoo tests, requests mocked
```

Security: the API key and webhook secret are restricted to Settings
administrators (`base.group_system`). The module adds no new models, so the
access file has no rows. When a database is neutralized (copied for testing),
WAYVZ is switched off and the API key is removed so the copy cannot send real SMS.

## Tests

Inside Odoo (needs a database):

```
odoo-bin -d test_db -i sms_wayvz --test-tags /sms_wayvz --stop-after-init
```

Without Odoo, the pure helpers:

```
cd integrations/odoo
python -m unittest discover -s standalone_tests -v
```

No test calls the real WAYVZ API.

## Known limits

- Do not switch on WAYVZ and Twilio (`sms_twilio`) for the same company. Both
  modules take over `_split_by_api`, and the one Odoo loads last wins.
- Inbound SMS (replies) are not handled; Odoo's SMS module has no inbound flow.
- Odoo may still show IAP texts elsewhere in the interface (for example in SMS
  Marketing). They do not affect sending once WAYVZ is on.
- SMS from an SMS Marketing mailing is sent as type "marketing", so each country's
  sending hours and opt-out rules apply. All other SMS (sale, stock, CRM and other
  notifications) is sent as transactional, the API default.

## Odoo 17.0

The SMS framework this module relies on (`SmsApiBase`, `_get_sms_api_class`,
`_split_by_api`, `sms.tracker`) has the same names in the current 17.0 branch.
To install on 17.0:

1. Set `'version': '17.0.1.0.0'` in `__manifest__.py`.
2. Use an up to date 17.0 build. Older 17.0 builds that predate `SmsApiBase` in
   `addons/sms/tools/sms_api.py` cannot load this module.
3. Nothing else should need changing: `SmsApiWayvz.__init__` already calls the
   17.0 signature (`SmsApiBase.__init__(env)`), and the settings view uses the
   `invisible="..."` syntax that 17.0 introduced.

This has been compared with the 17.0 source, not run on a 17.0 server.
