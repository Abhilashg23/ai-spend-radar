# AI Spend Radar

**Abhilash G.** · Volopay Growth Intern Assignment · Independent project

A funding announcement gives a growth team a timely reason to research an account. Determining whether a recently funded Indian B2B AI company fits the target profile still takes work. AI Spend Radar puts funding, evidence, decision-makers and potential vendor-spend signals in one place. It ranks provisional candidates for manual review and helps turn supported facts into personalized outreach drafts.

The dashboard recalculates the shortlist, filters and exports prospects, separates observations from spending hypotheses, and surfaces source gaps. It also includes the scoring methodology, six Claude prompts, a correction log and a monthly rerun guide.

[![Live Demo](https://img.shields.io/badge/Live_Demo-Netlify-00C7B7?style=for-the-badge&logo=netlify&logoColor=white)](https://ai-spend-radar.netlify.app)

## Live Demo

**Explore AI Spend Radar:** [Launch Dashboard](https://ai-spend-radar.netlify.app)

The application is publicly hosted on Netlify and requires no installation, authentication, or API keys.

**Hosting:** Netlify  
**Architecture:** Static HTML, CSS, JavaScript and JSON  
**Dataset:** 10 prospect records  
**Reference date:** December 11, 2026  
**Automated tests:** 86 passed

## Quick start

Use Python 3.10 or newer and a browser. The dashboard uses HTML, CSS, vanilla JavaScript, local CSV and JSON, and Python’s standard-library HTTP server. It requires no package installation. Node.js is needed to execute the JavaScript parity test.

After cloning or downloading the repository, run these commands from its parent directory:

```sh
cd ai-spend-radar
python3 -m http.server 8001 --bind 127.0.0.1 --directory build
```

Open [http://127.0.0.1:8001/](http://127.0.0.1:8001/). If another service owns port 8001, substitute an unused port such as 8002 in the command and browser URL. Keep the server running while using the dashboard.

In a second terminal from the project root:

```sh
python3 build/tests/test_scoring.py -v
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --as-of 2026-12-11 --build-dir build
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --as-of 2026-12-11 --write-json
```

The last command regenerates `build/data/prospects.json` after validation passes. To preview the export, use `--write-json /tmp/prospects-preview.json`. The historical run returns 10 records, 0 errors and 4 warnings. Add `--strict-manual` to treat missing attestations for historically fully verified records as errors. The expected strict result is 3 errors and 1 warning.

![Dashboard overview with priority accounts and research limitations](build/assets/screenshots/overview.png)

[Company profile](build/assets/screenshots/company-profile.png) · [Mobile overview](build/assets/screenshots/mobile-overview.png)

## Research reruns

The **2026-12-11 historical snapshot** is the fixed assignment baseline. A monthly rerun uses a new reference date, a newly researched CSV and a separate release. Keep the historical files archived and use a scratch copy of the build until the new release is ready.

1. Choose an ISO reference date and calculate the preceding funding window from `build/data/scoring-rules.json` (currently 183 days).
2. Run the discovery prompt from the dashboard or [Claude research workflow](prompts/research/README.md) with the window and funding criteria.
3. Verify funding date, stage, currency and new money against independent editorial sources. Record conflicts and USD conversion assumptions.
4. Check documented India HQ or meaningful Indian operations and whether the core product is AI for business customers.
5. Identify a named founder or finance leader and source the role. Record gaps explicitly.
6. Save source URLs and label company statements, tracker results, editorial corroboration and unresolved checks. Record manual attestation only after human review.
7. Apply the rubric to sourced evidence. Label spending hypotheses and flag decisions that depend on analyst judgment.
8. Update the candidate CSV in the scratch copy with schema-compatible fields and consistent scores and ranks.
9. Validate with the new date. Review stale scores, ranks and all warnings, reconcile the scratch CSV and rerun until it is ready.
10. Generate JSON with the same date once normal validation passes.
11. Update the scratch release metadata and correction log. Serve or reload that build and check its date, ranking and warnings.
12. Prepare personalized outreach drafts from supported triggers and clearly labelled hypotheses. Confirm contact access, sender identity, customer status and approvals before any send.

Run these commands from the scratch project root. Replace the example date with the selected reference date.

```sh
AS_OF=2027-01-11
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --as-of "$AS_OF" --build-dir build
python3 build/tests/validate_dataset.py --csv build/data/prospects.csv --as-of "$AS_OF" --write-json
```

Discovery and source review are manual. The dashboard reads local release files and does not collect live funding data.

## Project map

- [Dashboard build](build/README.md), [historical prospects](build/data/prospects.csv) and [scoring rules](build/data/scoring-rules.json).
- [Claude research workflow](prompts/research/README.md) and [live modification guide](documents/claude-live-modification-guide.md).
- [Release metadata](build/data/metadata.json) and [validator correction log](build/data/correction-log.json).

## Contributions and limits

Claude authored the original research, dataset, scoring rubric and engine, validator and tests, prompt library, workflow, strategy and draft outreach. ChatGPT independently reran the initial tests and supplied additional public-source findings and claim-level review notes. Codex integrated the build, prepared and validated the historical release, fixed a validator bug and added regressions, implemented and tested the dashboard, and produced the final documents.

The ten records are provisional. The three stored “fully verified” labels are historical Claude assessments, and all ten manual attestations are pending. Clueso’s source independence remains unresolved. HQ, India presence, decision-maker and customer-status gaps require human review. The validator checks the dataset and score calculations. It cannot establish factual accuracy or source independence. All outreach is hypothetical.
