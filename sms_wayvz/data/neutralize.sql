-- Run by Odoo when a database is neutralized (copied to staging/test).
-- Switch WAYVZ off and drop the live key so a copy never sends real SMS.
UPDATE res_company
   SET sms_wayvz_enabled = FALSE,
       sms_wayvz_api_key = NULL;
