#!/usr/bin/env python3
"""AI Spend Radar dataset validator.

Python standard library only. Makes no network requests and never edits the CSV.

Exit codes
  0  no validation errors (warnings and info may still be printed)
  1  validation errors found
  2  fatal problem: missing or unreadable file, bad rules file, bad header, bad arguments

What this script can and cannot do
  - It recomputes recency, round fit, spend, product fit, total and rank, and compares
    them with the stored values. It never overwrites stored values.
  - Analyst-assigned sub-scores are evidence-dependent judgments. Only their allowed
    values and sums are checked.
  - It never assigns FULLY_VERIFIED. Preconditions are necessary, not sufficient.
  - URLs are syntax-checked only. Domain differences are necessary, not sufficient
    evidence of editorial independence.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import functools
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

EXIT_OK = 0
EXIT_VALIDATION = 1
EXIT_FATAL = 2

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCRIPT_DIR = Path(__file__).resolve().parent
BUILD_DIR = SCRIPT_DIR.parent
DEFAULT_RULES = BUILD_DIR / "data" / "scoring-rules.json"
DEFAULT_CSV = BUILD_DIR / "data" / "prospects.csv"
DEFAULT_JSON = BUILD_DIR / "data" / "prospects.json"

REQUIRED_RULE_KEYS = [
    "dates", "prospect_count", "eligibility", "recency", "round_fit", "analyst_judgments",
    "ranking", "schema", "sources", "verification", "claims_lint",
    "runtime_dependency_policy", "discovery",
]

# Issue codes that make a row ineligible as a qualified prospect.
ELIGIBILITY_CODES = {
    "INVALID_DATE", "FUTURE_DATED", "OUTSIDE_WINDOW",
    "INVALID_AMOUNT", "ROUND_BELOW_FLOOR", "ROUND_ABOVE_RANGE",
    "STAGE_NOT_ALLOWED", "INVALID_URL", "SAME_DOMAIN_SOURCES", "DUPLICATE_SOURCE",
    "DECISION_MAKER_MISSING", "GATE_NOT_PASS", "EXISTING_CUSTOMER",
}


class FatalError(Exception):
    """Problem that stops validation (exit code 2)."""


@dataclass
class Issue:
    severity: str  # error | warning | info
    code: str
    message: str
    company: str = ""
    field: str = ""


@dataclass
class Report:
    issues: list = field(default_factory=list)

    def add(self, severity: str, code: str, message: str, company: str = "", field_name: str = "") -> None:
        self.issues.append(Issue(severity, code, message, company, field_name))

    def of(self, severity: str) -> list:
        return [i for i in self.issues if i.severity == severity]

    @property
    def errors(self) -> list:
        return self.of("error")

    @property
    def warnings(self) -> list:
        return self.of("warning")

    @property
    def infos(self) -> list:
        return self.of("info")

    def codes(self, severity: str | None = None) -> list:
        return [i.code for i in self.issues if severity is None or i.severity == severity]

    def has(self, code: str, severity: str | None = None, company: str | None = None) -> bool:
        return any(
            i.code == code
            and (severity is None or i.severity == severity)
            and (company is None or i.company == company)
            for i in self.issues
        )


@dataclass
class Result:
    report: Report
    header: list
    raw_rows: list
    typed_rows: list
    computed: list          # parallel to typed_rows; None when not computable
    ranks: dict             # row index -> recalculated rank
    discrepancies: dict     # row index -> list of discrepancy dicts
    mode: str
    as_of: str
    eligible_count: int
    row_count: int
    limits: tuple
    unknown_counts: dict
    manual_counts: dict


# ----------------------------------------------------------------------------- rules

def load_rules(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except FileNotFoundError:
        raise FatalError(f"Rules file not found: {path}")
    except json.JSONDecodeError as exc:
        raise FatalError(f"Rules file is not valid JSON ({path}): {exc}")
    missing = [k for k in REQUIRED_RULE_KEYS if k not in rules]
    if missing:
        raise FatalError(f"Rules file missing keys: {', '.join(missing)}")
    if parse_iso_date(rules["dates"].get("historical_reference_date", "")) is None:
        raise FatalError("Rules: dates.historical_reference_date must be YYYY-MM-DD")
    for section in ("recency", "round_fit"):
        tiers = rules[section].get("tiers")
        if not tiers:
            raise FatalError(f"Rules: {section}.tiers is empty")
        for t in tiers:
            for key in ("min", "max", "min_inclusive", "max_inclusive", "points"):
                if key not in t:
                    raise FatalError(f"Rules: tier in {section} missing '{key}'")
    return rules


# ----------------------------------------------------------------------------- helpers

def parse_iso_date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or not ISO_DATE_RE.match(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def resolve_as_of(as_of: str | None, rules: dict) -> str:
    chosen = as_of or rules["dates"]["historical_reference_date"]
    if parse_iso_date(chosen) is None:
        raise FatalError(f"Invalid as-of date '{chosen}' (expected YYYY-MM-DD)")
    return chosen


def run_mode(as_of: str, rules: dict) -> str:
    return "historical" if as_of == rules["dates"]["historical_reference_date"] else "rerun"


def in_tier(value: float, tier: dict) -> bool:
    above = value >= tier["min"] if tier["min_inclusive"] else value > tier["min"]
    below = value <= tier["max"] if tier["max_inclusive"] else value < tier["max"]
    return above and below


def find_tier(value: float, tiers: list) -> dict | None:
    for tier in tiers:
        if in_tier(value, tier):
            return tier
    return None


def recency_score(funding_iso: str, as_of_iso: str, rules: dict) -> dict:
    funding = parse_iso_date(funding_iso)
    as_of = parse_iso_date(as_of_iso)
    if funding is None or as_of is None:
        return {"days": None, "points": 0, "eligible": False, "tier": None, "reason": "INVALID_DATE"}
    days = (as_of - funding).days
    if days < 0:
        return {"days": days, "points": 0, "eligible": False, "tier": None, "reason": "FUTURE_DATED"}
    if days > rules["dates"]["funding_window_days"]:
        return {"days": days, "points": 0, "eligible": False, "tier": None, "reason": "OUTSIDE_WINDOW"}
    tier = find_tier(days, rules["recency"]["tiers"])
    if tier is None:
        return {"days": days, "points": 0, "eligible": False, "tier": None, "reason": "NO_TIER"}
    return {"days": days, "points": tier["points"], "eligible": True, "tier": tier["label"], "reason": "OK"}


def round_fit_score(usd: Any, rules: dict) -> dict:
    try:
        v = float(usd)
    except (TypeError, ValueError):
        return {"points": 0, "eligible": False, "tier": None, "reason": "INVALID_AMOUNT"}
    if not math.isfinite(v) or v <= 0:
        return {"points": 0, "eligible": False, "tier": None, "reason": "INVALID_AMOUNT"}
    if v < rules["eligibility"]["min_round_usd"]:
        return {"points": 0, "eligible": False, "tier": None, "reason": "ROUND_BELOW_FLOOR"}
    if v > rules["eligibility"]["max_round_usd"]:
        return {"points": 0, "eligible": False, "tier": None, "reason": "ROUND_ABOVE_RANGE"}
    tier = find_tier(v, rules["round_fit"]["tiers"])
    if tier is None:
        return {"points": 0, "eligible": False, "tier": None, "reason": "NO_TIER"}
    return {"points": tier["points"], "eligible": True, "tier": tier["label"], "reason": "OK"}


def spend_score(d1: int, d2: int, d3: int) -> int:
    return d1 + d2 + d3


def product_fit_score(g1: int, g2: int, g3: int) -> int:
    return g1 + g2 + g3


def total_score(recency: int, round_pts: int, india: int, spend: int, decision: int, source: int, fit: int) -> int:
    return recency + round_pts + india + spend + decision + source + fit


ANALYST_INPUTS = [
    "india_score", "d1_compute_score", "d2_international_score", "d3_scaleup_score",
    "decision_maker_score", "source_score", "g1_headcount_score", "g2_footprint_score", "g3_vendor_score",
]


def score_prospect(row: dict, rules: dict, as_of: str) -> dict:
    """Recompute derived values. Stored values are ignored. Requires typed analyst inputs."""
    rec = recency_score(row.get("funding_date", ""), as_of, rules)
    rnd = round_fit_score(row.get("funding_amount_usd_equivalent"), rules)
    spend = spend_score(row["d1_compute_score"], row["d2_international_score"], row["d3_scaleup_score"])
    fit = product_fit_score(row["g1_headcount_score"], row["g2_footprint_score"], row["g3_vendor_score"])
    total = total_score(rec["points"], rnd["points"], row["india_score"], spend,
                        row["decision_maker_score"], row["source_score"], fit)
    return {
        "as_of": as_of,
        "recency_days": rec["days"],
        "recency_score": rec["points"],
        "recency_reason": rec["reason"],
        "recency_eligible": rec["eligible"],
        "round_score": rnd["points"],
        "round_reason": rnd["reason"],
        "round_eligible": rnd["eligible"],
        "spend_score": spend,
        "product_fit_score": fit,
        "total_score": total,
    }


def _sort_value(item: dict, field_name: str) -> Any:
    row, comp = item["row"], item["computed"]
    if field_name == "company_name_lower":
        return str(row.get("company_name", "")).lower()
    if field_name == "funding_date":
        return str(row.get("funding_date", ""))
    if field_name == "total_score":
        return comp["total_score"]
    return float(row.get(field_name) or 0)


def _compare(a: dict, b: dict, order: list) -> int:
    for key in order:
        direction = 1 if key["direction"] == "asc" else -1
        va, vb = _sort_value(a, key["field"]), _sort_value(b, key["field"])
        if va < vb:
            return -1 * direction
        if va > vb:
            return 1 * direction
    return 0


def rank_prospects(items: list, rules: dict) -> list:
    """items: [{'row':..., 'computed':...}]. Returns the items sorted best-first with sequential 'rank'.

    Fully deterministic: the last sort key is the lower-cased company name, so input
    order never changes the result.
    """
    order = rules["ranking"]["order"]
    ordered = sorted(items, key=functools.cmp_to_key(lambda a, b: _compare(a, b, order)))
    for i, item in enumerate(ordered, start=1):
        item["rank"] = i
    return ordered


TIME_DEPENDENT = {"recency_score", "total_score", "rank"}


def detect_discrepancies(stored: dict, computed: dict, rank: int, mode: str) -> list:
    """Compare stored with recomputed values. Never overwrites anything."""
    checks = [
        ("recency_score", stored.get("recency_score"), computed["recency_score"]),
        ("round_score", stored.get("round_score"), computed["round_score"]),
        ("spend_score", stored.get("spend_score"), computed["spend_score"]),
        ("product_fit_score", stored.get("product_fit_score"), computed["product_fit_score"]),
        ("total_score", stored.get("total_score"), computed["total_score"]),
        ("rank", stored.get("rank"), rank),
    ]
    out = []
    for name, stored_value, computed_value in checks:
        if stored_value is None or stored_value != computed_value:
            stale = mode == "rerun" and name in TIME_DEPENDENT
            out.append({
                "field": name, "stored": stored_value, "computed": computed_value,
                "severity": "info" if stale else "error", "stale": stale,
            })
    return out


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def matches_company_query(name: str, query: str) -> bool:
    q = normalize_name(query)
    return q == "" or q in normalize_name(name)


def search_companies(names: list, query: str) -> list:
    return [n for n in names if matches_company_query(n, query)]


# ----------------------------------------------------------------------------- values

def is_unknown(value: str, rules: dict) -> bool:
    return value.strip() in rules["schema"]["unknown_literals"]


def check_url(value: str, rules: dict) -> str | None:
    """Return None if the URL is syntactically acceptable, else a reason string."""
    v = (value or "").strip()
    if not v:
        return "empty"
    if re.search(r"\s", v):
        return "contains whitespace"
    try:
        p = urlparse(v)
        host = p.hostname
    except ValueError:
        return "unparseable"
    scheme = rules["sources"]["required_scheme"]
    if p.scheme != scheme:
        return f"scheme must be {scheme}"
    if not host or "." not in host or host.startswith(".") or host.endswith("."):
        return "invalid host"
    if not re.fullmatch(r"[a-z0-9.-]+", host, re.IGNORECASE):
        return "invalid characters in host"
    return None


def registrable_domain(host: str, rules: dict) -> str:
    h = host.lower().rstrip(".")
    if h.startswith("www."):
        h = h[4:]
    labels = h.split(".")
    if len(labels) <= 2:
        return h
    if ".".join(labels[-2:]) in rules["sources"]["multi_part_suffixes"]:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def url_host(url: str) -> str:
    try:
        return (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def is_non_independent(host: str, rules: dict) -> bool:
    return any(host == d or host.endswith("." + d) for d in rules["sources"]["non_independent_domains"])


def split_urls(value: str) -> list:
    return [u.strip() for u in (value or "").split("|") if u.strip()]


# ----------------------------------------------------------------------------- CSV

def read_csv(path: Path, rules: dict) -> tuple:
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            header = reader.fieldnames
            if not header:
                raise FatalError(f"CSV has no header: {path}")
            rows = []
            for line_no, raw in enumerate(reader, start=2):
                rows.append((line_no, raw))
    except FileNotFoundError:
        raise FatalError(f"CSV not found: {path}")
    except UnicodeDecodeError as exc:
        raise FatalError(f"CSV is not valid UTF-8 ({path}): {exc}")
    header = [h.strip() for h in header]
    dupes = sorted({h for h in header if header.count(h) > 1})
    if dupes:
        raise FatalError(f"Duplicate column names in header: {', '.join(dupes)}")
    schema = rules["schema"]
    required = schema["baseline_columns"] + schema["required_additional_columns"]
    missing = [c for c in required if c not in header]
    if missing:
        raise FatalError(f"CSV header missing required columns: {', '.join(missing)}")
    return header, rows


def type_row(raw: dict, rules: dict, report: Report, company: str) -> dict:
    schema = rules["schema"]
    typed = {k: (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k is not None}
    for col in schema["integer_columns"]:
        v = typed.get(col, "")
        if v in ("", None):
            report.add("error", "MISSING_REQUIRED", f"{col} is blank", company, col)
            typed[col] = None
        elif not re.fullmatch(r"-?\d+", v):
            report.add("error", "NOT_INTEGER", f"{col} must be an integer, got '{v}'", company, col)
            typed[col] = None
        else:
            typed[col] = int(v)
    for col in schema["number_columns"]:
        v = typed.get(col, "")
        if v in ("", None):
            typed[col] = None  # blank already reported by the required-field check
            continue
        try:
            n = float(v)
        except ValueError:
            report.add("error", "INVALID_AMOUNT", f"{col} is not a number: '{v}'", company, col)
            typed[col] = None
            continue
        if not math.isfinite(n) or n <= 0:
            report.add("error", "INVALID_AMOUNT", f"{col} must be positive and finite: '{v}'", company, col)
            typed[col] = None
        else:
            typed[col] = int(n) if n == int(n) else n
    return typed


# ----------------------------------------------------------------------------- row checks

def check_required_and_enums(raw: dict, rules: dict, report: Report, company: str) -> None:
    schema = rules["schema"]
    for col in schema["required_nonblank_fields"]:
        v = (raw.get(col) or "").strip()
        if v == "":
            code = "DECISION_MAKER_MISSING" if col.startswith("decision_maker") else "MISSING_REQUIRED"
            report.add("error", code, f"{col} is blank", company, col)
        elif is_unknown(v, rules) and col not in schema["unknown_allowed_fields"]:
            code = "DECISION_MAKER_MISSING" if col.startswith("decision_maker") else "UNKNOWN_NOT_ALLOWED"
            report.add("error", code, f"{col} is '{v}', which is not allowed for this field", company, col)
    for col, allowed in schema["enums"].items():
        v = (raw.get(col) or "").strip()
        if v == "" or (is_unknown(v, rules) and col in schema["unknown_allowed_fields"] and v in allowed):
            continue
        if v not in allowed:
            report.add("error", "ENUM_VALUE", f"{col} must be one of {allowed}, got '{v}'", company, col)
    status = (raw.get("gate_status") or "").strip()
    if status and status != rules["eligibility"]["required_gate_status"]:
        report.add("error", "GATE_NOT_PASS", f"gate_status is '{status}', must be PASS", company, "gate_status")
    if (raw.get("volopay_customer_status") or "").strip() in rules["eligibility"]["excluded_volopay_customer_status"]:
        report.add("error", "EXISTING_CUSTOMER", "Company is a confirmed Volopay customer (excluded by ICP)", company)


def check_urls(raw: dict, rules: dict, report: Report, company: str) -> dict:
    """Syntax-check URL fields. Returns {column: ok_bool}. No network access."""
    ok = {}
    for col in rules["schema"]["url_columns"]:
        v = (raw.get(col) or "").strip()
        if v == "":
            ok[col] = False  # blank already reported as missing
            continue
        reason = check_url(v, rules)
        ok[col] = reason is None
        if reason:
            report.add("error", "INVALID_URL", f"{col}: {reason} ('{v}')", company, col)
    website = (raw.get("website") or "").strip()
    if website == "":
        report.add("error", "MISSING_REQUIRED", "website is blank (use NOT_VERIFIED if not found)", company, "website")
        ok["website"] = False
    elif is_unknown(website, rules):
        ok["website"] = False
    else:
        reason = check_url(website, rules)
        ok["website"] = reason is None
        if reason:
            report.add("error", "INVALID_URL", f"website: {reason} ('{website}')", company, "website")
    for extra in split_urls(raw.get("additional_source_urls", "")):
        reason = check_url(extra, rules)
        if reason:
            report.add("error", "INVALID_URL", f"additional_source_urls: {reason} ('{extra}')", company, "additional_source_urls")
    return ok


def check_sources(raw: dict, rules: dict, url_ok: dict, report: Report, company: str) -> None:
    a = (raw.get("funding_source_url") or "").strip()
    b = (raw.get("secondary_source_url") or "").strip()
    if not (url_ok.get("funding_source_url") and url_ok.get("secondary_source_url")):
        return
    if a == b:
        report.add("error", "DUPLICATE_SOURCE", "funding_source_url and secondary_source_url are identical", company)
        return
    da = registrable_domain(url_host(a), rules)
    db = registrable_domain(url_host(b), rules)
    if da == db:
        report.add("error", "SAME_DOMAIN_SOURCES",
                   f"Both funding sources are on {da}; two different outlets are required", company)
        return
    candidates = [a, b] + split_urls(raw.get("additional_source_urls", ""))
    independent_domains = set()
    for url in candidates:
        host = url_host(url)
        if host and not is_non_independent(host, rules):
            independent_domains.add(registrable_domain(host, rules))
    minimum = rules["eligibility"]["min_funding_sources"]
    for url in (a, b):
        host = url_host(url)
        if is_non_independent(host, rules):
            report.add("warning", "NON_INDEPENDENT_SOURCE",
                       f"{host} is an aggregator, tracker or syndication host; confirm editorial independence manually",
                       company)
    if len(independent_domains) < minimum:
        report.add("warning", "INDEPENDENT_SOURCE_COUNT_LOW",
                   f"Only {len(independent_domains)} source domain(s) look like independent outlets "
                   f"(need {minimum}). Different domains are necessary, not sufficient; confirm manually "
                   f"or add independent sources to additional_source_urls", company)


def check_funding(typed: dict, rules: dict, report: Report, company: str, as_of: str) -> None:
    rec = recency_score(typed.get("funding_date", ""), as_of, rules)
    if rec["reason"] in ("INVALID_DATE", "FUTURE_DATED", "OUTSIDE_WINDOW", "NO_TIER"):
        code = "OUTSIDE_WINDOW" if rec["reason"] == "NO_TIER" else rec["reason"]
        days = rec["days"]
        report.add("error", code,
                   f"funding_date '{typed.get('funding_date')}' vs as-of {as_of}: days={days} "
                   f"(window 0..{rules['dates']['funding_window_days']})", company, "funding_date")
    rnd = round_fit_score(typed.get("funding_amount_usd_equivalent"), rules)
    if rnd["reason"] in ("ROUND_BELOW_FLOOR", "ROUND_ABOVE_RANGE", "NO_TIER"):
        code = "ROUND_ABOVE_RANGE" if rnd["reason"] == "NO_TIER" else rnd["reason"]
        report.add("error", code,
                   f"USD equivalent {typed.get('funding_amount_usd_equivalent')} outside "
                   f"{rules['eligibility']['min_round_usd']}..{rules['eligibility']['max_round_usd']}",
                   company, "funding_amount_usd_equivalent")
    elif rnd["reason"] == "INVALID_AMOUNT" and typed.get("funding_amount_usd_equivalent") is not None:
        report.add("error", "INVALID_AMOUNT", "funding_amount_usd_equivalent is invalid", company)
    stage_raw = typed.get("funding_stage", "")
    if stage_raw:
        base = stage_raw.split("(")[0].strip().lower()
        allowed = [s.lower() for s in rules["eligibility"]["allowed_stages"]]
        if base not in allowed:
            report.add("error", "STAGE_NOT_ALLOWED",
                       f"funding_stage '{stage_raw}' not in {rules['eligibility']['allowed_stages']}", company, "funding_stage")
        elif "(" in stage_raw:
            report.add("warning", "STAGE_HAS_PARENTHETICAL",
                       "funding_stage contains a parenthetical; move round totals and notes to data_gaps", company, "funding_stage")
    currency = typed.get("funding_currency", "")
    amount, usd = typed.get("funding_amount"), typed.get("funding_amount_usd_equivalent")
    if currency == "USD" and amount is not None and usd is not None and abs(amount - usd) > 0.5:
        report.add("error", "USD_EQUIVALENT_MISMATCH",
                   f"currency is USD but amount {amount} != usd equivalent {usd}", company, "funding_amount_usd_equivalent")
    if currency and currency != "USD":
        basis = (typed.get("usd_equivalent_basis") or "").strip()
        if basis == "" or is_unknown(basis, rules):
            report.add("error", "USD_BASIS_MISSING",
                       f"{currency} round needs usd_equivalent_basis (how the USD figure was obtained)", company, "usd_equivalent_basis")


def check_analyst_values(typed: dict, rules: dict, report: Report, company: str) -> bool:
    """Allowed-value checks. Returns True when every analyst input is present."""
    complete = True
    for name, spec in rules["analyst_judgments"]["fields"].items():
        v = typed.get(name)
        if v is None:
            complete = False
            continue
        if v not in spec["allowed"]:
            report.add("error", "SCORE_VALUE_NOT_ALLOWED",
                       f"{name}={v} not in allowed values {spec['allowed']}", company, name)
    return complete


def fully_verified_failures(raw: dict, typed: dict, rules: dict, url_ok: dict) -> list:
    failed = []
    if not url_ok.get("website"):
        failed.append("website is not a verified URL")
    if (raw.get("hq_status") or "").strip() != "CONFIRMED":
        failed.append("hq_status is not CONFIRMED")
    dm = [(raw.get(c) or "").strip() for c in ("decision_maker", "decision_maker_role")]
    if any(v == "" or is_unknown(v, rules) for v in dm) or not url_ok.get("decision_maker_source_url"):
        failed.append("decision maker, role or source URL missing")
    if typed.get("source_score") != 10:
        failed.append("source_score is not 10")
    if (raw.get("confidence") or "").strip() == "Low":
        failed.append("confidence is Low")
    if not (url_ok.get("funding_source_url") and url_ok.get("secondary_source_url")):
        failed.append("funding source URLs are not both valid")
    else:
        da = registrable_domain(url_host(raw["funding_source_url"]), rules)
        db = registrable_domain(url_host(raw["secondary_source_url"]), rules)
        if da == db:
            failed.append("funding sources share a domain")
    return failed


def check_verification(raw: dict, typed: dict, rules: dict, url_ok: dict, report: Report,
                       company: str, strict_manual: bool, manual_counts: dict) -> None:
    status = (raw.get("verification_status") or "").strip()
    manual = (raw.get("manual_verification") or "").strip()
    manual_counts[manual or "ABSENT"] = manual_counts.get(manual or "ABSENT", 0) + 1
    if status != "FULLY_VERIFIED":
        return
    failures = fully_verified_failures(raw, typed, rules, url_ok)
    if failures:
        report.add("error", "FULLY_VERIFIED_OVERCLAIM",
                   "Stored FULLY_VERIFIED but: " + "; ".join(failures), company, "verification_status")
    if manual != "ATTESTED":
        severity = "error" if strict_manual else "warning"
        report.add(severity, "MANUAL_ATTESTATION_MISSING",
                   "FULLY_VERIFIED needs a human attestation (manual_verification = ATTESTED); "
                   "the script can only check necessary conditions", company, "manual_verification")


def claims_lint(raw: dict, rules: dict, report: Report, company: str) -> None:
    cfg = rules["claims_lint"]
    patterns = [re.compile(p, re.IGNORECASE) for p in cfg["banned_patterns"]]
    label = re.compile(cfg["label_regex"], re.IGNORECASE)
    for col in cfg["scan_fields"]:
        text = raw.get(col) or ""
        for pat in patterns:
            m = pat.search(text)
            if m:
                report.add("error", "UNSUPPORTED_CLAIM",
                           f"{col} contains unsupported or banned wording: '{m.group(0)}'", company, col)
    for col in cfg["label_required_fields"]:
        text = raw.get(col) or ""
        if text and not label.search(text):
            report.add("warning", "INFERENCE_NOT_LABELLED",
                       f"{col} should be explicitly labelled as inferred or a hypothesis", company, col)


# ----------------------------------------------------------------------------- dependency lint

_URL_PATTERNS = {
    ".html": [
        ("script src", re.compile(r"<script\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)", re.I)),
        ("link href", re.compile(r"<link\b[^>]*?\bhref\s*=\s*[\"']([^\"']+)", re.I)),
        ("media src", re.compile(r"<(?:img|video|audio|source|iframe|embed)\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)", re.I)),
    ],
    ".css": [
        ("css @import", re.compile(r"@import\s+(?:url\()?\s*[\"']?([^\"')\s;]+)", re.I)),
        ("css url()", re.compile(r"url\(\s*[\"']?([^\"')\s]+)", re.I)),
    ],
    ".js": [
        ("fetch", re.compile(r"\bfetch\(\s*[\"'`]([^\"'`]+)")),
        ("XMLHttpRequest", re.compile(r"\.open\(\s*[\"'][A-Za-z]+[\"']\s*,\s*[\"'`]([^\"'`]+)")),
        ("dynamic import", re.compile(r"\bimport\(\s*[\"'`]([^\"'`]+)")),
        ("module import", re.compile(r"\bfrom\s+[\"']([^\"']+)")),
        ("worker/socket", re.compile(r"new\s+(?:WebSocket|EventSource|Worker|SharedWorker)\(\s*[\"'`]([^\"'`]+)")),
        ("importScripts", re.compile(r"\bimportScripts\(\s*[\"'`]([^\"'`]+)")),
        ("sendBeacon", re.compile(r"\bsendBeacon\(\s*[\"'`]([^\"'`]+)")),
        ("assigned src", re.compile(r"\.src\s*=\s*[\"'`]([^\"'`]+)")),
    ],
}
_URL_PATTERNS[".htm"] = _URL_PATTERNS[".html"]
_URL_PATTERNS[".mjs"] = _URL_PATTERNS[".js"]
# Inline <style> and <script> blocks inside HTML are scanned with the CSS and JS patterns too.


def _external_host(url: str, allowed: set) -> str | None:
    u = url.strip()
    if u.startswith("//"):
        u = "https:" + u
    if not re.match(r"^(https?|wss?)://", u, re.I):
        return None  # relative path, data:, blob:, #fragment ...
    try:
        host = (urlparse(u).hostname or "").lower()
    except ValueError:
        return u
    return None if host in allowed else (host or u)


def lint_external_dependencies(build_dir: Path, rules: dict) -> list:
    """Return [(file, line, construct, url)] for runtime requests to non-local hosts."""
    policy = rules["runtime_dependency_policy"]
    allowed = {h.strip("[]").lower() for h in policy["allowed_hosts"]}
    extensions = set(policy["scan_extensions"])
    violations = []
    for path in sorted(Path(build_dir).rglob("*")):
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        if any(part in ("tests", "node_modules", ".git") for part in path.relative_to(build_dir).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        ext = path.suffix.lower()
        pattern_sets = list(_URL_PATTERNS.get(ext, []))
        if ext in (".html", ".htm"):
            pattern_sets += _URL_PATTERNS[".css"] + _URL_PATTERNS[".js"]
        for label, pat in pattern_sets:
            for m in pat.finditer(text):
                host = _external_host(m.group(m.lastindex or 1), allowed)
                if host:
                    line = text.count("\n", 0, m.start()) + 1
                    violations.append((str(path.relative_to(build_dir)), line, label, m.group(m.lastindex or 1)))
    return violations


# ----------------------------------------------------------------------------- discovery

def find_candidate_csvs(project_root: Path, rules: dict) -> list:
    """Search evidence/ and research/ for a CSV whose header looks like the prospect dataset."""
    cfg = rules["discovery"]
    found = []
    for name in cfg["search_dirs"]:
        base = Path(project_root) / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.csv")):
            try:
                with open(path, encoding="utf-8-sig", newline="") as fh:
                    header = next(csv.reader(fh), [])
            except (OSError, UnicodeDecodeError, csv.Error):
                continue
            if all(col in [h.strip() for h in header] for col in cfg["required_header_columns"]):
                found.append(path)
    return found


# ----------------------------------------------------------------------------- orchestration

def run_validation(csv_path: Path, rules: dict, as_of: str | None = None, mode: str | None = None,
                   min_prospects: int | None = None, max_prospects: int | None = None,
                   strict_manual: bool = False, baseline: dict | None = None) -> Result:
    as_of = resolve_as_of(as_of, rules)
    detected = run_mode(as_of, rules)
    mode = mode or detected
    if mode not in ("historical", "rerun"):
        raise FatalError(f"Unknown mode '{mode}'")
    if mode == "historical" and as_of != rules["dates"]["historical_reference_date"]:
        raise FatalError(
            f"Historical mode requires as-of {rules['dates']['historical_reference_date']}; got {as_of}. "
            "Use --mode rerun for other dates.")

    header, line_rows = read_csv(Path(csv_path), rules)
    report = Report()
    schema = rules["schema"]
    known = set(schema["baseline_columns"] + schema["required_additional_columns"] + schema["optional_columns"])
    for col in header:
        if col not in known:
            report.add("warning", "UNKNOWN_COLUMN", f"Column '{col}' is not in the schema and is ignored")

    limits_cfg = rules["prospect_count"]["assignment_validation" if mode == "historical" else "rerun"]
    lo = limits_cfg["min"] if min_prospects is None else min_prospects
    hi = limits_cfg["max"] if max_prospects is None else max_prospects

    raw_rows, typed_rows = [], []
    seen_names, seen_sites, seen_sources = {}, {}, {}
    url_oks, unknown_counts, manual_counts = [], {}, {}

    for line_no, raw in line_rows:
        if None in raw:
            report.add("error", "EXTRA_FIELDS", f"Line {line_no} has more fields than the header", str(raw.get("company_name", "")))
        raw = {k: (v if v is not None else "") for k, v in raw.items() if k is not None}
        company = (raw.get("company_name") or "").strip() or f"<line {line_no}>"
        raw_rows.append(raw)
        check_required_and_enums(raw, rules, report, company)
        typed = type_row(raw, rules, report, company)
        typed_rows.append(typed)

        key = normalize_name(company)
        if key in seen_names:
            report.add("error", "DUPLICATE_COMPANY", f"Duplicate company (also line {seen_names[key]})", company, "company_name")
        else:
            seen_names[key] = line_no
        site = (raw.get("website") or "").strip()
        if site and not is_unknown(site, rules):
            site = re.sub(r"^https?://(www\.)?", "", site.lower().rstrip("/"))
            if site in seen_sites:
                report.add("error", "DUPLICATE_COMPANY", f"Duplicate website (also line {seen_sites[site]})", company, "website")
            else:
                seen_sites[site] = line_no
        src = (raw.get("funding_source_url") or "").strip()
        if src:
            if src in seen_sources:
                report.add("warning", "DUPLICATE_FUNDING_SOURCE", f"Same funding URL as line {seen_sources[src]}", company)
            else:
                seen_sources[src] = line_no

        for col in schema["unknown_allowed_fields"]:
            v = (raw.get(col) or "").strip()
            if is_unknown(v, rules):
                unknown_counts.setdefault(col, 0)
                unknown_counts[col] += 1

        url_ok = check_urls(raw, rules, report, company)
        url_oks.append(url_ok)
        check_sources(raw, rules, url_ok, report, company)
        check_funding(typed, rules, report, company, as_of)
        check_analyst_values(typed, rules, report, company)
        check_verification(raw, typed, rules, url_ok, report, company, strict_manual, manual_counts)
        claims_lint(raw, rules, report, company)

    # recalculation and ranking
    computed = [None] * len(typed_rows)
    items = []
    for i, typed in enumerate(typed_rows):
        company = (typed.get("company_name") or "").strip() or f"<row {i + 1}>"
        if any(typed.get(name) is None for name in ANALYST_INPUTS):
            report.add("error", "NOT_COMPUTABLE", "Missing analyst sub-scores; total cannot be recalculated", company)
            continue
        computed[i] = score_prospect(typed, rules, as_of)
        items.append({"index": i, "row": typed, "computed": computed[i]})
    ranked = rank_prospects(items, rules)
    ranks = {item["index"]: item["rank"] for item in ranked}

    discrepancies = {}
    for item in ranked:
        i = item["index"]
        company = typed_rows[i]["company_name"]
        found = detect_discrepancies(typed_rows[i], item["computed"], item["rank"], mode)
        discrepancies[i] = found
        for d in found:
            code = ("STALE_STORED_" if d["stale"] else "STORED_") + d["field"].upper() + ("" if d["stale"] else "_MISMATCH")
            report.add(d["severity"], code,
                       f"stored {d['field']}={d['stored']} but recalculated {d['computed']}", company, d["field"])

    # counts
    eligible_codes = ELIGIBILITY_CODES
    failing_companies = {i.company for i in report.errors if i.code in eligible_codes}
    names = [(t.get("company_name") or "").strip() for t in typed_rows]
    eligible_count = sum(1 for n in names if n and n not in failing_companies)
    if len(typed_rows) < lo or len(typed_rows) > hi:
        report.add("error", "PROSPECT_COUNT",
                   f"{len(typed_rows)} prospects; expected {lo}-{hi} for {mode} validation")
    if eligible_count < lo:
        report.add("error", "INSUFFICIENT_QUALIFIED_PROSPECTS",
                   f"{eligible_count} rows pass the machine-checkable eligibility gates; need at least {lo}")

    if baseline:
        by_name = {normalize_name(t.get("company_name", "")): (i, t) for i, t in enumerate(typed_rows)}
        for name, expected in baseline.items():
            hit = by_name.get(normalize_name(name))
            if hit is None:
                report.add("info", "BASELINE_COMPANY_ABSENT", f"Baseline company '{name}' not in dataset")
                continue
            i, _ = hit
            if computed[i] is not None and computed[i]["total_score"] != expected:
                report.add("warning", "BASELINE_DIFFERENCE",
                           f"baseline total {expected} vs recalculated {computed[i]['total_score']} "
                           "(reported only; nothing is forced)", name)

    return Result(report, header, raw_rows, typed_rows, computed, ranks, discrepancies, mode, as_of,
                  eligible_count, len(typed_rows), (lo, hi), unknown_counts, manual_counts)


# ----------------------------------------------------------------------------- JSON

def build_json(result: Result, rules: dict) -> dict:
    prospects = []
    for i, typed in enumerate(result.typed_rows):
        record = dict(typed)
        record["computed"] = result.computed[i]
        record["recalculated_rank"] = result.ranks.get(i)
        record["discrepancies"] = result.discrepancies.get(i, [])
        prospects.append(record)
    prospects.sort(key=lambda r: (r["recalculated_rank"] is None, r["recalculated_rank"] or 0))
    return {
        "metadata": {
            "schema_version": rules["schema_version"],
            "as_of": result.as_of,
            "mode": result.mode,
            "record_count": result.row_count,
            "eligible_count": result.eligible_count,
            "stored_verification_distribution": distribution(result.typed_rows, "verification_status"),
            "validation_errors": len(result.report.errors),
            "validation_warnings": len(result.report.warnings),
            "note": "Stored values are preserved as read from the CSV. 'computed' holds recalculated values. "
                    "Nothing was overwritten. Analyst sub-scores are evidence-dependent judgments.",
        },
        "limitations": rules["verification"]["limitations"],
        "prospects": prospects,
    }


def distribution(rows: list, column: str) -> dict:
    out: dict = {}
    for r in rows:
        v = r.get(column) or "ABSENT"
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))


# ----------------------------------------------------------------------------- output

def print_report(result: Result, rules: dict, csv_path: Path, rules_path: Path, out=None) -> None:
    out = out or sys.stdout  # resolved at call time so redirected stdout works
    rep = result.report
    p = lambda s="": print(s, file=out)  # noqa: E731
    p("AI Spend Radar - dataset validation")
    p(f"CSV:    {csv_path}")
    p(f"Rules:  {rules_path}")
    kind = "historical snapshot validation" if result.mode == "historical" else "rerun (stored time-dependent scores may be stale)"
    p(f"As-of:  {result.as_of}   Mode: {result.mode} - {kind}")
    p(f"Rows:   {result.row_count} (allowed {result.limits[0]}-{result.limits[1]})   "
      f"Pass machine-checkable gates: {result.eligible_count}")
    p(f"Stored verification: {distribution(result.typed_rows, 'verification_status')}")
    p(f"Issues: {len(rep.errors)} error(s), {len(rep.warnings)} warning(s), {len(rep.infos)} info")
    p()
    p("Recalculated ranking (stored values shown for comparison)")
    p(f"  {'rank':<5}{'company':<24}{'total':>6}{'stored':>8}{'s.rank':>8}")
    order = sorted((i for i in result.ranks), key=lambda i: result.ranks[i])
    for i in order:
        t = result.typed_rows[i]
        p(f"  {result.ranks[i]:<5}{str(t.get('company_name'))[:23]:<24}"
          f"{result.computed[i]['total_score']:>6}{str(t.get('total_score')):>8}{str(t.get('rank')):>8}")
    p()
    for label, items in (("ERRORS", rep.errors), ("WARNINGS", rep.warnings), ("INFO", rep.infos)):
        if items:
            p(label)
            for it in items:
                who = f"[{it.company}] " if it.company else ""
                p(f"  {it.code}: {who}{it.message}")
            p()
    p("VERIFICATION LIMITATIONS (not checked by this script)")
    for text in rules["verification"]["limitations"]:
        p(f"  - {text}")
    p(f"  - Manual gates still need a human: G4 ({rules['eligibility']['manual_gates']['G4']})")
    p(f"    and G7 ({rules['eligibility']['manual_gates']['G7']})")
    if result.unknown_counts:
        p(f"  - Unknown values preserved (never filled): {result.unknown_counts}")
    p(f"  - manual_verification column: {result.manual_counts}")
    p()
    p("RESULT: " + ("FAIL (errors found)" if rep.errors else "PASS (no errors; read the warnings and limitations)"))


# ----------------------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Validate the AI Spend Radar prospect dataset (standard library only).")
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV, help="prospects CSV (default: build/data/prospects.csv)")
    ap.add_argument("--rules", type=Path, default=DEFAULT_RULES, help="scoring rules JSON")
    ap.add_argument("--as-of", dest="as_of", default=None, help="reference date YYYY-MM-DD (default: historical reference date in rules)")
    ap.add_argument("--mode", choices=["historical", "rerun"], default=None, help="override automatic mode detection")
    ap.add_argument("--min-prospects", type=int, default=None)
    ap.add_argument("--max-prospects", type=int, default=None)
    ap.add_argument("--strict-manual", action="store_true", help="treat missing manual attestation of FULLY_VERIFIED as an error")
    ap.add_argument("--baseline", type=Path, default=None, help="JSON {company: expected_total}; differences are reported, never forced")
    ap.add_argument("--write-json", nargs="?", const=str(DEFAULT_JSON), default=None, metavar="PATH",
                    help="write validated dataset as JSON (default path build/data/prospects.json); skipped when errors exist")
    ap.add_argument("--force-json", action="store_true", help="write JSON even when validation errors exist")
    ap.add_argument("--build-dir", type=Path, default=None, help="scan this directory for external runtime dependencies")
    ap.add_argument("--discover", action="store_true", help="list candidate dataset CSVs in evidence/ and research/ and exit")
    ap.add_argument("--project-root", type=Path, default=BUILD_DIR.parent, help="project root used by --discover")
    return ap


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        rules = load_rules(args.rules)
        if args.discover:
            found = find_candidate_csvs(args.project_root, rules)
            if not found:
                print(f"No candidate CSV found under {[str(args.project_root / d) for d in rules['discovery']['search_dirs']]}")
                return EXIT_FATAL
            print("Candidate dataset CSVs (header contains the required columns):")
            for path in found:
                print(f"  {path}")
            return EXIT_OK
        baseline = None
        if args.baseline:
            try:
                baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise FatalError(f"Cannot read baseline {args.baseline}: {exc}")
        result = run_validation(args.csv, rules, args.as_of, args.mode, args.min_prospects,
                                args.max_prospects, args.strict_manual, baseline)
        build_dir = args.build_dir
        if build_dir is not None:
            for file_name, line, label, url in lint_external_dependencies(build_dir, rules):
                result.report.add("error", "EXTERNAL_DEPENDENCY",
                                  f"{file_name}:{line} {label} -> {url} (only relative paths and localhost are allowed)")
    except FatalError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return EXIT_FATAL

    print_report(result, rules, args.csv, args.rules)
    if args.write_json:
        if result.report.errors and not args.force_json:
            print("\nJSON not written: validation errors exist (use --force-json to override).")
        else:
            out_path = Path(args.write_json)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(build_json(result, rules), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"\nJSON written: {out_path}")
    return EXIT_VALIDATION if result.report.errors else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
