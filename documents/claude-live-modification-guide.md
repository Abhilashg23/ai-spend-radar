# AI Spend Radar — Claude live modification guide

Choose one five-minute exercise for a short demo, or timebox the three to 15 minutes with a sourced intake record ready. Work from a disposable copy. The commands below start at the repository root.

```sh
DEMO=$(mktemp -d)
cp -R build "$DEMO/build"
```

Keep the three exercises isolated by starting each one with a fresh copy if you need to show its baseline.

## 1. Add a newly researched prospect

**Prompt for Claude.** “In the scratch copy, add one prospect using only the evidence I provide. Walk through qualification and source independence, preserve explicit unknowns and pending attestation, use the existing CSV schema and update scores and ranks from the existing rubric. Stop if required evidence is missing. Explain which fields came from the sources.”

**Files.** Scratch `build/data/prospects.csv`, `prospects.json`, `metadata.json` and `scoring-rules.json`. Prepare a sourced real candidate before the interview. For the historical-date demo, the funding date must fall in that snapshot’s window.

**Expected behavior.** A qualifying candidate appears in the explorer with a computed rank and sourced profile. Other ranks can move. The candidate stays pending manual review. Update the scratch metadata so the dashboard reflects the demo release.

```sh
python3 build/tests/validate_dataset.py --csv "$DEMO/build/data/prospects.csv" --as-of 2026-12-11
python3 build/tests/validate_dataset.py --csv "$DEMO/build/data/prospects.csv" --as-of 2026-12-11 --write-json "$DEMO/build/data/prospects.json"
python3 -m http.server 8002 --bind 127.0.0.1 --directory "$DEMO/build"
```

**Rollback.** Stop the scratch server and discard the scratch build. For another exercise, copy the original build to a new temporary directory.

## 2. Change one scoring weight and compare ranks

**Prompt for Claude.** “In the scratch rules JSON only, lower the newest recency tier from 15 to 8 points and update its component maximum to 10, the highest remaining tier. Keep eligibility windows and the published rules intact. Use the existing validator in rerun mode at the fixed date to compare stored and recalculated scores and ranks. Explain the trade-off and flag that this experiment lowers the effective maximum.”

**Files.** Scratch `build/data/scoring-rules.json` and `prospects.csv`; existing `build/tests/validate_dataset.py`.

**Expected behavior.** The youngest funding cohort loses seven points. Compare the ranking table with the baseline. Rerun mode reports stale recency, total and rank values without editing the CSV. This is a temporary weighting experiment, separate from the published 100-point rubric.

```sh
python3 build/tests/validate_dataset.py --csv "$DEMO/build/data/prospects.csv" --rules "$DEMO/build/data/scoring-rules.json" --as-of 2026-12-11 --mode rerun
python3 build/tests/test_scoring.py -v
```

The test command targets the original rules. Historical score expectations intentionally remain fixed there.

**Rollback.** Copy the original rules file back to the scratch location or discard the scratch build.

## 3. Add a manual-attestation filter

**Prompt for Claude.** “Add a labelled manual-attestation filter to the scratch explorer. Derive distinct statuses from the loaded records. Combine it with the existing filters in showResults so counts, empty state, reset and CSV export all follow the same filtered rows. Use safe DOM rendering and preserve the historical data.”

**Files.** Scratch `build/index.html` and `build/js/app.js`, mainly `setupExplorer` and `showResults`.

**Expected behavior.** Pending returns ten baseline records. Combine it with the Seed stage to see two. Reset returns ten. Export matches the result count and keyboard access works.

```sh
node --check "$DEMO/build/js/app.js"
python3 build/tests/validate_dataset.py --csv "$DEMO/build/data/prospects.csv" --build-dir "$DEMO/build"
python3 -m http.server 8002 --bind 127.0.0.1 --directory "$DEMO/build"
```

Open the scratch build at [http://127.0.0.1:8002/#prospects](http://127.0.0.1:8002/#prospects) for the interaction check.

**Rollback.** Stop the scratch server and restore the scratch HTML and JavaScript from the original build, or discard the scratch build.
