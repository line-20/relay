#!/usr/bin/env node
// relay-gh.mjs — the one door Relay's commands use for `gh pr …` and `gh issue …`.
//
// WHY THIS EXISTS. A Claude Code cloud session (claude.ai/code) reaches GitHub through a proxy that
// refuses GraphQL, and `gh pr` / `gh issue` are built on it: every one answers "HTTP 403: GitHub
// GraphQL is not available". REST (`gh api`) works. This takes gh's OWN arguments, so a command
// reads the same in both places and the difference lives here instead of in thirty prompt files.
//
// TWO MODES:
//   gh    (default — a laptop, CI) — hands the arguments to the real `gh`, untouched: same output,
//         same exit code, nothing parsed. Local behaviour can't drift, because there is none here.
//   rest  (CLAUDE_CODE_REMOTE=true) — answers the `pr` / `issue` subcommands Relay uses over REST.
//         Everything else (`gh run`, `gh api`, …) still goes to the real `gh`.
//   RELAY_GH_MODE=gh|rest overrides the detection.
//
// WHAT REST MODE SUPPORTS (anything else is exit 2, never a silent guess):
//   pr view [<n>|<branch>|<url>] [--json f,… [-q <jq>]]     pr diff [<pr>] [--name-only]
//   pr list [--state --head --base --label --author --search --limit --json -q]
//   pr checks [<pr>] [--watch]                              pr create --fill|--title/--body [--draft --base --head --label]
//   pr edit [<pr>] [--title --body --body-file --base --add-label --remove-label]
//   pr comment [<pr>] --body|--body-file                    pr ready [<pr>] [--undo]
//   pr update-branch [<pr>]                                 issue list (as pr list, minus --head/--base)
//   pr merge [<pr>] --merge|--squash|--rebase [--delete-branch] [--match-head-commit <sha>]
//   All take -R/--repo owner/name.
//
// WHERE REST DIFFERS FROM gh, on purpose or by necessity:
//   • reviewDecision is derived from the reviews (APPROVED / CHANGES_REQUESTED / ""); REST does not
//     say REVIEW_REQUIRED. Branch protection still enforces it at merge time.
//   • `pr update-branch` is asynchronous over REST, so this waits until the head has moved: callers
//     `git pull --ff-only` straight after.
//   • `pr ready` has no public REST call; the cloud proxy offers one (…/pulls/<n>/ccr/…), which
//     exists only there — one more reason rest mode is never used on a laptop.
//   • `--paginate` can stop after the first page behind the proxy, so pages are walked by hand
//     (`ghPages`, which relay-checks-gate.mjs shares).
//   • `pr merge --delete-branch` deletes the REMOTE branch only. If GitHub refuses that, the merge
//     still stands: it warns and exits 0.
//
// Pure Node + gh; `-q/--jq` in rest mode also needs the `jq` binary. No other dependencies.

