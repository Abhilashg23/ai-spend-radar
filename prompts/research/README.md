# Monthly rerun: Claude-assisted prospect research

Goal: refresh the prospect list each month with sourced facts, then validate it. Claude researches and drafts. A human verifies and decides. Free tools only. No outreach is sent from this workflow.

## 0. Set up
1. Pick `AS_OF` (today, `YYYY-MM-DD`). The window is the 183 days up to `AS_OF`.
2. Copy the previous `build/data/prospects.csv` into `evidence/` with a dated name. Never overwrite old evidence.
3. Work in a new CSV. Keep `2026-12-11` as the historical snapshot reference. Do not re-date the old snapshot.

## 1. Shared rules (paste at the top of every prompt)
- Free public sources only. Never invent a company, person, amount or URL.
- Write `UNKNOWN` when unsure. Do not guess.
- A page-view date is not a publication date. A press-release dateline is a location signal, not proof of HQ.
- Aggregators, trackers and syndicated releases are not independent sources.
- Separate verified facts from inferred needs. Label inferences "(inferred)".
- Make no claims about Volopay beyond what its India pages state, and none about AI-vendor acceptance, GST readiness, FX savings or Tally depth.

## 2. Discover
Prompt: "List Indian B2B AI-first startups whose Seed to Series B equity round was announced between {AS_OF minus 183 days} and {AS_OF}. For each: company, announcement date, amount, currency, stage, and two source URLs from different outlets. Exclude consumer apps, consulting or outsourcing firms, model or compute labs, rounds under US$3M, and single-source rounds. Mark anything you cannot source."

## 3. Verify (one company at a time)
- **Funding:** "For {COMPANY}, confirm date, amount, currency and stage in at least two independent outlets. Show conflicts side by side. For non-USD rounds, give a USD figure only if an outlet states one."
- **ICP and India presence:** "Check each gate for {COMPANY}. Quote the evidence for India HQ or Indian operations and separate company-controlled sources from third-party ones. If they disagree, report CONFLICTING."
- **Decision-maker:** "Name one founder or finance leader at {COMPANY} with a stated role and a source URL. Look for a CFO or finance head and report NOT_FOUND if none appears. Ignore look-alike company names."

## 4. Score
Prompt: "Score {COMPANY} using build/data/scoring-rules.json. Show every sub-score (india, D1 to D3, decision maker, source, G1 to G3) with the evidence behind it. Count only evidence you retrieved. Never fill a gap by guessing."

Sub-scores are analyst judgments. The validator checks their ranges and sums, not the evidence.

## 5. Lint claims
Prompt: "Label each sentence in inferred_pain_point, why_volopay_now and observed_trigger as VERIFIED FACT, INFERENCE or UNSUPPORTED VOLOPAY CLAIM. Flag anything about AI-vendor acceptance, GST, FX or Tally."

## 6. Assemble the CSV
Use the 38 baseline columns plus `funding_amount_usd_equivalent`, `usd_equivalent_basis` and `hq_status`. Optional columns: `id`, `additional_source_urls` (pipe-separated), `manual_verification`, `manual_verification_note`.
- Use `UNKNOWN`, `NOT_VERIFIED` or `NOT_FOUND`. Never leave a required cell blank.
- Keep `funding_stage` to the plain stage. Put round totals and notes in `data_gaps`.
- Put the real stored scores in. The validator recalculates and reports differences. It never edits the CSV.

## 7. Validate
From the project root:
```
python3 build/tests/test_scoring.py -v
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --as-of YYYY-MM-DD
```
- A new `--as-of` date runs in rerun mode. The 2026-12-11 snapshot runs in historical mode.
- `--discover` lists candidate CSVs in `evidence/` and `research/`.
- `--write-json` writes `prospects.json` only when there are no errors.
- `--strict-manual` turns a missing attestation into an error.
- `--build-dir build` also checks for external runtime dependencies (localhost and relative paths are allowed).
- Exit codes: 0 pass, 1 validation errors, 2 fatal problem.

## 8. Manual review (a human, before anything is trusted)
1. Open every source URL and confirm it supports the date, amount and stage beside it.
2. Judge whether the two outlets are truly independent, not copies of one release.
3. Confirm gates G4 (India presence) and G7 (B2B AI-first). The script cannot.
4. Resolve or label HQ conflicts. Do not mark `hq_status` CONFIRMED while sources conflict.
5. Check the Volopay customer list. Record UNKNOWN unless you have evidence.
6. Set `manual_verification` to `ATTESTED` only after steps 1 to 5. Only then may a row say `FULLY_VERIFIED`.
7. Add genuine errors and corrections to `build/data/correction-log.json`. Keep them.

## 9. Close out
Write the JSON, archive the CSV to `evidence/`, and note remaining limitations. Outreach drafting is a separate, human-approved step.
