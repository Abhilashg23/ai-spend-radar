#!/usr/bin/env python3
"""Tests for the AI Spend Radar scoring and validation logic.

Run from the project root:   python3 build/tests/test_scoring.py -v
or:                          python3 -m unittest discover -s build/tests -v

Standard library only. Fixture companies are synthetic ("Company A" ...) and are not
prospect records. The search tests use real company names only to check name matching.
The JavaScript parity test is skipped when Node is not installed.
"""
from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import itertools
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_dataset as vd  # noqa: E402

RULES = vd.load_rules(vd.DEFAULT_RULES)
AS_OF = "2026-12-11"
JS_PATH = vd.BUILD_DIR / "js" / "scoring.js"

COLUMNS = (RULES["schema"]["baseline_columns"] + RULES["schema"]["required_additional_columns"]
           + RULES["schema"]["optional_columns"])


def make_row(name: str = "Alpha Test Co", **over) -> dict:
    """Synthetic, internally consistent row. Expected total 80 at AS_OF (arithmetic done by hand):
    recency 15 + round 10 + india 15 + spend (6+4+3=13) + decision 10 + source 10 + fit (3+2+2=7) = 80."""
    slug = "".join(c for c in name.lower() if c.isalnum())
    row = {
        "company_name": name,
        "website": f"https://{slug}.example.com",
        "headquarters": "Test City",
        "india_presence": "India HQ (synthetic)",
        "business_model": "Synthetic test business",
        "funding_date": "2026-10-20",
        "funding_amount": "5000000",
        "funding_currency": "USD",
        "funding_stage": "Series A",
        "funding_source_url": f"https://news-{slug}.example.com/a",
        "secondary_source_url": f"https://wire-{slug}.example.org/b",
        "decision_maker": "Test Person",
        "decision_maker_role": "Co-founder and CEO",
        "decision_maker_source_url": f"https://news-{slug}.example.com/p",
        "observed_trigger": "Synthetic fact",
        "inferred_pain_point": "Synthetic need (inferred)",
        "why_volopay_now": "Synthetic reason (inferred)",
        "recency_score": "15", "round_score": "10", "india_score": "15", "spend_score": "13",
        "d1_compute_score": "6", "d2_international_score": "4", "d3_scaleup_score": "3",
        "decision_maker_score": "10", "source_score": "10", "product_fit_score": "7",
        "g1_headcount_score": "3", "g2_footprint_score": "2", "g3_vendor_score": "2",
        "total_score": "80", "confidence": "Medium", "verification_status": "PARTIALLY_VERIFIED",
        "rank": "1", "gate_status": "PASS", "volopay_customer_status": "UNKNOWN",
        "finance_leader_found": "NO", "data_gaps": "None",
        "funding_amount_usd_equivalent": "5000000", "usd_equivalent_basis": "stated",
        "hq_status": "CONFIRMED",
        "id": slug, "additional_source_urls": "", "manual_verification": "", "manual_verification_note": "",
    }
    row.update({k: str(v) for k, v in over.items()})
    return row


def make_dataset(n: int) -> list:
    """n identical-score rows. Totals tie everywhere, so the order is decided by the final
    alphabetical key: 'Company A' is rank 1, 'Company B' rank 2, and so on."""
    rows = []
    for i in range(n):
        letter = chr(ord("A") + i)
        rows.append(make_row(f"Company {letter}", rank=str(i + 1)))
    return rows


def to_typed(row: dict) -> dict:
    typed = dict(row)
    for col in RULES["schema"]["integer_columns"]:
        typed[col] = int(row[col])
    for col in RULES["schema"]["number_columns"]:
        typed[col] = float(row[col])
    return typed


class TmpDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_csv(self, rows: list, columns: list | None = None, name: str = "prospects.csv") -> Path:
        path = self.tmp / name
        with open(path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns or COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        return path

    def run_rows(self, rows: list, as_of: str = AS_OF, **kw) -> vd.Result:
        return vd.run_validation(self.write_csv(rows), RULES, as_of, **kw)

    def cli(self, argv: list) -> tuple:
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = vd.main(argv)
        return code, buf.getvalue(), err.getvalue()


class TestRecency(unittest.TestCase):
    def points(self, days: int) -> dict:
        funding = dt.date.fromisoformat(AS_OF) - dt.timedelta(days=days)
        return vd.recency_score(funding.isoformat(), AS_OF, RULES)

    def test_tier_boundaries_are_inclusive_on_both_ends(self):
        expected = {0: 15, 60: 15, 61: 10, 120: 10, 121: 5, 183: 5}
        for days, pts in expected.items():
            with self.subTest(days=days):
                r = self.points(days)
                self.assertEqual((r["points"], r["eligible"]), (pts, True))

    def test_outside_window_and_future(self):
        r = self.points(184)
        self.assertEqual((r["points"], r["eligible"], r["reason"]), (0, False, "OUTSIDE_WINDOW"))
        r = self.points(-1)
        self.assertEqual((r["points"], r["eligible"], r["reason"]), (0, False, "FUTURE_DATED"))

    def test_invalid_dates(self):
        for bad in ("2026-02-30", "20261011", "", "11/12/2026", "2026-13-01"):
            with self.subTest(bad=bad):
                self.assertEqual(vd.recency_score(bad, AS_OF, RULES)["reason"], "INVALID_DATE")

    def test_window_start_matches_documented_dates(self):
        r = vd.recency_score("2026-06-11", AS_OF, RULES)
        self.assertEqual((r["days"], r["eligible"]), (183, True))
        self.assertFalse(vd.recency_score("2026-06-10", AS_OF, RULES)["eligible"])


class TestRoundFit(unittest.TestCase):
    def test_threshold_boundaries(self):
        cases = [
            (2_999_999, 0, "ROUND_BELOW_FLOOR"),
            (3_000_000, 10, "OK"),
            (25_000_000, 10, "OK"),
            (25_000_001, 6, "OK"),
            (40_000_000, 6, "OK"),
            (40_000_001, 0, "ROUND_ABOVE_RANGE"),
            (0, 0, "INVALID_AMOUNT"),
            (-5, 0, "INVALID_AMOUNT"),
        ]
        for usd, pts, reason in cases:
            with self.subTest(usd=usd):
                r = vd.round_fit_score(usd, RULES)
                self.assertEqual((r["points"], r["reason"]), (pts, reason))

    def test_non_numeric(self):
        self.assertEqual(vd.round_fit_score("abc", RULES)["reason"], "INVALID_AMOUNT")
        self.assertEqual(vd.round_fit_score(None, RULES)["reason"], "INVALID_AMOUNT")


class TestValidScoring(TmpDirCase):
    def test_hand_calculated_total(self):
        res = self.run_rows([make_row()] * 1, min_prospects=1, max_prospects=15)
        self.assertEqual(res.report.errors, [], [i.message for i in res.report.errors])
        self.assertEqual(res.computed[0]["total_score"], 80)
        self.assertEqual(res.computed[0]["spend_score"], 13)
        self.assertEqual(res.computed[0]["product_fit_score"], 7)

    def test_ten_valid_rows_pass_with_no_errors(self):
        res = self.run_rows(make_dataset(10))
        self.assertEqual(res.report.errors, [], [i.message for i in res.report.errors])
        self.assertEqual(res.eligible_count, 10)
        self.assertEqual(res.mode, "historical")

    def test_prospect_count_range_is_10_to_15(self):
        for n, ok in ((9, False), (10, True), (15, True), (16, False)):
            with self.subTest(n=n):
                res = self.run_rows(make_dataset(n))
                self.assertEqual(res.report.has("PROSPECT_COUNT", "error"), not ok)

    def test_count_limits_can_be_overridden(self):
        res = self.run_rows(make_dataset(9), min_prospects=1, max_prospects=100)
        self.assertFalse(res.report.has("PROSPECT_COUNT"))


class TestStoredScoreDiscrepancies(TmpDirCase):
    def test_wrong_stored_total_is_an_error_in_historical_mode(self):
        res = self.run_rows([make_row(total_score=79)], min_prospects=1)
        self.assertTrue(res.report.has("STORED_TOTAL_SCORE_MISMATCH", "error"))
        self.assertEqual(res.computed[0]["total_score"], 80)  # recalculated, not forced

    def test_wrong_spend_sum(self):
        res = self.run_rows([make_row(spend_score=14, total_score=81)], min_prospects=1)
        self.assertTrue(res.report.has("STORED_SPEND_SCORE_MISMATCH", "error"))

    def test_wrong_stored_rank(self):
        rows = make_dataset(10)
        rows[0]["rank"] = "7"
        res = self.run_rows(rows)
        self.assertTrue(res.report.has("STORED_RANK_MISMATCH", "error"))

    def test_rerun_mode_treats_time_dependent_mismatch_as_stale_info(self):
        # 2027-01-15 is 87 days after 2026-10-20: tier B, 10 points instead of the stored 15.
        res = self.run_rows([make_row()], as_of="2027-01-15", min_prospects=1)
        self.assertEqual(res.mode, "rerun")
        self.assertTrue(res.report.has("STALE_STORED_RECENCY_SCORE", "info"))
        self.assertTrue(res.report.has("STALE_STORED_TOTAL_SCORE", "info"))
        self.assertEqual(res.report.errors, [])
        self.assertEqual(res.computed[0]["recency_score"], 10)
        self.assertEqual(res.computed[0]["total_score"], 75)

    def test_rerun_mode_still_errors_on_time_independent_mismatch(self):
        res = self.run_rows([make_row(product_fit_score=9)], as_of="2027-01-15", min_prospects=1)
        self.assertTrue(res.report.has("STORED_PRODUCT_FIT_SCORE_MISMATCH", "error"))

    def test_detect_discrepancies_does_not_mutate_inputs(self):
        stored = to_typed(make_row(total_score=70))
        computed = vd.score_prospect(stored, RULES, AS_OF)
        before = dict(stored)
        found = vd.detect_discrepancies(stored, computed, 1, "historical")
        self.assertEqual(stored, before)
        self.assertEqual([d["field"] for d in found], ["total_score"])


class TestReferenceDates(TmpDirCase):
    def test_default_as_of_is_the_historical_date(self):
        res = vd.run_validation(self.write_csv(make_dataset(10)), RULES)
        self.assertEqual((res.as_of, res.mode), ("2026-12-11", "historical"))

    def test_future_rerun_date_outside_window_fails_eligibility(self):
        res = self.run_rows([make_row()], as_of="2027-06-01", min_prospects=1)
        self.assertTrue(res.report.has("OUTSIDE_WINDOW", "error"))
        self.assertEqual(res.eligible_count, 0)

    def test_funding_after_as_of_is_future_dated(self):
        res = self.run_rows([make_row()], as_of="2026-10-01", min_prospects=1)
        self.assertTrue(res.report.has("FUTURE_DATED", "error"))

    def test_historical_mode_rejects_other_dates(self):
        with self.assertRaises(vd.FatalError):
            vd.run_validation(self.write_csv([make_row()]), RULES, "2027-01-15", mode="historical")

    def test_invalid_as_of_is_fatal(self):
        with self.assertRaises(vd.FatalError):
            vd.run_validation(self.write_csv([make_row()]), RULES, "15-01-2027")


class TestRankingTies(unittest.TestCase):
    def rows(self) -> list:
        def r(name, **o):
            base = dict(india_score=15, d1_compute_score=0, d2_international_score=0, d3_scaleup_score=0,
                        decision_maker_score=10, funding_date="2026-12-01")
            base.update(o)
            return to_typed(make_row(name, **base))
        return [
            r("Zeta"),
            r("Bravo", india_score=8, d3_scaleup_score=7),
            r("Charlie", decision_maker_score=8, d1_compute_score=2),
            r("Delta", funding_date="2026-11-01"),
            r("alpha"),
        ]

    def rank_names(self, rows: list) -> list:
        items = [{"index": i, "row": r, "computed": vd.score_prospect(r, RULES, AS_OF)} for i, r in enumerate(rows)]
        return [it["row"]["company_name"] for it in vd.rank_prospects(items, RULES)]

    def test_totals_really_tie(self):
        totals = {vd.score_prospect(r, RULES, AS_OF)["total_score"] for r in self.rows()}
        self.assertEqual(totals, {67})

    def test_tie_break_order(self):
        # equal totals -> india desc -> decision maker desc -> funding date desc -> name asc
        self.assertEqual(self.rank_names(self.rows()), ["alpha", "Zeta", "Delta", "Charlie", "Bravo"])

    def test_order_is_independent_of_input_order(self):
        expected = self.rank_names(self.rows())
        for perm in itertools.permutations(self.rows()):
            self.assertEqual(self.rank_names(list(perm)), expected)

    def test_ranks_are_sequential(self):
        items = [{"index": i, "row": r, "computed": vd.score_prospect(r, RULES, AS_OF)} for i, r in enumerate(self.rows())]
        self.assertEqual([it["rank"] for it in vd.rank_prospects(items, RULES)], [1, 2, 3, 4, 5])


class TestDuplicatesAndRequiredFields(TmpDirCase):
    def test_duplicate_company_names_including_punctuation_variants(self):
        rows = make_dataset(10)
        rows[1]["company_name"] = "company-a"  # normalizes to the same key as "Company A"
        res = self.run_rows(rows)
        self.assertTrue(res.report.has("DUPLICATE_COMPANY", "error"))

    def test_duplicate_website(self):
        rows = make_dataset(10)
        rows[1]["website"] = rows[0]["website"]
        res = self.run_rows(rows)
        self.assertTrue(res.report.has("DUPLICATE_COMPANY", "error", "Company B"))

    def test_missing_decision_maker_is_an_eligibility_failure(self):
        rows = make_dataset(10)
        rows[2]["decision_maker"] = ""
        res = self.run_rows(rows)
        self.assertTrue(res.report.has("DECISION_MAKER_MISSING", "error", "Company C"))
        self.assertEqual(res.eligible_count, 9)
        self.assertTrue(res.report.has("INSUFFICIENT_QUALIFIED_PROSPECTS", "error"))

    def test_missing_required_text_field(self):
        res = self.run_rows([make_row(observed_trigger="")], min_prospects=1)
        self.assertTrue(res.report.has("MISSING_REQUIRED", "error"))

    def test_missing_score_cannot_be_recalculated(self):
        res = self.run_rows([make_row(d1_compute_score="")], min_prospects=1)
        self.assertTrue(res.report.has("NOT_COMPUTABLE", "error"))

    def test_non_integer_score(self):
        res = self.run_rows([make_row(india_score="15.5")], min_prospects=1)
        self.assertTrue(res.report.has("NOT_INTEGER", "error"))

    def test_disallowed_analyst_value(self):
        res = self.run_rows([make_row(india_score="12", total_score="77")], min_prospects=1)
        self.assertTrue(res.report.has("SCORE_VALUE_NOT_ALLOWED", "error"))

    def test_missing_column_is_fatal(self):
        columns = [c for c in COLUMNS if c != "hq_status"]
        path = self.write_csv([make_row()], columns=columns)
        with self.assertRaises(vd.FatalError):
            vd.run_validation(path, RULES, AS_OF)

    def test_duplicate_header_is_fatal(self):
        path = self.tmp / "dup.csv"
        path.write_text("company_name,company_name\nA,B\n", encoding="utf-8")
        with self.assertRaises(vd.FatalError):
            vd.run_validation(path, RULES, AS_OF)


class TestWebsiteUniqueness(TmpDirCase):
    def website_duplicates(self, result):
        return [
            issue.company for issue in result.report.errors
            if issue.code == "DUPLICATE_COMPANY" and issue.field == "website"
        ]

    def assert_shared_placeholder_allowed(self, placeholder):
        rows = make_dataset(2)
        for row in rows:
            row["website"] = placeholder
        result = self.run_rows(rows, min_prospects=2)
        self.assertEqual(result.report.errors, [])
        self.assertEqual([row["website"] for row in result.typed_rows], [placeholder] * 2)

    def test_multiple_not_verified_websites(self):
        self.assert_shared_placeholder_allowed("NOT_VERIFIED")

    def test_multiple_unknown_websites(self):
        self.assert_shared_placeholder_allowed("UNKNOWN")

    def test_multiple_not_found_websites(self):
        self.assert_shared_placeholder_allowed("NOT_FOUND")

    def test_duplicate_valid_websites_after_normalization(self):
        rows = make_dataset(2)
        rows[0]["website"] = "https://www.example.com/"
        rows[1]["website"] = "https://example.com"
        result = self.run_rows(rows, min_prospects=2)
        self.assertEqual(self.website_duplicates(result), ["Company B"])

    def test_duplicate_company_names_with_unknown_websites(self):
        rows = make_dataset(2)
        rows[1]["company_name"] = "company-a"
        for row in rows:
            row["website"] = "UNKNOWN"
        result = self.run_rows(rows, min_prospects=2)
        duplicates = [issue.field for issue in result.report.errors if issue.code == "DUPLICATE_COMPANY"]
        self.assertEqual(duplicates, ["company_name"])

    def test_blank_websites_are_required(self):
        rows = make_dataset(2)
        rows[0]["website"] = ""
        rows[1]["website"] = " "
        result = self.run_rows(rows, min_prospects=2)
        missing = [
            issue.company for issue in result.report.errors
            if issue.code == "MISSING_REQUIRED" and issue.field == "website"
        ]
        self.assertEqual(missing, ["Company A", "Company B"])
        self.assertEqual(self.website_duplicates(result), [])

    def test_invalid_website_url_is_reported(self):
        result = self.run_rows([make_row(website="https://")], min_prospects=1)
        self.assertTrue(any(
            issue.code == "INVALID_URL" and issue.field == "website"
            for issue in result.report.errors
        ))

    def test_mixed_urls_and_placeholders(self):
        rows = make_dataset(7)
        rows[1]["website"] = rows[2]["website"] = "NOT_VERIFIED"
        rows[3]["website"] = "UNKNOWN"
        rows[4]["website"] = "NOT_FOUND"
        rows[5]["website"] = rows[0]["website"]
        result = self.run_rows(rows, min_prospects=7)
        self.assertEqual(self.website_duplicates(result), ["Company F"])
        self.assertEqual(len(result.report.errors), 1)
        self.assertEqual(result.unknown_counts.get("website"), 4)


class TestUrls(TmpDirCase):
    def test_invalid_urls(self):
        for bad in ("ftp://x.example.com", "https://", "not a url", "example.com/path",
                    "http://example.com/a", "https://nodot", "https://exa mple.com", ""):
            with self.subTest(bad=bad):
                self.assertIsNotNone(vd.check_url(bad, RULES))

    def test_valid_urls(self):
        for good in ("https://example.com/a?b=1", "https://india.entrepreneur.com/?p=100634",
                     "https://news.ventureintelligence.com/private-equity/x-raises-$8-m-led-by-y"):
            with self.subTest(good=good):
                self.assertIsNone(vd.check_url(good, RULES))

    def test_invalid_source_url_in_dataset(self):
        res = self.run_rows([make_row(funding_source_url="http://insecure.example.com/a")], min_prospects=1)
        self.assertTrue(res.report.has("INVALID_URL", "error"))
        self.assertEqual(res.eligible_count, 0)

    def test_invalid_additional_url(self):
        res = self.run_rows([make_row(additional_source_urls="https://ok.example.com/a|garbage")], min_prospects=1)
        self.assertTrue(res.report.has("INVALID_URL", "error"))


class TestUnknownValues(TmpDirCase):
    def test_unverified_website_is_allowed_and_counted(self):
        res = self.run_rows([make_row(website="NOT_VERIFIED")], min_prospects=1)
        self.assertEqual(res.report.errors, [])
        self.assertEqual(res.unknown_counts.get("website"), 1)

    def test_unknown_values_are_not_allowed_in_other_required_fields(self):
        res = self.run_rows([make_row(decision_maker="UNKNOWN")], min_prospects=1)
        self.assertTrue(res.report.has("DECISION_MAKER_MISSING", "error"))
        res = self.run_rows([make_row(headquarters="NOT_FOUND")], min_prospects=1)
        self.assertTrue(res.report.has("UNKNOWN_NOT_ALLOWED", "error"))

    def test_unknown_values_survive_json_conversion_unchanged(self):
        res = self.run_rows([make_row(website="NOT_VERIFIED", hq_status="UNKNOWN")], min_prospects=1)
        out = vd.build_json(res, RULES)
        self.assertEqual(out["prospects"][0]["website"], "NOT_VERIFIED")
        self.assertEqual(out["prospects"][0]["hq_status"], "UNKNOWN")


class TestEligibility(TmpDirCase):
    def codes(self, **over) -> vd.Report:
        return self.run_rows([make_row(**over)], min_prospects=1).report

    def test_stage_not_allowed(self):
        self.assertTrue(self.codes(funding_stage="Series C").has("STAGE_NOT_ALLOWED", "error"))

    def test_stage_with_parenthetical_is_matched_but_warned(self):
        rep = self.codes(funding_stage="Series A extension (round total 15.5M)")
        self.assertFalse(rep.has("STAGE_NOT_ALLOWED"))
        self.assertTrue(rep.has("STAGE_HAS_PARENTHETICAL", "warning"))

    def test_round_below_floor_and_above_range(self):
        self.assertTrue(self.codes(funding_amount="2999999", funding_amount_usd_equivalent="2999999",
                                   round_score="0", total_score="70").has("ROUND_BELOW_FLOOR", "error"))
        self.assertTrue(self.codes(funding_amount="40000001", funding_amount_usd_equivalent="40000001",
                                   round_score="0", total_score="70").has("ROUND_ABOVE_RANGE", "error"))

    def test_non_usd_round_needs_a_basis(self):
        rep = self.codes(funding_currency="INR", funding_amount="400000000", funding_amount_usd_equivalent="4200000",
                         usd_equivalent_basis="")
        self.assertTrue(rep.has("USD_BASIS_MISSING", "error"))
        rep = self.codes(funding_currency="INR", funding_amount="400000000", funding_amount_usd_equivalent="4200000",
                         usd_equivalent_basis="outlet-reported approximate")
        self.assertFalse(rep.has("USD_BASIS_MISSING"))

    def test_usd_equivalent_must_match_usd_amount(self):
        self.assertTrue(self.codes(funding_amount_usd_equivalent="6000000").has("USD_EQUIVALENT_MISMATCH", "error"))

    def test_existing_customer_is_excluded(self):
        self.assertTrue(self.codes(volopay_customer_status="CONFIRMED_CUSTOMER").has("EXISTING_CUSTOMER", "error"))

    def test_gate_status_must_pass(self):
        self.assertTrue(self.codes(gate_status="FAIL").has("GATE_NOT_PASS", "error"))


class TestSourceIndependence(TmpDirCase):
    def codes(self, **over) -> vd.Report:
        return self.run_rows([make_row(**over)], min_prospects=1).report

    def test_same_registrable_domain_is_an_error(self):
        rep = self.codes(funding_source_url="https://india.entrepreneur.com/a",
                         secondary_source_url="https://entrepreneur.com/b")
        self.assertTrue(rep.has("SAME_DOMAIN_SOURCES", "error"))

    def test_identical_urls(self):
        rep = self.codes(funding_source_url="https://a.example.com/x", secondary_source_url="https://a.example.com/x")
        self.assertTrue(rep.has("DUPLICATE_SOURCE", "error"))

    def test_different_domains_are_necessary_not_sufficient(self):
        rep = self.codes(funding_source_url="https://menafn.com/1/x", secondary_source_url="https://dealroom.co/y")
        self.assertEqual(rep.errors, [])  # different domains pass the hard check ...
        self.assertTrue(rep.has("NON_INDEPENDENT_SOURCE", "warning"))  # ... but are not treated as proven independence
        self.assertTrue(rep.has("INDEPENDENT_SOURCE_COUNT_LOW", "warning"))

    def test_additional_independent_sources_clear_the_count_warning(self):
        rep = self.codes(funding_source_url="https://menafn.com/1/x", secondary_source_url="https://news-b.example.org/y",
                         additional_source_urls="https://wire-c.example.net/z")
        self.assertFalse(rep.has("INDEPENDENT_SOURCE_COUNT_LOW"))
        self.assertTrue(rep.has("NON_INDEPENDENT_SOURCE", "warning"))

    def test_two_part_suffix_domains(self):
        self.assertEqual(vd.registrable_domain("news.bbc.co.uk", RULES), "bbc.co.uk")
        self.assertEqual(vd.registrable_domain("www.example.com", RULES), "example.com")


class TestVerificationStatus(TmpDirCase):
    def codes(self, strict: bool = False, **over) -> vd.Report:
        return self.run_rows([make_row(verification_status="FULLY_VERIFIED", **over)],
                             min_prospects=1, strict_manual=strict).report

    def test_overclaim_when_website_missing(self):
        self.assertTrue(self.codes(website="NOT_VERIFIED", manual_verification="ATTESTED")
                        .has("FULLY_VERIFIED_OVERCLAIM", "error"))

    def test_overclaim_when_hq_unresolved(self):
        self.assertTrue(self.codes(hq_status="CONFLICTING", manual_verification="ATTESTED")
                        .has("FULLY_VERIFIED_OVERCLAIM", "error"))

    def test_overclaim_when_source_score_low(self):
        self.assertTrue(self.codes(source_score="6", total_score="76", manual_verification="ATTESTED")
                        .has("FULLY_VERIFIED_OVERCLAIM", "error"))

    def test_preconditions_met_but_not_attested_is_only_a_warning(self):
        rep = self.codes()
        self.assertFalse(rep.has("FULLY_VERIFIED_OVERCLAIM"))
        self.assertTrue(rep.has("MANUAL_ATTESTATION_MISSING", "warning"))
        self.assertEqual(rep.errors, [])

    def test_strict_manual_makes_it_an_error(self):
        self.assertTrue(self.codes(strict=True).has("MANUAL_ATTESTATION_MISSING", "error"))

    def test_attested_has_no_complaint(self):
        rep = self.codes(manual_verification="ATTESTED")
        self.assertFalse(rep.has("MANUAL_ATTESTATION_MISSING"))
        self.assertEqual(rep.errors, [])

    def test_script_never_upgrades_partial_to_full(self):
        res = self.run_rows([make_row(manual_verification="ATTESTED")], min_prospects=1)
        self.assertEqual(res.typed_rows[0]["verification_status"], "PARTIALLY_VERIFIED")
        self.assertEqual(vd.build_json(res, RULES)["prospects"][0]["verification_status"], "PARTIALLY_VERIFIED")


class TestClaimsLint(TmpDirCase):
    def codes(self, **over) -> vd.Report:
        return self.run_rows([make_row(**over)], min_prospects=1).report

    def test_banned_phrases(self):
        for field, text in (
            ("why_volopay_now", "Guaranteed to cut costs (inferred)"),
            ("inferred_pain_point", "Needs GST-ready books (inferred)"),
            ("why_volopay_now", "Lower FX charges for AI vendors (inferred)"),
            ("why_volopay_now", "Saves 20% on spend (inferred)"),
            ("observed_trigger", "Accepted by all AI vendors"),
        ):
            with self.subTest(text=text):
                self.assertTrue(self.codes(**{field: text}).has("UNSUPPORTED_CLAIM", "error"))

    def test_clean_text_passes(self):
        self.assertFalse(self.codes().has("UNSUPPORTED_CLAIM"))

    def test_inference_must_be_labelled(self):
        self.assertTrue(self.codes(why_volopay_now="Needs approvals").has("INFERENCE_NOT_LABELLED", "warning"))


class TestBaselineIsReportOnly(TmpDirCase):
    def test_difference_is_reported_not_forced(self):
        res = self.run_rows([make_row()], min_prospects=1, baseline={"Alpha Test Co": 99, "Missing Co": 50})
        self.assertTrue(res.report.has("BASELINE_DIFFERENCE", "warning"))
        self.assertTrue(res.report.has("BASELINE_COMPANY_ABSENT", "info"))
        self.assertEqual(res.computed[0]["total_score"], 80)


class TestSearch(unittest.TestCase):
    NAMES = ["Ringg AI", "NeuralGarage", "Shamrock AI", "Hunar.AI", "Clueso",
             "Karta AI", "Disseqt AI", "Navana.ai", "Revspot", "Runable"]

    def test_exact_company_name(self):
        self.assertEqual(vd.search_companies(self.NAMES, "disseqt"), ["Disseqt AI"])
        self.assertEqual(vd.search_companies(self.NAMES, "Clueso"), ["Clueso"])

    def test_punctuation_and_spacing_are_ignored(self):
        self.assertEqual(vd.search_companies(self.NAMES, "hunar ai"), ["Hunar.AI"])
        self.assertEqual(vd.search_companies(self.NAMES, "navana.AI"), ["Navana.ai"])

    def test_substring_ai_matches_only_names_that_contain_it(self):
        # NeuralGarage, Clueso, Revspot and Runable do not contain "ai".
        self.assertEqual(vd.search_companies(self.NAMES, "AI"),
                         ["Ringg AI", "Shamrock AI", "Hunar.AI", "Karta AI", "Disseqt AI", "Navana.ai"])

    def test_partial_and_empty_and_no_match(self):
        self.assertEqual(vd.search_companies(self.NAMES, "garage"), ["NeuralGarage"])
        self.assertEqual(vd.search_companies(self.NAMES, "ru"), ["Runable"])
        self.assertEqual(vd.search_companies(self.NAMES, ""), self.NAMES)
        self.assertEqual(vd.search_companies(self.NAMES, "xyz"), [])


class TestDependencyLint(TmpDirCase):
    def lint(self, files: dict) -> list:
        for name, text in files.items():
            p = self.tmp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return vd.lint_external_dependencies(self.tmp, RULES)

    def test_localhost_and_relative_requests_are_allowed(self):
        v = self.lint({
            "index.html": '<script src="js/app.js"></script><link rel="stylesheet" href="css/styles.css">'
                          '<a href="https://news.example.com/story">source</a>',
            "js/app.js": 'fetch("data/prospects.json"); fetch("http://localhost:8000/data/a.json");'
                         'fetch("http://127.0.0.1:8000/x"); fetch("http://localhost/y");',
        })
        self.assertEqual(v, [])

    def test_external_script_stylesheet_and_fetch_are_flagged(self):
        v = self.lint({
            "index.html": '<script src="https://cdn.example.com/lib.js"></script>'
                          '<link rel="stylesheet" href="//fonts.example.com/f.css">',
            "css/styles.css": '@import url("https://fonts.example.com/x.css"); body{background:url(https://img.example.com/a.png)}',
            "js/app.js": 'fetch("https://api.example.com/x"); const w = new WebSocket("wss://ws.example.com/s");',
        })
        found = {(f, label) for f, _line, label, _url in v}
        self.assertIn(("index.html", "script src"), found)
        self.assertIn(("index.html", "link href"), found)
        self.assertIn(("css/styles.css", "css @import"), found)
        self.assertIn(("css/styles.css", "css url()"), found)
        self.assertIn(("js/app.js", "fetch"), found)
        self.assertIn(("js/app.js", "worker/socket"), found)

    def test_tests_directory_is_not_scanned(self):
        v = self.lint({"tests/sample.js": 'fetch("https://api.example.com/x");'})
        self.assertEqual(v, [])


class TestDiscovery(TmpDirCase):
    def test_finds_dataset_in_evidence_and_research_only(self):
        header = ",".join(COLUMNS)
        (self.tmp / "evidence" / "step7").mkdir(parents=True)
        (self.tmp / "research").mkdir()
        (self.tmp / "documents").mkdir()
        (self.tmp / "evidence" / "step7" / "final.csv").write_text(header + "\n", encoding="utf-8")
        (self.tmp / "research" / "notes.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (self.tmp / "documents" / "ignored.csv").write_text(header + "\n", encoding="utf-8")
        found = vd.find_candidate_csvs(self.tmp, RULES)
        self.assertEqual([p.name for p in found], ["final.csv"])

    def test_discover_cli_reports_missing(self):
        code, out, _ = self.cli(["--discover", "--project-root", str(self.tmp)])
        self.assertEqual(code, vd.EXIT_FATAL)
        self.assertIn("No candidate CSV", out)


class TestCliAndJson(TmpDirCase):
    def test_exit_codes(self):
        good = self.write_csv(make_dataset(10), name="good.csv")
        code, out, _ = self.cli(["--csv", str(good)])
        self.assertEqual(code, vd.EXIT_OK, out)
        self.assertIn("RESULT: PASS", out)
        self.assertIn("VERIFICATION LIMITATIONS", out)

        bad_rows = make_dataset(10)
        bad_rows[0]["total_score"] = "1"
        bad = self.write_csv(bad_rows, name="bad.csv")
        code, out, _ = self.cli(["--csv", str(bad)])
        self.assertEqual(code, vd.EXIT_VALIDATION)
        self.assertIn("RESULT: FAIL", out)

        code, _, err = self.cli(["--csv", str(self.tmp / "missing.csv")])
        self.assertEqual(code, vd.EXIT_FATAL)
        self.assertIn("FATAL", err)

        code, _, err = self.cli(["--csv", str(good), "--rules", str(self.tmp / "nope.json")])
        self.assertEqual(code, vd.EXIT_FATAL)

        code, _, err = self.cli(["--csv", str(good), "--as-of", "not-a-date"])
        self.assertEqual(code, vd.EXIT_FATAL)

    def test_write_json_round_trip_and_types(self):
        good = self.write_csv(make_dataset(10), name="good.csv")
        target = self.tmp / "out" / "prospects.json"
        code, _, _ = self.cli(["--csv", str(good), "--write-json", str(target)])
        self.assertEqual(code, vd.EXIT_OK)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["metadata"]["record_count"], 10)
        self.assertEqual(data["metadata"]["mode"], "historical")
        first = data["prospects"][0]
        self.assertEqual(first["company_name"], "Company A")
        self.assertIsInstance(first["total_score"], int)
        self.assertIsInstance(first["funding_amount"], int)
        self.assertEqual(first["computed"]["total_score"], 80)
        self.assertEqual(first["recalculated_rank"], 1)
        self.assertIn("limitations", data)
        self.assertEqual(data["metadata"]["stored_verification_distribution"], {"PARTIALLY_VERIFIED": 10})

    def test_json_not_written_when_errors_exist_unless_forced(self):
        rows = make_dataset(10)
        rows[0]["total_score"] = "1"
        bad = self.write_csv(rows, name="bad.csv")
        target = self.tmp / "p.json"
        code, out, _ = self.cli(["--csv", str(bad), "--write-json", str(target)])
        self.assertEqual(code, vd.EXIT_VALIDATION)
        self.assertFalse(target.exists())
        self.assertIn("JSON not written", out)
        code, _, _ = self.cli(["--csv", str(bad), "--write-json", str(target), "--force-json"])
        self.assertEqual(code, vd.EXIT_VALIDATION)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["prospects"][0]["total_score"], 1)  # stored value preserved
        self.assertEqual(data["prospects"][0]["computed"]["total_score"], 80)  # recalculated beside it
        self.assertTrue(data["prospects"][0]["discrepancies"])

    def test_build_dir_lint_is_wired_into_the_cli(self):
        good = self.write_csv(make_dataset(10), name="good.csv")
        site = self.tmp / "site"
        site.mkdir()
        (site / "index.html").write_text('<script src="https://cdn.example.com/x.js"></script>', encoding="utf-8")
        code, out, _ = self.cli(["--csv", str(good), "--build-dir", str(site)])
        self.assertEqual(code, vd.EXIT_VALIDATION)
        self.assertIn("EXTERNAL_DEPENDENCY", out)