import { execFile, execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const MAX = 256 * 1024 * 1024;
const POLL_MS = Number(process.env.RELAY_GH_POLL_MS) || 3000;
const sleep = ms => new Promise(r => setTimeout(r, ms));

export class UsageError extends Error {}

export function mode(env = process.env) {
  if (env.RELAY_GH_MODE === 'gh' || env.RELAY_GH_MODE === 'rest') return env.RELAY_GH_MODE;
  return env.CLAUDE_CODE_REMOTE === 'true' ? 'rest' : 'gh';
}

// ---------- calling gh api ----------

function run(args, { input, timeout = 120_000 } = {}) {
  return execFileSync('gh', args, { encoding: 'utf8', input, stdio: [input === undefined ? 'ignore' : 'pipe', 'pipe', 'pipe'], timeout, maxBuffer: MAX });
}
const parse = s => (s.trim() ? JSON.parse(s) : null);
const get = path => parse(run(['api', path]));
// Bodies go over stdin as JSON: a value starting with "@", or a multi-line one, needs no quoting.
const send = (method, path, body) => parse(run(['api', '-X', method, path, ...(body ? ['--input', '-'] : [])], { input: body && JSON.stringify(body) }));
const getAsync = path => new Promise((resolve, reject) =>
  execFile('gh', ['api', path], { encoding: 'utf8', timeout: 120_000, maxBuffer: MAX }, (err, out, stderr) => {
    if (err) { err.stderr = stderr; reject(err); } else resolve(parse(out));
  }));

const withPage = (path, page) => `${path}${path.includes('?') ? '&' : '?'}per_page=100&page=${page}`;

// Every item of a paged REST list that wraps its items in an object: `key` names the list, `pick` is
// the jq shape of one item. The page's own size is read first, so the walk ends on a short page only.
export function ghPages(path, key, pick, call = run) {
  const items = [];
  for (let page = 1; ; page++) {
    const lines = call(['api', withPage(path, page), '--jq', `(.${key} | length), (.${key}[] | ${pick})`])
      .split('\n').filter(Boolean).map(l => JSON.parse(l));
    const size = lines.shift();
    if (!Number.isInteger(size)) throw new Error(`unexpected answer from gh for ${path}`);
    items.push(...lines);
    if (size < 100) return items;
  }
}
function pages(path, { until = Infinity, keep = () => true } = {}) {
  const items = [];
  for (let page = 1; ; page++) {
    const got = get(withPage(path, page));
    const list = Array.isArray(got) ? got : got?.items;
    if (!Array.isArray(list)) throw new Error(`unexpected answer from gh for ${path}`);
    items.push(...list.filter(keep));
    if (list.length < 100 || items.length >= until) return items.slice(0, until);
  }
}
async function mapPool(xs, fn, size = 6) {
  const out = new Array(xs.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(size, xs.length) }, async () => {
    while (next < xs.length) { const i = next++; out[i] = await fn(xs[i]); }
  }));
  return out;
}

// ---------- arguments ----------

const SHORT = { '-q': '--jq', '-R': '--repo', '-b': '--body', '-F': '--body-file', '-t': '--title', '-d': '--delete-branch',
  '-m': '--merge', '-s': '--squash', '-r': '--rebase', '-S': '--search', '-L': '--limit', '-l': '--label', '-H': '--head', '-B': '--base', '-f': '--fill', '-A': '--author' };
// What each short flag means where it differs from the table above.
const SHORT_BY = { 'pr list': { '-s': '--state', '-d': '--draft' }, 'issue list': { '-s': '--state' }, 'pr create': { '-d': '--draft' } };
const COMMON = { '--repo': 'value' };
const JSON_FLAGS = { '--json': 'value', '--jq': 'value' };
const SPEC = {
  'pr view': { ...JSON_FLAGS },
  'pr diff': { '--name-only': 'flag', '--color': 'value' },
  'pr checks': { '--watch': 'flag', '--interval': 'value' },
  'pr list': { ...JSON_FLAGS, '--state': 'value', '--head': 'value', '--base': 'value', '--label': 'list', '--author': 'value', '--search': 'value', '--limit': 'value' },
  'issue list': { ...JSON_FLAGS, '--state': 'value', '--label': 'list', '--author': 'value', '--search': 'value', '--limit': 'value' },
  'pr create': { '--fill': 'flag', '--draft': 'flag', '--title': 'value', '--body': 'value', '--body-file': 'value', '--base': 'value', '--head': 'value', '--label': 'list' },
  'pr edit': { '--title': 'value', '--body': 'value', '--body-file': 'value', '--base': 'value', '--add-label': 'list', '--remove-label': 'list' },
  'pr comment': { '--body': 'value', '--body-file': 'value' },
  'pr ready': { '--undo': 'flag' },
  'pr update-branch': {},
  'pr merge': { '--merge': 'flag', '--squash': 'flag', '--rebase': 'flag', '--delete-branch': 'flag', '--match-head-commit': 'value' },
};
const NO_TARGET = new Set(['pr list', 'issue list', 'pr create']);

