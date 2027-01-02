# Codebook changelog

## v1 (codebook v1.0)
- 10 themes, used for the first full tagging run (80 rows from `relevant_final.csv`).
- Themes: `cant_find_split`, `forgot_to_settle`, `missing_reminder`, `no_view_of_dues`, `awkward_to_remind`, `split_creation_problem`, `split_broken`, `trust_or_clarity`, `settled_quickly`, `no_clear_point`.
- Saved as `data/codebook_v1.json`.

## v2 (codebook v2.0)
- Kept the same 10 themes unchanged (added an empty `can_act` field on every theme for the "Can the product act?" decision).
- Added 2 themes after open coding on 15 new Apple Splitwise rows (`data/clean/relevant_new.csv` / `data/clean/open_topics.csv`):
  - `general_praise` — "General praise for the app or its usefulness for splitting, with no mention of paying, settling, balances or reminders."
  - `settling_outside_app` — "Mentions paying or settling outside the app (cash, UPI, WhatsApp, in person) and/or manually confirming or recording that payment in the app."
- Note (important): the same 15 Apple Splitwise rows that motivated these themes were included in the v2 tagging/counts (`data/clean/tagged_verified_v2.jsonl` = the 96-row all-rows set). They were used to build and to count, so the v2 counts for these themes are not an independent check.