@unittest.skipUnless(shutil.which("node") and JS_PATH.exists(), "Node.js or scoring.js not available")
class TestJavaScriptParity(TmpDirCase):
    """scoring.js and validate_dataset.py must agree on scores, boundaries, ranking and search."""

    def run_node(self, payload: dict) -> dict:
        script = (
            "const S=require(process.argv[1]);const fs=require('fs');"
            "const d=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));const r=d.rules;const out={};"
            "out.recency=d.days.map(n=>{const t=new Date(Date.UTC(2026,11,11)-n*86400000).toISOString().slice(0,10);"
            "const x=S.recencyScore(t,d.asOf,r);return [x.points,x.eligible,x.reason];});"
            "out.round=d.usd.map(u=>{const x=S.roundFitScore(u,r);return [x.points,x.eligible,x.reason];});"
            "const ranked=S.rankProspects(d.rows,r,d.asOf);"
            "out.rank=ranked.map(x=>[x.prospect.company_name,x.rank,x.computed.total_score]);"
            "out.search=d.queries.map(q=>d.names.filter(n=>S.matchesCompanyQuery(n,q)));"
            "out.mode=[S.runMode(d.asOf,r),S.runMode('2027-02-01',r)];"
            "out.disc=S.detectDiscrepancies({recency_score:15,round_score:10,spend_score:13,product_fit_score:7,total_score:80,rank:1},"
            "{recency_score:10,round_score:10,spend_score:13,product_fit_score:7,total_score:75},1,'rerun').map(x=>[x.field,x.severity]);"
            "process.stdout.write(JSON.stringify(out));"
        )
        data = self.tmp / "payload.json"
        data.write_text(json.dumps(payload), encoding="utf-8")
        proc = subprocess.run(["node", "-e", script, str(JS_PATH), str(data)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_parity(self):
        days = [-1, 0, 60, 61, 120, 121, 183, 184]
        usd = [0, 2_999_999, 3_000_000, 25_000_000, 25_000_001, 40_000_000, 40_000_001]
        rows = [to_typed(make_row(f"Row {i}", india_score=[15, 8, 3][i % 3], d3_scaleup_score=[0, 3, 7][i % 3],
                                  decision_maker_score=[10, 8, 6][i % 3],
                                  funding_date=f"2026-1{i % 2}-0{1 + i % 8}")) for i in range(9)]
        names = TestSearch.NAMES
        queries = ["AI", "hunar ai", "garage", "", "xyz"]
        payload = {"rules": RULES, "asOf": AS_OF, "days": days, "usd": usd, "rows": rows, "names": names, "queries": queries}
        js = self.run_node(payload)

        py_recency = []
        for n in days:
            t = (dt.date.fromisoformat(AS_OF) - dt.timedelta(days=n)).isoformat()
            x = vd.recency_score(t, AS_OF, RULES)
            py_recency.append([x["points"], x["eligible"], x["reason"]])
        self.assertEqual(js["recency"], py_recency)

        py_round = [[x["points"], x["eligible"], x["reason"]] for x in (vd.round_fit_score(u, RULES) for u in usd)]
        self.assertEqual(js["round"], py_round)

        items = [{"index": i, "row": r, "computed": vd.score_prospect(r, RULES, AS_OF)} for i, r in enumerate(rows)]
        py_rank = [[it["row"]["company_name"], it["rank"], it["computed"]["total_score"]] for it in vd.rank_prospects(items, RULES)]
        self.assertEqual(js["rank"], py_rank)

        self.assertEqual(js["search"], [vd.search_companies(names, q) for q in queries])
        self.assertEqual(js["mode"], ["historical", "rerun"])
        self.assertEqual(js["disc"], [["recency_score", "info"], ["total_score", "info"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
