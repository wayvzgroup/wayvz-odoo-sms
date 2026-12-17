# Part of the WAYVZ SMS connector for Odoo. License LGPL-3.
import logging
from collections import defaultdict

from odoo import api, models

from odoo.addons.sms_wayvz.tools import wayvz_core as core

_logger = logging.getLogger(__name__)


class SmsSms(models.Model):
    _inherit = 'sms.sms'

    # ------------------------------------------------------------------
    # SEND
    # ------------------------------------------------------------------

    def _split_by_api(self):
        """Give WAYVZ the SMS of every company that switched it on.

        Same approach as Odoo's sms_twilio addon: group by sending company,
        yield (SmsApiWayvz, sms) for WAYVZ companies and hand the rest to super(),
        which is Odoo IAP (or another provider module, when one is installed).
        """
        sms_by_company = defaultdict(lambda: self.env['sms.sms'])
        todo_via_super = self.browse()
        for sms in self:
            sms_by_company[sms._get_sms_company()] += sms
        for company, company_sms in sms_by_company.items():
            if company.sms_wayvz_enabled:
                sms_api = company._get_sms_api_class()(self.env)
                sms_api._set_company(company)
                yield sms_api, company_sms
            else:
                todo_via_super += company_sms
        if todo_via_super:
            yield from super(SmsSms, todo_via_super)._split_by_api()

    # ------------------------------------------------------------------
    # DELIVERY REPORTS
    # ------------------------------------------------------------------

    @api.model
    def _sms_wayvz_process_reports(self, pairs):
        """Apply WAYVZ delivery reports.

        :param pairs: list of (sms uuid, report dict), see wayvz_core.extract_reports
        :return: number of reports that matched an Odoo SMS
        """
        Tracker = self.env['sms.tracker'].sudo()
        Sms = self.env['sms.sms'].sudo()
        matched = 0
        handled_uuids = []
        for uuid, report in pairs:
            outcome = core.report_outcome(report)
            trackers = Tracker.search([('sms_uuid', '=', uuid)])
            sms_records = Sms.search([('uuid', '=', uuid)])
            if not trackers and not sms_records:
                _logger.info('WAYVZ SMS: delivery report for unknown SMS %s', uuid)
                continue
            matched += 1
            handled_uuids.append(uuid)
            reason = outcome.get('reason') or False

            if outcome['kind'] == core.OUTCOME_STATE:
                sms_state = outcome['sms_state']
                failure_type = outcome.get('failure_type') or False
                if trackers:
                    trackers._action_update_from_sms_state(sms_state, failure_type=failure_type, failure_reason=reason)
                if sms_records:
                    sms_records.write({'state': sms_state, 'failure_type': failure_type})
            else:
                provider_error = outcome['provider_error']
                if trackers:
                    # Gives the notification / mailing trace an sms_<provider_error> failure type
                    # (sms_rejected, sms_expired, ...), the same as Odoo's own /sms/status route.
                    trackers.with_context(sms_known_failure_reason=reason)._action_update_from_provider_error(provider_error)
                if sms_records:
                    # sms.sms has no delivery-error failure types, only the send-time ones.
                    sms_records.write({'state': 'error', 'failure_type': 'unknown'})

        if handled_uuids:
            # Same clean-up as Odoo's /sms/status route: the SMS row is no longer needed.
            Sms.search([('uuid', 'in', handled_uuids), ('to_delete', '=', False)]).to_delete = True
        return matched