// Strict: an unknown flag is a usage error. Ignoring one would answer a different question.
export function parseArgs(command, argv) {
  const spec = SPEC[command];
  if (!spec) throw new UsageError(`\`gh ${command}\` is not supported over REST`);
  const flags = { ...COMMON, ...spec }, opts = {};
  let target = null;
  for (let i = 0; i < argv.length; i++) {
    let a = argv[i], inline;
    if (a.startsWith('--') && a.includes('=')) { inline = a.slice(a.indexOf('=') + 1); a = a.slice(0, a.indexOf('=')); }
    if (/^-[A-Za-z]$/.test(a)) a = SHORT_BY[command]?.[a] ?? SHORT[a] ?? a;
    if (!a.startsWith('-')) {
      if (target !== null || NO_TARGET.has(command)) throw new UsageError(`unexpected argument "${a}"`);
      target = a;
      continue;
    }
    const kind = flags[a];
    if (!kind) throw new UsageError(`\`gh ${command} ${a}\` is not supported over REST`);
    const key = a.slice(2);
    if (kind === 'flag') {
      if (inline !== undefined && inline !== 'true' && inline !== 'false') throw new UsageError(`bad value for ${a}`);
      opts[key] = inline !== 'false';
      continue;
    }
    const value = inline ?? argv[++i];
    if (value === undefined) throw new UsageError(`${a} needs a value`);
    if (kind === 'list') opts[key] = [...(opts[key] || []), ...value.split(',').map(s => s.trim()).filter(Boolean)];
    else opts[key] = value;
  }
  if (opts.jq !== undefined && opts.json === undefined) throw new UsageError('cannot use `--jq` without specifying `--json`');
  if (opts.limit !== undefined && !/^[1-9]\d*$/.test(opts.limit)) throw new UsageError('--limit needs a positive number');
  return { target, opts };
}

function bodyFrom(opts) {
  if (opts.body !== undefined && opts['body-file'] !== undefined) throw new UsageError('use --body or --body-file, not both');
  if (opts['body-file'] !== undefined) return fs.readFileSync(opts['body-file'] === '-' ? 0 : opts['body-file'], 'utf8');
  return opts.body;
}

// ---------- which repo, which PR ----------

const git = (...args) => execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: MAX }).trim();
const gitOr = (fallback, ...args) => { try { return git(...args); } catch { return fallback; } };

export function repoFromUrl(url) {
  const m = /[/:]([^/:\s]+)\/([^/\s]+?)(?:\.git)?\/?$/.exec(url || '');
  return m ? `${m[1]}/${m[2]}` : null;
}
function repoOf(opts) {
  const repo = opts.repo ? repoFromUrl(`/${opts.repo}`) : process.env.GH_REPO ? repoFromUrl(`/${process.env.GH_REPO}`) : repoFromUrl(gitOr('', 'remote', 'get-url', 'origin'));
  if (!repo) throw new Error('could not tell which GitHub repository this is — no usable `origin` remote; pass --repo owner/name');
  return repo;
}

