# Lumenfield Health: Bulk SMS Intake Spec v1.3 (synthetic)

Format: UTF-8 CSV or JSON array, one row per recipient.

| Field | Required | Notes |
|---|---|---|
| client_ref | yes | Your stable ID for the recipient. Must be unique per file. |
| mobile_e164 | yes | E.164 format, e.g. +15855550123. Invalid numbers are rejected. |
| first_name | optional | Used for personalization. |
| language | yes | `en` or `es`. |
| template_code | yes | Agreed with Lumenfield in advance. |
| gap_name | recommended | Improves response rates, e.g. "colorectal screening overdue". |
| care_team_name | optional | Shown in the message signature. |
| batch_id | yes | Same for all rows in one submission. Resubmitting a batch_id replaces it. |

Rows with duplicate client_ref or invalid mobile_e164 are rejected individually. Lumenfield does not check consent. The sender is responsible.