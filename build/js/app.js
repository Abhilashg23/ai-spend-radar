'use strict';

const get = id => document.getElementById(id);
const currency = (amount, code) => new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: code, currencyDisplay: 'code', maximumFractionDigits: 2
}).format(amount);
const readable = value => String(value || 'UNKNOWN').toLowerCase().replaceAll('_', ' ');
const historical = { FULLY_VERIFIED: 'Fully verified', PARTIALLY_VERIFIED: 'Partially verified' };
const bands = [[0, 59], [60, 69], [70, 79], [80, 100]];
const priorityLimit = 5;
const views = [...document.querySelectorAll('#workspace > section')];
const profile = get('profile');
const filters = get('filters');
let release;
let filtered = [];
let profileTrigger;
let feedbackTimer;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function groupCounts(items, key) {
  const counts = new Map();
  for (const item of items) {
    const label = key(item);
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return counts;
}

function feedback(message) {
  clearTimeout(feedbackTimer);
  get('feedback').textContent = message;
  feedbackTimer = setTimeout(() => { get('feedback').textContent = ''; }, 6000);
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  get('theme').textContent = theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme';
}

function initTheme() {
  let saved;
  try { saved = localStorage.getItem('radar-theme'); } catch { /* Storage can be disabled. */ }
  applyTheme(['light', 'dark'].includes(saved) ? saved :
    (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
  get('theme').addEventListener('click', () => {
    const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(theme);
    try { localStorage.setItem('radar-theme', theme); }
    catch { feedback('Theme applied for this visit. Browser storage is unavailable.'); }
  });
}

function navigate(moveFocus = false) {
  const hash = location.hash.slice(1);
  const active = views.some(view => view.id === hash) ? hash : 'overview';
  views.forEach(view => { view.hidden = view.id !== active; });
  document.querySelectorAll('nav a').forEach(link => {
    if (link.hash === '#' + active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  if (moveFocus && hash !== 'main' && release) {
    const title = get(active).querySelector('h1');
    title.tabIndex = -1;
    title.focus();
  }
}

async function loadFile(filename, kind = 'json') {
  const response = await fetch('data/' + filename, { cache: 'no-store' });
  if (!response.ok) throw new Error(filename + ' is unavailable.');
  try {
    return await response[kind]();
  } catch {
    throw new Error(filename + ' could not be read.');
  }
}

function verifyRelease(dataset, rules, metadata, audit, research, csv) {
  if (!Array.isArray(dataset?.prospects) || !dataset.prospects.length ||
      dataset.prospects.length !== dataset.metadata?.record_count ||
      Scoring.parseISODate(dataset.metadata?.as_of) === null ||
      !Array.isArray(rules?.ranking?.order) || !Array.isArray(rules?.schema?.baseline_columns) ||
      !Array.isArray(metadata?.remaining_warnings) || !Array.isArray(audit?.corrections) ||
      !Array.isArray(research?.prompts) || !Array.isArray(research?.prior_corrections)) {
    throw new Error('The local release has missing or malformed data.');
  }
  const allowedColumns = new Set([
    ...rules.schema.baseline_columns, ...rules.schema.required_additional_columns, ...rules.schema.optional_columns
  ]);
  const columns = csv.replace(/^\uFEFF/, '').split(/\r?\n/, 1)[0].split(',');
  if (!columns.every(field => allowedColumns.has(field)) ||
      ![...rules.schema.baseline_columns, ...rules.schema.required_additional_columns]
        .every(field => columns.includes(field))) {
    throw new Error('The local CSV header does not match the release schema.');
  }
  const keys = new Set();
  for (const row of dataset.prospects) {
    if (!row || typeof row.company_name !== 'string' || !row.company_name.trim() ||
        !columns.every(field => Object.hasOwn(row, field)) ||
        ![...rules.schema.integer_columns, ...rules.schema.number_columns].every(field => Number.isFinite(row[field])) ||
        Scoring.parseISODate(row.funding_date) === null || !/^[A-Z]{3}$/.test(row.funding_currency)) {
      throw new Error('The local release contains an invalid prospect record.');
    }
    const key = Scoring.normalizeName(row.company_name);
    if (!key || keys.has(key)) throw new Error('The local release contains duplicate or invalid company names.');
    keys.add(key);
  }
  return columns;
}

function profileButton(row, text = row.prospect.company_name, className = 'link-button') {
  const button = element('button', text, className);
  button.type = 'button';
  button.setAttribute('aria-label', 'View ' + row.prospect.company_name + ' profile');
  button.addEventListener('click', () => openProfile(row, button));
  return button;
}

function metric(title, value, note) {
  const card = element('article', null, 'metric');
  card.append(element('h2', title), element('strong', value), element('small', note));
  return card;
}

function drawBar(parent, label, value, max, suffix = '') {
  const row = element('div', null, 'bar-row');
  const progress = element('progress');
  progress.max = max;
  progress.value = value;
  progress.setAttribute('aria-label', label);
  row.append(element('span', label), progress, element('span', value + suffix, 'score'));
  parent.append(row);
}

function showOverview() {
  const { ranked } = release;
  const count = ranked.length;
  const average = ranked.reduce((sum, row) => sum + row.computed.total_score, 0) / count;
  const statuses = groupCounts(ranked, row => row.prospect.verification_status);
  const attestations = groupCounts(ranked, row => row.prospect.manual_verification || 'UNKNOWN');
  const priority = ranked.slice(0, priorityLimit);
  const verificationSummary = [...statuses].map(([status, n]) => n + ' ' + readable(status)).join(' · ');
  const attestationSummary = [...attestations].map(([status, n]) => n + ' ' + readable(status)).join(' · ');
  get('metrics').append(
    metric('Total prospects', count, 'In this release'),
    metric('Average score', average.toFixed(1), 'Out of ' + release.rules.components.total_score.max_points),
    metric('Priority accounts', priority.length, 'Highest-ranked prospects'),
    metric('Historical verification', verificationSummary, 'Claude-reported assessments'),
    metric('Manual attestation', attestationSummary, 'Recorded human review status')
  );
  priority.forEach(row => {
    const item = element('li');
    const identity = element('div');
    identity.append(profileButton(row), element('div', row.prospect.funding_stage, 'muted'));
    item.append(element('span', '#' + row.rank, 'muted'), identity, element('span', row.computed.total_score, 'score'));
    get('shortlist').append(item);
  });
  const stages = groupCounts(ranked, ({ prospect }) =>
    prospect.funding_stage === 'Series A extension' ? 'Series A' : prospect.funding_stage);
  [...stages].sort().forEach(([label, n]) => drawBar(get('stage-chart'), label, n, count));
  for (const [min, max] of bands) {
    const n = ranked.filter(({ computed }) => computed.total_score >= min && computed.total_score <= max).length;
    drawBar(get('score-chart'), min + '–' + max, n, count);
  }
}

function showWarnings() {
  const { ranked, metadata, dataset, discrepancies } = release;
  const pending = ranked.filter(({ prospect }) => prospect.manual_verification === 'PENDING').length;
  const full = ranked.filter(({ prospect }) => prospect.verification_status === 'FULLY_VERIFIED').length;
  get('limitations').textContent = full + ' stored “fully verified” labels reflect historical Claude assessments. ' +
    pending + ' of ' + ranked.length + ' manual attestations are pending. Source links and analyst judgments require human review.';
  const warnings = get('warnings');
  if (metadata.historical_reference_date === dataset.metadata.as_of) {
    const independence = metadata.remaining_warnings.filter(issue => issue.code === 'NON_INDEPENDENT_SOURCE');
    independence.forEach(issue => warnings.append(element('li', issue.company + ': ' + issue.message)));
  } else {
    warnings.append(element('li', 'Release metadata is dated ' + metadata.historical_reference_date +
      '. Review the current validator output and update the audit metadata.'));
  }
  if (discrepancies.length) {
    warnings.append(element('li', discrepancies.length + ' computed score or rank differences. ' +
      'The explorer uses recomputed results and export preserves stored data. Details appear in each affected profile.'));
  }
  warnings.hidden = !warnings.childElementCount;
}

function option(parent, value, label) {
  const node = element('option', label);
  node.value = value;
  parent.append(node);
}

function setupExplorer() {
  const stageGroup = new Map([
    ['Series A', 'Series A (all)'], ['Series A extension', 'Series A extension only']
  ]);
  [...new Set(release.ranked.map(({ prospect }) => prospect.funding_stage))].sort().forEach(stage => {
    option(get('stage'), stage, stageGroup.get(stage) || stage);
  });
  for (const [status, label] of Object.entries(historical)) option(get('verification'), status, label);
  for (const [min, max] of bands) option(get('range'), min + ':' + max, min + '–' + max);
  filters.addEventListener('input', showResults);
  filters.addEventListener('submit', event => event.preventDefault());
  filters.addEventListener('reset', () => queueMicrotask(showResults));
  get('export').addEventListener('click', exportCsv);
  showResults();
}

function showResults() {
  const search = get('search').value;
  const stage = get('stage').value;
  const verification = get('verification').value;
  const [min, max] = get('range').value.split(':').map(Number);
  const sort = get('sort').value;
  const field = sort.replace(/^-/, '');
  const direction = sort.startsWith('-') ? -1 : 1;
  const sortValue = row => {
    if (field === 'rank') return row.rank;
    if (field === 'total_score') return row.computed.total_score;
    return row.prospect[field];
  };
  filtered = release.ranked.filter(({ prospect, computed }) =>
    Scoring.matchesCompanyQuery(prospect.company_name, search) &&
    (!stage || prospect.funding_stage === stage || (stage === 'Series A' && prospect.funding_stage === 'Series A extension')) &&
    (!verification || prospect.verification_status === verification) &&
    (max === undefined || (computed.total_score >= min && computed.total_score <= max))
  ).sort((a, b) => {
    const first = sortValue(a), second = sortValue(b);
    const diff = typeof first === 'number' ? first - second : first.localeCompare(second);
    return direction * diff || a.rank - b.rank;
  });
  get('table-body').replaceChildren(...filtered.map(resultRow));
  get('result-count').textContent = filtered.length + ' of ' + release.ranked.length + ' prospects';
  get('empty').hidden = filtered.length !== 0;
  get('export').disabled = filtered.length === 0;
}

function resultRow(row) {
  const { prospect: p, computed, rank } = row;
  const tr = element('tr');
  const company = element('td');
  company.append(profileButton(row));
  const person = element('td', p.decision_maker);
  person.append(element('small', p.decision_maker_role));
  const action = element('td');
  action.append(profileButton(row, 'View profile', 'profile-action'));
  const score = element('td', computed.total_score, 'score');
  const verification = element('td');
  verification.append(element('span', historical[p.verification_status] || readable(p.verification_status), 'badge'));
  tr.append(element('td', rank), company, element('td', currency(p.funding_amount, p.funding_currency)),
    element('td', p.funding_stage), element('td', p.funding_date), person, score, verification,
    element('td', readable(p.manual_verification)), action);
  return tr;
}

function exportCsv() {
  let url;
  try {
    const quote = value => {
      let text = String(value ?? '');
      if (typeof value === 'string' && (/^[\t\r\n]/.test(text) || /^\s*[=+\-@]/.test(text))) text = "'" + text;
      return '"' + text.replaceAll('"', '""') + '"';
    };
    const { columns } = release;
    const lines = [columns.join(','), ...filtered.map(({ prospect }) =>
      columns.map(field => quote(prospect[field])).join(','))];
    url = URL.createObjectURL(new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv;charset=utf-8' }));
    const anchor = element('a');
    anchor.href = url;
    anchor.download = 'prospects-' + release.dataset.metadata.as_of + '.csv';
    document.body.append(anchor);
    try { anchor.click(); } finally { anchor.remove(); }
    feedback('CSV download requested for ' + filtered.length + ' prospects. Check your browser downloads.');
  } catch {
    feedback('CSV export failed. Check whether your browser allows local downloads.');
  } finally {
    if (url) setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

const scoreNames = {
  recency_score: 'Funding recency', round_score: 'Round fit', india_score: 'India presence',
  spend_score: 'Spending signals', decision_maker_score: 'Decision-maker evidence',
  source_score: 'Source quality', product_fit_score: 'Product fit',
  d1_compute_score: 'D1 · Compute', d2_international_score: 'D2 · International',
  d3_scaleup_score: 'D3 · Scale-up', g1_headcount_score: 'G1 · Headcount',
  g2_footprint_score: 'G2 · Footprint', g3_vendor_score: 'G3 · Vendor reliance'
};

function scoreMax(field, rules) {
  if (field === 'recency_score') return rules.recency.max_points;
  if (field === 'round_score') return rules.round_fit.max_points;
  return rules.components[field]?.max_points ?? Math.max(...rules.analyst_judgments.fields[field].allowed);
}

function card(parent, title, lines = [], className = 'panel') {
  const article = element('article', null, className);
  article.append(element('h2', title), ...lines.map(line => element('p', line)));
  parent.append(article);
  return article;
}

function externalLink(label, value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || !url.hostname) return null;
    const link = element('a', label);
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  } catch {
    return null;
  }
}

function openProfile(row, trigger) {
  const { prospect: p, computed, rank } = row;
  const content = get('profile-content');
  const { rules } = release;
  const max = rules.components.total_score.max_points;
  profileTrigger = trigger;
  get('profile-title').textContent = p.company_name;
  content.replaceChildren();
  const add = (title, lines, style = 'profile-block') => card(content, title, lines, style);
  add('#' + rank + ' · ' + computed.total_score + ' / ' + max, [
    p.business_model, 'Headquarters: ' + p.headquarters + ' (' + readable(p.hq_status) + ')',
    'India presence: ' + p.india_presence, 'Website status: ' + (externalLink('Website', p.website) ? 'Link recorded' : p.website)
  ]);
  const funding = [currency(p.funding_amount, p.funding_currency) + ' · ' + p.funding_stage + ' · ' + p.funding_date];
  if (p.funding_currency !== 'USD') {
    funding.push('USD equivalent: ' + currency(p.funding_amount_usd_equivalent, 'USD') + ' (' + p.usd_equivalent_basis + ')');
  }
  add('Funding trigger', funding);
  add('Decision-maker', [p.decision_maker + ' · ' + p.decision_maker_role, 'Finance leader found: ' + p.finance_leader_found]);
  add('Observed facts from research', [p.observed_trigger]);
  add('Inferred spending needs', [p.inferred_pain_point], 'profile-block hypothesis');
  add('Why Volopay may be relevant', [p.why_volopay_now], 'profile-block hypothesis');

  const scoring = add('Scoring components', []);
  const breakdown = rules.components.total_score.formula.split(' + ');
  const subFields = ['spend_score', 'product_fit_score'].flatMap(field => rules.components[field].formula.split(' + '));
  for (const field of breakdown) {
    const maximum = scoreMax(field, rules);
    drawBar(scoring, scoreNames[field], computed[field] ?? p[field], maximum);
  }
  const subScores = add('Scoring subcomponents', []);
  for (const field of subFields) drawBar(subScores, scoreNames[field], p[field], scoreMax(field, rules));

  const sourceCard = add('Source links', ['Links open in a new tab.']);
  const sources = element('ul');
  const sourceEntries = [
    ['Company website', p.website], ['Funding source', p.funding_source_url],
    ['Additional funding source', p.secondary_source_url], ['Decision-maker source', p.decision_maker_source_url],
    ...String(p.additional_source_urls || '').split('|').filter(Boolean).map((url, index) => ['Research source ' + (index + 1), url])
  ];
  for (const [label, url] of sourceEntries) {
    const link = externalLink(label, url);
    const item = element('li');
    if (link) item.append(link, document.createTextNode(' · ' + new URL(link.href).hostname));
    else item.textContent = label + ': ' + (rules.schema.unknown_literals.includes(url) ? url : 'No usable HTTPS link');
    sources.append(item);
  }
  sourceCard.append(sources);
  add('Confidence and verification', [
    'Analyst confidence: ' + p.confidence,
    'Historical Claude assessment: ' + (historical[p.verification_status] || p.verification_status),
    'Manual attestation: ' + readable(p.manual_verification),
    ...(p.manual_verification_note ? [p.manual_verification_note] : []),
    'Data gaps: ' + p.data_gaps
  ]);
  if (row.differences.length) add('Stored versus recomputed', row.differences.map(item =>
    (scoreNames[item.field] || item.field) + ': stored ' + item.stored + ', recomputed ' + item.computed
  ));
  profile.showModal();
  get('close-profile').focus();
}

function showMethodology() {
  const { rules, dataset } = release;
  const target = get('method-content');
  const eligibility = rules.eligibility;
  const asOf = dataset.metadata.as_of;
  const start = new Date(Scoring.parseISODate(asOf));
  start.setUTCDate(start.getUTCDate() - rules.dates.funding_window_days);
  const startDate = start.toISOString().slice(0, 10);
  card(target, 'Ideal customer profile', [
    eligibility.manual_gates.G4, eligibility.manual_gates.G7,
    'Confirmed Volopay customers are excluded.'
  ]);
  card(target, 'Funding eligibility', [
    'Release reference: ' + asOf + '. Historical reference: ' + rules.dates.historical_reference_date + '.',
    'Funding window: ' + startDate + ' to ' + asOf + ' inclusive (' + rules.dates.funding_window_days + ' days back).',
    'Allowed stages: ' + eligibility.allowed_stages.join(', ') + '.',
    'USD-equivalent range: ' + currency(eligibility.min_round_usd, 'USD') + ' to ' + currency(eligibility.max_round_usd, 'USD') + '.',
    'At least ' + eligibility.min_funding_sources + ' funding sources and a named decision-maker with role and source.'
  ]);
  const weights = card(target, 'Scoring weights', ['Total: ' + rules.components.total_score.max_points + ' points.']);
  const criteria = rules.components.total_score.formula.split(' + ');
  const weightsList = element('ul');
  criteria.forEach(field => weightsList.append(element('li', scoreNames[field] + ' · ' + scoreMax(field, rules) + ' points')));
  weights.append(weightsList);
  const tiers = card(target, 'Recency and round bands');
  for (const [title, values, format] of [
    ['Funding recency', rules.recency.tiers, value => value + ' days'],
    ['Round size', rules.round_fit.tiers, value => currency(value, 'USD')]
  ]) {
    tiers.append(element('h3', title));
    const list = element('ul');
    values.forEach(tier => list.append(element('li', format(tier.min) + (tier.min_inclusive ? ' through ' : ' exclusive, through ') +
      format(tier.max) + (tier.max_inclusive ? '' : ' exclusive') + ' · ' + tier.points + ' points')));
    tiers.append(list);
  }
  const ranking = card(target, 'Ranking tie-breaks', [rules.ranking.note]);
  const ordered = element('ol');
  const names = { ...scoreNames, total_score: 'Total score', funding_date: 'Funding date', company_name_lower: 'Company name' };
  rules.ranking.order.forEach(({ field, direction }) =>
    ordered.append(element('li', names[field] + ' · ' + (direction === 'desc' ? 'descending' : 'ascending'))));
  ranking.append(ordered);
  const judgment = card(target, 'Analyst judgments', [rules.analyst_judgments.note]);
  const rubric = element('details');
  rubric.append(element('summary', 'Read component rubrics'));
  Object.entries(rules.analyst_judgments.fields).forEach(([field, config]) =>
    rubric.append(element('p', scoreNames[field] + ': ' + config.rule)));
  judgment.append(rubric);
  const source = card(target, 'Source verification', [rules.sources.independence_note]);
  const limitations = element('ul');
  rules.verification.limitations.forEach(line => limitations.append(element('li', line)));
  source.append(limitations);
  const workflow = card(target, 'Research workflow', [
    'Discover prospects, check reported funding against independent outlets, qualify India presence and B2B AI fit, and document decision-makers. Score the evidence and review inferences before validating and releasing the CSV.'
  ]);
  const guide = element('a', 'Open the monthly rerun guide');
  guide.href = '#rerun';
  workflow.append(guide);
}

async function copyPrompt(text, preview) {
  try {
    await navigator.clipboard.writeText(text);
    feedback('Prompt and shared research rules copied.');
  } catch {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(preview);
    selection.removeAllRanges();
    selection.addRange(range);
    feedback('Clipboard access failed. The prompt is selected. Copy it with your keyboard or context menu.');
  }
}

function showPrompts() {
  const { research } = release;
  const target = get('prompt-content');
  for (const { title, text } of research.prompts) {
    const article = card(target, title);
    const combined = research.shared_rules + '\n\n' + text;
    const preview = element('pre', combined);
    const button = element('button', 'Copy prompt');
    button.type = 'button';
    button.setAttribute('aria-label', 'Copy ' + title + ' prompt');
    button.addEventListener('click', () => copyPrompt(combined, preview));
    article.append(preview, button);
  }
}

function showAudit() {
  const { audit, research, metadata } = release;
  const target = get('audit-content');
  for (const correction of audit.corrections) {
    const article = card(target, 'Validator correction · ' + correction.date, [
      correction.bug, correction.root_cause, correction.fix,
      'Normal validation errors: ' + correction.before.normal.errors + ' → ' + correction.after.normal.errors + '.',
      correction.regression_coverage.length + ' regression tests added. ' +
        correction.after.automated_tests.passed + ' automated tests passed.',
      'Strict-manual validation: ' + correction.after.strict_manual.errors + ' errors and ' +
        correction.after.strict_manual.warnings + ' warning.'
    ]);
    const coverage = element('details');
    const cases = element('ul');
    correction.regression_coverage.forEach(test => cases.append(element('li', test)));
    coverage.append(element('summary', 'Regression coverage'), cases);
    article.append(coverage);
  }
  const remaining = card(target, 'Release warnings · ' + metadata.historical_reference_date);
  const warnings = element('ul');
  metadata.remaining_warnings.forEach(issue => warnings.append(element('li', issue.company + ': ' + issue.message)));
  remaining.append(warnings);
  for (const correction of research.prior_corrections) {
    const article = card(target, correction.title, [correction.text]);
    article.append(element('p', correction.source, 'muted'));
  }
}

async function init() {
  initTheme();
  navigate();
  window.addEventListener('hashchange', () => navigate(true));
  get('close-profile').addEventListener('click', () => profile.close());
  profile.addEventListener('close', () => profileTrigger?.focus());
  try {
    const [dataset, rules, metadata, audit, research, csv] = await Promise.all([
      loadFile('prospects.json'), loadFile('scoring-rules.json'), loadFile('metadata.json'),
      loadFile('correction-log.json'), loadFile('research-content.json'), loadFile('prospects.csv', 'text')
    ]);
    const columns = verifyRelease(dataset, rules, metadata, audit, research, csv);
    const asOf = dataset.metadata.as_of;
    const ranked = Scoring.rankProspects(dataset.prospects, rules, asOf);
    for (const row of ranked) {
      row.differences = Scoring.detectDiscrepancies(row.prospect, row.computed, row.rank, Scoring.runMode(asOf, rules));
    }
    release = { dataset, rules, metadata, audit, research, ranked, columns, discrepancies: ranked.flatMap(row => row.differences) };
    get('snapshot').textContent = 'Reference date · ' + asOf;
    showWarnings();
    showOverview();
    setupExplorer();
    showMethodology();
    showPrompts();
    showAudit();
    get('load-state').hidden = true;
    get('workspace').hidden = false;
  } catch (error) {
    get('load-state').setAttribute('role', 'alert');
    get('load-state').textContent = 'Dashboard data could not load. ' + error.message +
      ' Start the local server from the project root and check that the release files are present and valid.';
  }
}

init();