// The branch name GitHub knows: what the local branch tracks, else its own name.
function currentBranch() {
  const local = gitOr('', 'branch', '--show-current');
  if (!local) throw new Error('not on any branch — pass a PR number');
  const merge = gitOr('', 'config', `branch.${local}.merge`).replace(/^refs\/heads\//, '');
  const base = gitOr('', 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD').replace(/^origin\//, '');
  // A slice branch cut with `git switch -C x origin/main` tracks main; its PR is still headed `x`.
  return merge && merge !== base && !(merge === 'main' || merge === 'master') ? merge : local;
}

function prByBranch(repo, branch) {
  const owner = repo.split('/')[0];
  // The endpoint IGNORES a `head` it can't parse and returns every PR, so check each answer.
  const found = pages(`repos/${repo}/pulls?state=all&head=${encodeURIComponent(`${owner}:${branch}`)}`, { keep: p => p.head.ref === branch });
  const pick = found.find(p => p.state === 'open') || found[0];
  if (!pick) throw new Error(`no pull requests found for branch "${branch}"`);
  return pick.number;
}
function resolve(target, opts) {
  const url = /^https?:\/\/[^/]+\/([^/]+\/[^/]+)\/pull\/(\d+)/.exec(target || '');
  if (url) return { repo: url[1], n: Number(url[2]) };
  const repo = repoOf(opts);
  if (/^#?\d+$/.test(target || '')) return { repo, n: Number(target.replace('#', '')) };
  return { repo, n: prByBranch(repo, target || currentBranch()) };
}

// ---------- gh's JSON shape, from REST ----------

const user = u => ({ login: u?.login ?? 'ghost' });
export const prState = p => (p.merged_at ? 'MERGED' : p.state.toUpperCase());
export function mergeableOf(p) {
  if (p.mergeable === true) return 'MERGEABLE';
  if (p.mergeable === false) return 'CONFLICTING';
  return 'UNKNOWN';
}
// The latest verdict of each reviewer counts; a comment doesn't replace a verdict, a dismissal does.
export function reviewDecision(reviews) {
  const latest = new Map();
  for (const r of reviews) if (['APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'].includes(r.state)) latest.set(r.user?.login, r.state);
  const states = [...latest.values()];
  return states.includes('CHANGES_REQUESTED') ? 'CHANGES_REQUESTED' : states.includes('APPROVED') ? 'APPROVED' : '';
}
const SHARED = {
  number: p => p.number, title: p => p.title, body: p => p.body ?? '', url: p => p.html_url, author: p => user(p.user),
  createdAt: p => p.created_at, updatedAt: p => p.updated_at, closedAt: p => p.closed_at,
  labels: p => (p.labels || []).map(l => ({ id: l.node_id, name: l.name, description: l.description, color: l.color })),
};
const PR_FIELDS = {
  ...SHARED,
  id: p => p.node_id, state: prState, isDraft: p => !!p.draft, mergedAt: p => p.merged_at,
  headRefName: p => p.head.ref, headRefOid: p => p.head.sha, baseRefName: p => p.base.ref, baseRefOid: p => p.base.sha,
  isCrossRepository: p => p.head.repo?.full_name !== p.base.repo?.full_name,
  // On an open PR merge_commit_sha is GitHub's throwaway test merge; gh reports none.
  mergeCommit: p => (p.merged_at && p.merge_commit_sha ? { oid: p.merge_commit_sha } : null),
};
const PR_DETAIL = { // only on the single-PR endpoint
  mergeable: mergeableOf, mergeStateStatus: p => (p.mergeable_state || 'unknown').toUpperCase(), mergedBy: p => (p.merged_by ? user(p.merged_by) : null),
  additions: p => p.additions, deletions: p => p.deletions, changedFiles: p => p.changed_files,
};
const PR_LISTS = { // a list endpoint of their own: field → [path, shape]
  files: ['pulls', 'files', xs => xs.map(f => ({ path: f.filename, additions: f.additions, deletions: f.deletions }))],
  comments: ['issues', 'comments', xs => xs.map(c => ({ id: c.node_id, author: user(c.user), body: c.body, createdAt: c.created_at, url: c.html_url }))],
  reviews: ['pulls', 'reviews', xs => xs.map(r => ({ id: r.node_id, author: user(r.user), body: r.body, state: r.state, submittedAt: r.submitted_at }))],
  reviewDecision: ['pulls', 'reviews', reviewDecision],
  commits: ['pulls', 'commits', xs => xs.map(c => ({ oid: c.sha, messageHeadline: c.commit.message.split('\n')[0], messageBody: c.commit.message.split('\n').slice(1).join('\n').trim() }))],
};
const ISSUE_FIELDS = { ...SHARED, id: p => p.node_id, state: p => p.state.toUpperCase(), assignees: p => (p.assignees || []).map(user) };

function fieldsOf(opts, known) {
  const fields = opts.json.split(',').map(s => s.trim()).filter(Boolean);
  const bad = fields.filter(f => !known.some(k => Object.hasOwn(k, f)));
  if (bad.length || !fields.length) throw new UsageError(`unknown or unsupported JSON field: "${bad.join('", "')}"\nAvailable over REST: ${known.flatMap(k => Object.keys(k)).sort().join(', ')}`);
  return fields;
}
async function pagesAsync(path) {
  const items = [];
  for (let page = 1; ; page++) {
    const got = await getAsync(withPage(path, page));
    items.push(...got);
    if (got.length < 100) return items;
  }
}
// GitHub works out mergeability in the background: the first read after a push says null.
async function detail(repo, n, needMergeable) {
  let p = await getAsync(`repos/${repo}/pulls/${n}`);
  for (let i = 0; needMergeable && p.state === 'open' && p.mergeable === null && i < 5; i++) {
    await sleep(POLL_MS);
    p = await getAsync(`repos/${repo}/pulls/${n}`);
  }
  return p;
}
const needsMergeable = fields => fields.some(f => f === 'mergeable' || f === 'mergeStateStatus');
async function shapePr(repo, p, fields) {
  const out = {};
  for (const f of fields) {
    if (PR_FIELDS[f]) out[f] = PR_FIELDS[f](p);
    else if (PR_DETAIL[f]) out[f] = PR_DETAIL[f](p);
    else { const [kind, leaf, shape] = PR_LISTS[f]; out[f] = shape(await pagesAsync(`repos/${repo}/${kind}/${p.number}/${leaf}`)); }
  }
  return out;
}
function emit(value, opts) {
  if (opts.jq === undefined) return console.log(JSON.stringify(value));
  // gh prints an empty line for null where jq prints "null"; callers test for emptiness.
  const r = spawnSync('jq', ['-rc', `(${opts.jq}\n) | if . == null then "" else . end`], { input: JSON.stringify(value), encoding: 'utf8', maxBuffer: MAX });
  if (r.error) throw new Error(`--jq needs the jq binary in a cloud session (${r.error.code})`);
  if (r.status !== 0) throw new Error(r.stderr.trim());
  process.stdout.write(r.stdout);
}

// ---------- the subcommands ----------

const COMMANDS = {
  async 'pr view'(target, opts) {
    const fields = opts.json !== undefined ? fieldsOf(opts, [PR_FIELDS, PR_DETAIL, PR_LISTS]) : null;
    const { repo, n } = resolve(target, opts);
    const p = await detail(repo, n, fields && needsMergeable(fields));
    if (fields) return emit(await shapePr(repo, p, fields), opts);
    console.log(`title:\t${p.title}\nstate:\t${p.draft && p.state === 'open' ? 'DRAFT' : prState(p)}\nauthor:\t${user(p.user).login}\nlabels:\t${(p.labels || []).map(l => l.name).join(', ')}\nnumber:\t${p.number}\nurl:\t${p.html_url}\n--\n${p.body ?? ''}`);
  },

  async 'pr diff'(target, opts) {
    const { repo, n } = resolve(target, opts);
    if (opts['name-only']) return console.log(pages(`repos/${repo}/pulls/${n}/files`).map(f => f.filename).join('\n'));
    process.stdout.write(run(['api', '-H', 'Accept: application/vnd.github.diff', `repos/${repo}/pulls/${n}`]));
  },

  'pr list': (_, opts) => list('pr', opts),
  'issue list': (_, opts) => list('issue', opts),

  async 'pr checks'(target, opts) {
    const { repo, n } = resolve(target, opts);
    const every = opts.interval ? Number(opts.interval) * 1000 : 10_000;
    if (!(every > 0)) throw new UsageError('--interval needs a number of seconds');
    for (;;) {
      const p = get(`repos/${repo}/pulls/${n}`);
      const rows = checkRows(repo, p.head.sha);
      if (!rows.length) throw new Error(`no checks reported on the '${p.head.ref}' branch`);
      const has = b => rows.some(r => r.bucket === b);
      if (opts.watch && has('pending')) { await sleep(every); continue; }
      console.log(rows.map(r => `${r.name}\t${r.bucket}\t${r.url}`).join('\n'));
      return has('fail') || has('cancel') ? 1 : has('pending') ? 8 : 0; // gh's own exit codes
    }
  },

  async 'pr create'(_, opts) {
    const repo = repoOf(opts);
    const base = opts.base || get(`repos/${repo}`).default_branch;
    const head = opts.head || currentBranch();
    let title = opts.title, body = bodyFrom(opts);
    if (opts.fill) {
      const log = git('log', '--reverse', '--format=%s%x1f%b%x1e', `origin/${base}..HEAD`).split('\x1e').map(s => s.trim()).filter(Boolean).map(s => s.split('\x1f'));
      if (!log.length) throw new Error(`no commits between origin/${base} and HEAD — nothing to open a PR for`);
      title ??= log.length === 1 ? log[0][0] : head.replace(/[-_]/g, ' ');
      body ??= log.length === 1 ? (log[0][1] || '').trim() : log.map(c => `- ${c[0]}`).join('\n');
    }
    if (!title || body === undefined) throw new UsageError('must provide `--title` and `--body` (or `--fill`)');
    const p = send('POST', `repos/${repo}/pulls`, { title, body, head, base, draft: !!opts.draft });
    if (opts.label) send('POST', `repos/${repo}/issues/${p.number}/labels`, { labels: opts.label });
    console.log(p.html_url);
  },

  async 'pr edit'(target, opts) {
    const body = bodyFrom(opts);
    const patch = Object.fromEntries(Object.entries({ title: opts.title, body, base: opts.base }).filter(([, v]) => v !== undefined));
    if (!Object.keys(patch).length && !opts['add-label'] && !opts['remove-label']) throw new UsageError('nothing to edit');
    const { repo, n } = resolve(target, opts);
    if (Object.keys(patch).length) send('PATCH', `repos/${repo}/pulls/${n}`, patch);
    if (opts['add-label']) send('POST', `repos/${repo}/issues/${n}/labels`, { labels: opts['add-label'] });
    for (const l of opts['remove-label'] || []) {
      try { send('DELETE', `repos/${repo}/issues/${n}/labels/${encodeURIComponent(l)}`); } catch (e) { if (!/404/.test(String(e.stderr))) throw e; }
    }
    console.log(get(`repos/${repo}/pulls/${n}`).html_url);
  },

  async 'pr comment'(target, opts) {
    const body = bodyFrom(opts);
    if (!body?.trim()) throw new UsageError('must provide `--body` or `--body-file`');
    const { repo, n } = resolve(target, opts);
    console.log(send('POST', `repos/${repo}/issues/${n}/comments`, { body }).html_url);
  },

  async 'pr ready'(target, opts) {
    const { repo, n } = resolve(target, opts);
    const draft = !!opts.undo;
    if (get(`repos/${repo}/pulls/${n}`).draft === draft) return console.log(`#${n} is already ${draft ? 'a draft' : 'ready for review'}`);
    send('POST', `repos/${repo}/pulls/${n}/ccr/${draft ? 'convert_to_draft' : 'ready_for_review'}`);
    console.log(`#${n} is ${draft ? 'converted to draft' : 'marked as ready for review'}`);
  },

  async 'pr update-branch'(target, opts) {
    const { repo, n } = resolve(target, opts);
    const before = get(`repos/${repo}/pulls/${n}`).head.sha;
    try { send('PUT', `repos/${repo}/pulls/${n}/update-branch`, { expected_head_sha: before }); } catch (e) {
      if (/no new commits/i.test(`${e.stderr}${e.stdout}`)) return console.log('PR branch already up-to-date');
      throw e;
    }
    for (let i = 0; i < 40; i++) {
      if (get(`repos/${repo}/pulls/${n}`).head.sha !== before) return console.log('PR branch updated');
      await sleep(POLL_MS);
    }
    throw new Error('GitHub accepted the update but the PR head has not moved yet — re-check before pulling');
  },

  async 'pr merge'(target, opts) {
    const how = ['merge', 'squash', 'rebase'].filter(m => opts[m]);
    if (how.length !== 1) throw new UsageError('pick exactly one of --merge, --squash or --rebase');
    const { repo, n } = resolve(target, opts);
    const p = get(`repos/${repo}/pulls/${n}`);
    const pin = opts['match-head-commit'];
    if (p.merged_at) console.log(`#${n} was already merged`);
    else {
      const r = send('PUT', `repos/${repo}/pulls/${n}/merge`, { merge_method: how[0], ...(pin ? { sha: pin } : {}) });
      if (!r?.merged) throw new Error(`GitHub did not merge #${n}: ${r?.message ?? 'no answer'}`);
      console.log(`merged #${n} (${how[0]}) as ${r.sha}`);
    }
    // Never a fork's branch: the same name in THIS repo would be somebody else's.
    if (!opts['delete-branch'] || p.head.repo?.full_name !== p.base.repo.full_name) return;
    try { send('DELETE', `repos/${repo}/git/refs/heads/${p.head.ref.split('/').map(encodeURIComponent).join('/')}`); console.log(`deleted remote branch ${p.head.ref}`); } catch (e) {
      console.error(`warning: merged, but the remote branch ${p.head.ref} was not deleted: ${reason(e)}`);
    }
  },
};

function checkRows(repo, sha) {
  const runs = ghPages(`repos/${repo}/commits/${sha}/check-runs`, 'check_runs', '{name, status, conclusion, url: .html_url}');
  const statuses = ghPages(`repos/${repo}/commits/${sha}/status`, 'statuses', '{name: .context, state, url: .target_url}');
  const bucket = c => (c.status !== 'completed' ? 'pending' : c.conclusion === 'success' ? 'pass' : ['skipped', 'neutral'].includes(c.conclusion) ? 'skipping' : c.conclusion === 'cancelled' ? 'cancel' : 'fail');
  return [...runs.map(c => ({ name: c.name, bucket: bucket(c), url: c.url ?? '' })),
    ...statuses.map(s => ({ name: s.name, bucket: { success: 'pass', pending: 'pending' }[s.state] || 'fail', url: s.url ?? '' }))];
}

async function list(kind, opts) {
  const isPr = kind === 'pr', known = isPr ? [PR_FIELDS, PR_DETAIL, PR_LISTS] : [ISSUE_FIELDS];
  const fields = opts.json !== undefined ? fieldsOf(opts, known) : null;
  const state = opts.state || 'open', limit = Number(opts.limit || 30);
  if (!(isPr ? ['open', 'closed', 'merged', 'all'] : ['open', 'closed', 'all']).includes(state)) throw new UsageError(`bad --state "${state}"`);
  const repo = repoOf(opts);
  let rows;
  // Free text, labels and authors only exist on the search endpoint, whose hits lack the PR's branches.
  if (opts.search !== undefined || opts.label || opts.author) {
    const quote = s => (/\s/.test(s) ? `"${s}"` : s);
    const q = [`repo:${repo}`, `is:${kind}`, state !== 'all' && `is:${state}`, opts.head && `head:${opts.head}`, opts.base && `base:${opts.base}`,
      ...(opts.label || []).map(l => `label:${quote(l)}`), opts.author && `author:${opts.author}`, opts.search].filter(Boolean).join(' ');
    rows = pages(`search/issues?q=${encodeURIComponent(q)}`, { until: limit });
    if (isPr) rows = await mapPool(rows, r => detail(repo, r.number, fields && needsMergeable(fields)));
  } else if (isPr) {
    const q = [`state=${state === 'merged' ? 'closed' : state}`, opts.head && `head=${encodeURIComponent(`${repo.split('/')[0]}:${opts.head}`)}`, opts.base && `base=${encodeURIComponent(opts.base)}`].filter(Boolean).join('&');
    // As gh: `closed` means closed OR merged here, `merged` only merged. The head is re-checked (see prByBranch).
    rows = pages(`repos/${repo}/pulls?${q}`, { until: limit, keep: p => (state !== 'merged' || p.merged_at) && (!opts.head || p.head.ref === opts.head) });
    if (fields?.some(f => PR_DETAIL[f])) rows = await mapPool(rows, r => detail(repo, r.number, needsMergeable(fields)));
  } else rows = pages(`repos/${repo}/issues?state=${state}`, { until: limit, keep: i => !i.pull_request });

  if (fields) {
    return emit(await mapPool(rows, r => (isPr ? shapePr(repo, r, fields) : Promise.resolve(Object.fromEntries(fields.map(f => [f, ISSUE_FIELDS[f](r)]))))), opts);
  }
  for (const r of rows) console.log(isPr ? `${r.number}\t${r.title}\t${r.head.ref}\t${r.draft && r.state === 'open' ? 'DRAFT' : prState(r)}\t${r.created_at}` : `${r.number}\t${r.state.toUpperCase()}\t${r.title}\t${(r.labels || []).map(l => l.name).join(', ')}\t${r.updated_at}`);
}

const reason = e => String(e.stderr || e.message || e).trim().split('\n').slice(0, 3).join(' ');

export async function main(argv) {
  const command = argv.slice(0, 2).join(' ');
  if (mode() === 'gh' || !['pr', 'issue'].includes(argv[0])) {
    const r = spawnSync('gh', argv, { stdio: 'inherit' });
    if (r.error) { console.error(`relay-gh: could not run gh (${r.error.code})`); return 127; }
    return r.status ?? 1;
  }
  try {
    const { target, opts } = parseArgs(command, argv.slice(2));
    return (await COMMANDS[command](target, opts)) || 0;
  } catch (e) {
    console.error(e instanceof UsageError ? `relay-gh: ${e.message}` : reason(e));
    return e instanceof UsageError ? 2 : 1;
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === fs.realpathSync(process.argv[1])) {
  process.stdout.on('error', e => process.exit(e.code === 'EPIPE' ? 0 : 1)); // `… | head` closed the pipe
  // exitCode, not exit(): a long diff on a pipe must finish flushing first.
  main(process.argv.slice(2)).then(code => { process.exitCode = code; });
}
