# Run later (model calls and manual inputs)

Nothing in this list was run autonomously except where noted. Commands assume the repo root is the working directory.

## 1. Place the private survey and rebuild `web/research.json`
Manual input: put the survey export at `data/survey/responses.csv` (gitignored).
```bash
python3 -m pipeline.survey_summary
```
Expected print: `wrote research.json: status=ok qualified_n=<N>` plus detected roles. Open `web/research.json` and confirm counts/denominators; if a column was detected incorrectly, pass `--mapping mapping.json` where `mapping.json` maps roles (`screener`, `timeline`, `usual_pattern`, `trust`, `barriers`, `awkward`, `group_type`, `group_size`, `outside_payment`, `checked_who_else_paid`) to exact header names. Never publish the survey CSV.

## 2. Hand-label the golden set
Manual input: read `data/golden/golden_blind.csv` with `docs/codebook_for_labelling.md` BEFORE looking at AI output, and fill `data/golden/golden_labels.csv` from `data/golden/golden_labels_template.csv` (20 rows).
```bash
python3 -m pipeline.eval_golden
```
Expected print: `wrote quality.json: status=run golden_n=20`. `web/quality.json` and `docs/eval_report.md` get agreement rates and disagreement pairs (aggregates only).

## 3. Repeatability check (calls the model)
Only after the golden labels exist and free-tier quota is available:
```bash
python3 -m pipeline.eval_golden --repeat 3
```
Expected print: `wrote quality.json: status=run golden_n=20`. Stopping on a per-day 429 is expected; `web/quality.json` records which runs completed.

## 4. Retry the two v2 tagging failures (calls the model)
`P059` and `P158` failed schema validation twice during the v2 run (94/96 tagged ok). If a later model accepts them:
```bash
python3 -m pipeline.tag --input /tmp/tag_input_v2.csv --codebook data/codebook.json --out-raw /tmp/tagged_raw_v2.jsonl --out-verified data/clean/tagged_verified_v2.jsonl --cache-dir data/cache/tag_v2 --min-interval 1.0
python3 -m pipeline.aggregate --input data/clean/tagged_verified_v2.jsonl --codebook data/codebook.json --corrections data/corrections.csv --out web/results.json
```
Expected print: `items_ok=96 items_failed=0`, then `headline: ... tagging_complete=True ...`. If `/tmp/tag_input_v2.csv` is gone, rebuild it from `data/clean/tagged_verified_v2.jsonl` with columns `id,source,url,date,text`.

## 5. Human corrections and open-topic mapping (manual)
- Review `data/review/apple_review.csv` and `data/review/reddit_review.csv`; add any corrections to `data/corrections.csv` (`id,field,ai_value,corrected_value,reason`), then:
```bash
python3 -m pipeline.aggregate --input data/clean/tagged_verified_v2.jsonl --codebook data/codebook.json --corrections data/corrections.csv --out web/results.json
```
Expected print: `corrections: rows_corrected=<N> ...` and the theme table (no warnings unless a correction cannot be applied).
- Fill `mapped_theme_id` by hand in `data/clean/open_topics.csv` (34 rows; leave blank when a topic fits none of the 12 themes), then count blanks and mapped labels.

## 6. Review draft `can_act` values and refresh the web codebook (manual)
`data/codebook.json` has draft `can_act`, `can_act_reason` and `draft_needs_review: true` for all 12 themes. After review:
```bash
cp data/codebook.json web/codebook.json
python3 -m pipeline.aggregate --input data/clean/tagged_verified_v2.jsonl --codebook data/codebook.json --corrections data/corrections.csv --out web/results.json
```
Expected print: theme table with the updated `codebook_version` in `headline`.

## 7. YouTube collection (manual + API key)
Manual input: `YOUTUBE_API_KEY` in `.env` and 8–10 video links/ids, one per line, in `config/youtube_videos.txt`.
```bash
python3 -m pipeline.collect_youtube --input config/youtube_videos.txt --out data/raw/youtube.csv --max-per-video 200
python3 -m pipeline.check_raw --dir data/raw
```
Expected print: collected comment count and `RAW VALIDATION` with 0 problems. Then run clean → relevance → tag for the new rows only, using `data/cache/relevance` and `data/cache/tag_v2`.

## 8. Live MVP evaluation (calls the model)
```bash
node scripts/eval_mvp.js --live
```
Expected print: metrics lines (valid JSON, payer match, shared_by match, balances match, ambiguity detection, non-expense handling, quote-check drop rate, injection resisted, balance-sum-to-zero) and `wrote docs/mvp_eval_report.md` + `web/mvp_quality.json`. Stops cleanly on quota exhaustion.

## 9. Deploy (manual, no deploy performed here)
In Vercel: import the GitHub repo, set Root Directory to `web`, set `GROQ_API_KEY`, `GROQ_MODELS` (optionally `GEMINI_API_KEY`, `GEMINI_MODEL`), deploy, then open `/` and `/settle-plan/`.
