# AI Spend Radar — Independent Growth Assignment

A local prospect intelligence dashboard for the Volopay Growth Intern Assignment. It uses static HTML, CSS, vanilla JavaScript and the Python standard-library HTTP server. No account, package installation or external network service is required. Use Python 3.10 or newer and Node.js for the parity test.

## Run locally

From the project root:

```sh
python3 -m http.server 8001 --bind 127.0.0.1 --directory build
```

Open [the dashboard on port 8001](http://127.0.0.1:8001/). If that port is occupied, substitute `8002` in the command and open [the dashboard on port 8002](http://127.0.0.1:8002/). Use the server so the browser can load the local release files.

## Use the dashboard

- Overview recalculates scores and ranks at the release reference date. The priority list shows the five highest-ranked prospects. The funding chart groups Series A extensions under Series A.
- Prospect explorer supports company-name search, stage and historical-status filters, score bands, sorting and CSV export. Export follows the current result order, uses the source CSV header and preserves stored values. Formula-like text is prefixed with an apostrophe for spreadsheet safety.
- Company profiles show observed research and inferred spending needs in distinct blocks. Source links open in a new tab and the dashboard checks their HTTPS protocol before rendering them.
- Methodology reads weights, eligibility and ranking from `data/scoring-rules.json`. Claude prompts, research audit and the rerun guide are available from the dashboard navigation. The monthly guide uses manual research and review.

The theme preference is stored in the browser. The application runs from local files and sends no analytics. Opening a source link is voluntary external navigation.

## Validate and refresh

Run these commands from the project root for the historical release.

```sh
python3 build/tests/test_scoring.py -v
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --build-dir build
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --strict-manual
```

The historical release date is 2026-12-11. Claude’s three stored fully verified labels describe the historical assessment. All manual attestations remain pending. Clueso’s MENAFN source needs an editorial independence review.

For a new release, follow Monthly rerun in the dashboard. Pass the new date with `--as-of YYYY-MM-DD`. Review the validation output before using `--write-json`, update the release metadata and audit log, then reload. The dashboard will show a notice if the metadata date is out of sync with the release.

## Built with Claude

Claude authored the original research, prospect dataset, scoring rubric and JavaScript engine, Python validator and original tests, reusable prompts, research workflow and dashboard specification. Codex integrated the handoff, prepared and validated the release, corrected placeholder handling and added regression tests, and implemented and checked the frontend. The dashboard’s prompt and historical-audit content comes from the saved evidence and research README. The original Claude evidence is preserved.
