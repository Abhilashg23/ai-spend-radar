/*
 * AI Spend Radar - scoring.js
 * Pure functions. No DOM, no network, no globals read. Works in the browser
 * (window.Scoring) and in Node (module.exports). All thresholds come from
 * the rules object loaded from data/scoring-rules.json.
 *
 * Analyst sub-scores (india, d1-d3, decision maker, source, g1-g3) are
 * evidence-dependent judgments. These functions aggregate them; they do not
 * and cannot verify the evidence behind them.
 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.Scoring = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var MS_PER_DAY = 86400000;

  // ---------- dates ----------

  /** Strict YYYY-MM-DD parser. Returns UTC milliseconds, or null if invalid. */
  function parseISODate(s) {
    if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
    var p = s.split('-').map(Number);
    var t = Date.UTC(p[0], p[1] - 1, p[2]);
    var d = new Date(t);
    if (d.getUTCFullYear() !== p[0] || d.getUTCMonth() !== p[1] - 1 || d.getUTCDate() !== p[2]) return null;
    return t;
  }

  /** Whole days from fundingISO to asOfISO (asOf - funding). null if either date is invalid. */
  function daysBetween(fundingISO, asOfISO) {
    var a = parseISODate(fundingISO);
    var b = parseISODate(asOfISO);
    if (a === null || b === null) return null;
    return Math.round((b - a) / MS_PER_DAY);
  }

  /** Reference date for a run: explicit value, else the rules' historical date. */
  function resolveAsOf(asOfISO, rules) {
    var chosen = asOfISO || rules.dates.historical_reference_date;
    if (parseISODate(chosen) === null) {
      throw new Error('Invalid as-of date: ' + chosen + ' (expected YYYY-MM-DD)');
    }
    return chosen;
  }

  /** 'historical' when the as-of date equals the snapshot reference date, else 'rerun'. */
  function runMode(asOfISO, rules) {
    return resolveAsOf(asOfISO, rules) === rules.dates.historical_reference_date ? 'historical' : 'rerun';
  }

  // ---------- tier matching ----------

  /** True when value lies in tier, honouring min/max inclusivity flags. */
  function inTier(value, tier) {
    var aboveMin = tier.min_inclusive ? value >= tier.min : value > tier.min;
    var belowMax = tier.max_inclusive ? value <= tier.max : value < tier.max;
    return aboveMin && belowMax;
  }

  function findTier(value, tiers) {
    for (var i = 0; i < tiers.length; i++) {
      if (inTier(value, tiers[i])) return tiers[i];
    }
    return null;
  }

  // ---------- component scores ----------

  /**
   * Funding recency. days = asOf - fundingDate.
   * Returns { days, points, eligible, tier, reason }.
   */
  function recencyScore(fundingISO, asOfISO, rules) {
    var asOf = resolveAsOf(asOfISO, rules);
    var days = daysBetween(fundingISO, asOf);
    if (days === null) return { days: null, points: 0, eligible: false, tier: null, reason: 'INVALID_DATE' };
    if (days < 0) return { days: days, points: 0, eligible: false, tier: null, reason: 'FUTURE_DATED' };
    if (days > rules.dates.funding_window_days) {
      return { days: days, points: 0, eligible: false, tier: null, reason: 'OUTSIDE_WINDOW' };
    }
    var tier = findTier(days, rules.recency.tiers);
    if (!tier) return { days: days, points: 0, eligible: false, tier: null, reason: 'NO_TIER' };
    return { days: days, points: tier.points, eligible: true, tier: tier.label, reason: 'OK' };
  }

  /** Round fit from the USD equivalent of new money. Returns { points, eligible, tier, reason }. */
  function roundFitScore(usd, rules) {
    var v = Number(usd);
    if (!isFinite(v) || v <= 0) return { points: 0, eligible: false, tier: null, reason: 'INVALID_AMOUNT' };
    if (v < rules.eligibility.min_round_usd) {
      return { points: 0, eligible: false, tier: null, reason: 'ROUND_BELOW_FLOOR' };
    }
    if (v > rules.eligibility.max_round_usd) {
      return { points: 0, eligible: false, tier: null, reason: 'ROUND_ABOVE_RANGE' };
    }
    var tier = findTier(v, rules.round_fit.tiers);
    if (!tier) return { points: 0, eligible: false, tier: null, reason: 'NO_TIER' };
    return { points: tier.points, eligible: true, tier: tier.label, reason: 'OK' };
  }

  function sum(values) {
    var t = 0;
    for (var i = 0; i < values.length; i++) {
      var n = Number(values[i]);
      if (!isFinite(n)) throw new Error('Non-numeric score component: ' + values[i]);
      t += n;
    }
    return t;
  }

  /** Spend signals = D1 + D2 + D3. */
  function spendScore(d1, d2, d3) {
    return sum([d1, d2, d3]);
  }

  /** Product fit = G1 + G2 + G3. */
  function productFitScore(g1, g2, g3) {
    return sum([g1, g2, g3]);
  }

  /** Total = recency + round + india + spend + decision maker + source + product fit. */
  function totalScore(c) {
    return sum([c.recency, c.round, c.india, c.spend, c.decisionMaker, c.source, c.productFit]);
  }

  /** True when value is one of the allowed analyst values for the field. */
  function isAllowedValue(field, value, rules) {
    var spec = rules.analyst_judgments.fields[field];
    if (!spec) return true;
    return spec.allowed.indexOf(Number(value)) !== -1;
  }

  // ---------- per-prospect computation ----------

  /** Recompute every derived value for one prospect row (stored values are ignored). */
  function scoreProspect(p, rules, asOfISO) {
    var asOf = resolveAsOf(asOfISO, rules);
    var rec = recencyScore(p.funding_date, asOf, rules);
    var rnd = roundFitScore(p.funding_amount_usd_equivalent, rules);
    var spend = spendScore(p.d1_compute_score, p.d2_international_score, p.d3_scaleup_score);
    var fit = productFitScore(p.g1_headcount_score, p.g2_footprint_score, p.g3_vendor_score);
    var total = totalScore({
      recency: rec.points,
      round: rnd.points,
      india: Number(p.india_score),
      spend: spend,
      decisionMaker: Number(p.decision_maker_score),
      source: Number(p.source_score),
      productFit: fit
    });
    return {
      as_of: asOf,
      recency_days: rec.days,
      recency_score: rec.points,
      recency_reason: rec.reason,
      recency_eligible: rec.eligible,
      round_score: rnd.points,
      round_reason: rnd.reason,
      round_eligible: rnd.eligible,
      spend_score: spend,
      product_fit_score: fit,
      total_score: total
    };
  }

  // ---------- ranking ----------

  function sortValue(p, field) {
    if (field === 'company_name_lower') return String(p.company_name || '').toLowerCase();
    if (field === 'funding_date') return String(p.funding_date || '');
    if (field === 'total_score') return p.computed.total_score;
    return Number(p[field]);
  }

  function compareProspects(a, b, order) {
    for (var i = 0; i < order.length; i++) {
      var f = order[i].field;
      var dir = order[i].direction === 'asc' ? 1 : -1;
      var va = sortValue(a, f);
      var vb = sortValue(b, f);
      if (va < vb) return -1 * dir;
      if (va > vb) return 1 * dir;
    }
    return 0;
  }

  /**
   * Deterministic ranking. Returns a NEW array of
   * { prospect, computed, rank } sorted best-first. Ranks are sequential 1..n.
   * Input order never affects the result because the final key is the company name.
   */
  function rankProspects(prospects, rules, asOfISO) {
    var asOf = resolveAsOf(asOfISO, rules);
    var rows = prospects.map(function (p) {
      var wrapped = {};
      for (var k in p) if (Object.prototype.hasOwnProperty.call(p, k)) wrapped[k] = p[k];
      wrapped.computed = scoreProspect(p, rules, asOf);
      return wrapped;
    });
    rows.sort(function (a, b) { return compareProspects(a, b, rules.ranking.order); });
    return rows.map(function (r, i) {
      var computed = r.computed;
      var prospect = {};
      for (var k in r) if (k !== 'computed' && Object.prototype.hasOwnProperty.call(r, k)) prospect[k] = r[k];
      return { prospect: prospect, computed: computed, rank: i + 1 };
    });
  }

  // ---------- discrepancy detection ----------

  var TIME_DEPENDENT = { recency_score: true, total_score: true, rank: true };

  /**
   * Compare stored score fields with recomputed ones. Nothing is overwritten.
   * mode 'historical': any mismatch is an 'error'.
   * mode 'rerun': recency, total and rank mismatches are 'info' (a stale snapshot is expected);
   * time-independent fields (round, spend, product fit) stay 'error'.
   */
  function detectDiscrepancies(stored, computed, rank, mode) {
    var checks = [
      ['recency_score', stored.recency_score, computed.recency_score],
      ['round_score', stored.round_score, computed.round_score],
      ['spend_score', stored.spend_score, computed.spend_score],
      ['product_fit_score', stored.product_fit_score, computed.product_fit_score],
      ['total_score', stored.total_score, computed.total_score],
      ['rank', stored.rank, rank]
    ];
    var out = [];
    for (var i = 0; i < checks.length; i++) {
      var field = checks[i][0];
      var s = Number(checks[i][1]);
      var c = Number(checks[i][2]);
      if (s !== c) {
        var stale = mode === 'rerun' && TIME_DEPENDENT[field] === true;
        out.push({ field: field, stored: checks[i][1], computed: checks[i][2], severity: stale ? 'info' : 'error', stale: stale });
      }
    }
    return out;
  }

  // ---------- search ----------

  /** Lowercase and strip everything except letters and digits, so "Hunar AI" matches "Hunar.AI". */
  function normalizeName(s) {
    return String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  }

  /** Substring match on normalized company name. Empty query matches everything. */
  function matchesCompanyQuery(name, query) {
    var q = normalizeName(query);
    if (q === '') return true;
    return normalizeName(name).indexOf(q) !== -1;
  }

  return {
    parseISODate: parseISODate,
    daysBetween: daysBetween,
    resolveAsOf: resolveAsOf,
    runMode: runMode,
    inTier: inTier,
    findTier: findTier,
    recencyScore: recencyScore,
    roundFitScore: roundFitScore,
    spendScore: spendScore,
    productFitScore: productFitScore,
    totalScore: totalScore,
    isAllowedValue: isAllowedValue,
    scoreProspect: scoreProspect,
    rankProspects: rankProspects,
    detectDiscrepancies: detectDiscrepancies,
    normalizeName: normalizeName,
    matchesCompanyQuery: matchesCompanyQuery
  };
});
