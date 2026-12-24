// Tests for plugins/relay/scripts/relay-gh.mjs — gh's own arguments, answered by gh on a laptop and by
// REST in a cloud session. Self-contained, no deps. Run: node scripts/tests/test_relay_gh.mjs
//
// The real script runs as a subprocess against a fake `gh` on PATH. What matters most is pinned
// first: on a laptop the arguments reach the real gh UNCHANGED.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { mode, parseArgs, repoFromUrl, reviewDecision, UsageError } from '../../plugins/relay/scripts/relay-gh.mjs';

const SCRIPT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'plugins', 'relay', 'scripts', 'relay-gh.mjs');
const SHA = 'a'.repeat(40), SHA2 = 'b'.repeat(40);

const pull = (extra = {}) => ({
  number: 7, title: 'T', body: 'B', html_url: 'https://github.com/o/r/pull/7', state: 'open', draft: false, merged_at: null,
  mergeable: true, mergeable_state: 'clean', merge_commit_sha: SHA2, user: { login: 'ann' }, labels: [], created_at: '2026-01-01T00:00:00Z',
  head: { ref: 'slice', sha: SHA, repo: { full_name: 'o/r' } }, base: { ref: 'main', sha: SHA2, repo: { full_name: 'o/r' } }, ...extra,
});

// Fake gh. `routes` maps "METHOD path-regex" → a JSON answer, an array of answers (one per call, the
// last repeats) wrapped as { seq: [...] }, or { fail: 'stderr text' }. Every call is logged as JSON.
function relayGh(args, { routes = {}, env = {}, cwd, stdin } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-gh-'));
  fs.writeFileSync(path.join(dir, 'routes.json'), JSON.stringify(routes));
  fs.writeFileSync(path.join(dir, 'gh'), `#!/usr/bin/env node
const fs = require('fs'), path = require('path');
const dir = ${JSON.stringify(dir)}, a = process.argv.slice(2), log = path.join(dir, 'calls.log');
const input = a.includes('--input') ? JSON.parse(fs.readFileSync(0, 'utf8')) : undefined;
const prior = fs.existsSync(log) ? fs.readFileSync(log, 'utf8').split('\\n').filter(Boolean).map(l => JSON.parse(l)) : [];
if (a[0] !== 'api') {
  fs.appendFileSync(log, JSON.stringify({ args: a }) + '\\n');
  process.stdout.write('real gh\\n'); process.stderr.write('real err\\n'); process.exit(3);
}
const method = a.includes('-X') ? a[a.indexOf('-X') + 1] : 'GET', url = a.find(x => /^(repos|search)\\//.test(x));
const call = method + ' ' + url;
fs.appendFileSync(log, JSON.stringify({ args: a, call, input }) + '\\n');
const routes = JSON.parse(fs.readFileSync(path.join(dir, 'routes.json'), 'utf8'));
const key = Object.keys(routes).find(k => new RegExp('^' + k + '$').test(call));
if (!key) { process.stderr.write('no route: ' + call + '\\n'); process.exit(1); }
let r = routes[key];
if (r && r.seq) r = r.seq[Math.min(prior.filter(c => c.call === call).length, r.seq.length - 1)];
if (r && r.fail) { process.stderr.write(r.fail + '\\n'); process.exit(1); }
if (a.includes('--jq')) { const xs = Object.values(r)[0]; process.stdout.write([xs.length, ...xs].map(x => JSON.stringify(x)).join('\\n') + '\\n'); }
else process.stdout.write(typeof r === 'string' ? r : JSON.stringify(r));
`, { mode: 0o755 });
  const r = spawnSync(process.execPath, [SCRIPT, ...args], {
    encoding: 'utf8', cwd, input: stdin,
    env: { ...process.env, GH_REPO: 'o/r', RELAY_GH_MODE: 'rest', RELAY_GH_POLL_MS: '5', ...env, PATH: `${dir}${path.delimiter}${process.env.PATH}` },
  });
  const log = path.join(dir, 'calls.log');
  const calls = fs.existsSync(log) ? fs.readFileSync(log, 'utf8').split('\n').filter(Boolean).map(l => JSON.parse(l)) : [];
  return { code: r.status, out: r.stdout, err: r.stderr, calls, writes: calls.filter(c => c.call && !c.call.startsWith('GET')) };
}
const PR = { 'GET repos/o/r/pulls/7': pull() };

// ---------- laptop: hands off ----------

test('mode: gh unless this is a cloud session; the override wins both ways', () => {
  assert.equal(mode({}), 'gh');
  assert.equal(mode({ CLAUDE_CODE_REMOTE: 'false' }), 'gh');
  assert.equal(mode({ CLAUDE_CODE_REMOTE: 'true' }), 'rest');
  assert.equal(mode({ CLAUDE_CODE_REMOTE: 'true', RELAY_GH_MODE: 'gh' }), 'gh');
  assert.equal(mode({ RELAY_GH_MODE: 'rest' }), 'rest');
});

test('on a laptop every argument, both streams and the exit code pass through untouched', () => {
  const env = { RELAY_GH_MODE: '', CLAUDE_CODE_REMOTE: '' };
  for (const args of [['pr', 'merge', '7', '--auto', '--some-new-flag', 'a b'], ['pr', 'edit', '7', '--body', '@x\n"y"'], ['issue', 'develop', '3'], ['pr']]) {
    const r = relayGh(args, { env });
    assert.deepEqual(r.calls, [{ args }]);
    assert.deepEqual([r.code, r.out, r.err], [3, 'real gh\n', 'real err\n']);
  }
});

test('in the cloud, anything that is not pr/issue still goes to the real gh', () => {
  assert.deepEqual(relayGh(['run', 'view', '9', '--log-failed']).calls, [{ args: ['run', 'view', '9', '--log-failed'] }]);
});

// ---------- arguments ----------

test('parseArgs: gh\'s spellings, and per-command short flags', () => {
  assert.deepEqual(parseArgs('pr view', ['7', '--json', 'a,b', '-q', '.a']), { target: '7', opts: { json: 'a,b', jq: '.a' } });
  assert.deepEqual(parseArgs('pr merge', ['7', '-s', '-d']).opts, { squash: true, 'delete-branch': true });
  assert.deepEqual(parseArgs('pr list', ['-s', 'merged', '--label=x,y', '-l', 'z']).opts, { state: 'merged', label: ['x', 'y', 'z'] });
  assert.deepEqual(parseArgs('pr create', ['-d', '-f']).opts, { draft: true, fill: true });
});

test('an unsupported flag, subcommand or field is exit 2 and touches nothing', () => {
  for (const args of [['pr', 'merge', '7', '--squash', '--auto'], ['pr', 'merge', '7', '--admin', '--merge'], ['pr', 'close', '7'], ['pr', 'view', '7', '--json', 'nope'],
    ['pr', 'view', '7', '8'], ['pr', 'view', '7', '-q', '.x'], ['pr', 'merge', '7'], ['pr', 'merge', '7', '--merge', '--squash'], ['pr', 'edit', '7'], ['pr', 'comment', '7']]) {
    const r = relayGh(args, { routes: PR });
    assert.equal(r.code, 2, args.join(' '));
    assert.deepEqual(r.writes, []);
  }
  assert.throws(() => parseArgs('pr list', ['--limit', '0']), UsageError);
});

test('repoFromUrl reads https, ssh and proxied remotes', () => {
  for (const u of ['https://github.com/o/r', 'https://github.com/o/r.git', 'git@github.com:o/r.git', 'http://local@127.0.0.1:99/git/o/r']) assert.equal(repoFromUrl(u), 'o/r');
  assert.equal(repoFromUrl(''), null);
});

// ---------- reading ----------

test('pr view answers in gh\'s JSON shape', () => {
  const view = (extra, fields) => JSON.parse(relayGh(['pr', 'view', '7', '--json', fields], { routes: { 'GET repos/o/r/pulls/7': pull(extra) } }).out);
  assert.deepEqual(view({}, 'number,url,state,isDraft,mergeable,mergeStateStatus,headRefOid,mergedAt,mergeCommit'),
    { number: 7, url: 'https://github.com/o/r/pull/7', state: 'OPEN', isDraft: false, mergeable: 'MERGEABLE', mergeStateStatus: 'CLEAN', headRefOid: SHA, mergedAt: null, mergeCommit: null });
  assert.deepEqual(view({ state: 'closed', merged_at: 'x' }, 'state,mergeCommit'), { state: 'MERGED', mergeCommit: { oid: SHA2 } });
  assert.deepEqual(view({ state: 'closed' }, 'state'), { state: 'CLOSED' });
  assert.deepEqual(view({ mergeable: false }, 'mergeable'), { mergeable: 'CONFLICTING' });
});

test('pr view -q prints raw text, and nothing for null', () => {
  assert.equal(relayGh(['pr', 'view', '7', '--json', 'headRefOid', '-q', '.headRefOid'], { routes: PR }).out, `${SHA}\n`);
  assert.equal(relayGh(['pr', 'view', '7', '--json', 'mergedAt', '-q', '.mergedAt'], { routes: PR }).out, '\n');
});

test('pr view waits while GitHub is still working out mergeability', () => {
  const r = relayGh(['pr', 'view', '7', '--json', 'mergeable'], { routes: { 'GET repos/o/r/pulls/7': { seq: [pull({ mergeable: null }), pull()] } } });
  assert.deepEqual(JSON.parse(r.out), { mergeable: 'MERGEABLE' });
});

test('by branch: an open PR beats a newer closed one, and a stranger\'s PR is never returned', () => {
  const byHead = found => ({ 'GET repos/o/r/pulls\\?state=all&head=o%3Aslice&.*': found, 'GET repos/o/r/pulls/7': pull() });
  const args = ['pr', 'view', 'slice', '--json', 'number'];
  assert.deepEqual(JSON.parse(relayGh(args, { routes: byHead([pull({ number: 9, state: 'closed' }), pull()]) }).out), { number: 7 });
  const none = relayGh(args, { routes: byHead([pull({ head: { ref: 'other', sha: SHA } })]) });
  assert.equal(none.code, 1);
  assert.match(none.err, /no pull requests found for branch "slice"/);
});

test('reviewDecision: each reviewer\'s latest verdict counts; comments do not clear one', () => {
  const r = (login, state) => ({ user: { login }, state });
  assert.equal(reviewDecision([]), '');
  assert.equal(reviewDecision([r('a', 'CHANGES_REQUESTED'), r('a', 'COMMENTED')]), 'CHANGES_REQUESTED');
  assert.equal(reviewDecision([r('a', 'CHANGES_REQUESTED'), r('a', 'APPROVED')]), 'APPROVED');
  assert.equal(reviewDecision([r('a', 'APPROVED'), r('b', 'CHANGES_REQUESTED')]), 'CHANGES_REQUESTED');
  assert.equal(reviewDecision([r('a', 'APPROVED'), r('a', 'DISMISSED')]), '');
});

test('pr list --state merged drops closed-unmerged PRs and walks every page up to the limit', () => {
  const page = n => Array.from({ length: 100 }, (_, i) => pull({ number: n + i, state: 'closed', merged_at: i % 2 ? 'x' : null }));
  const routes = { 'GET .*&page=1': page(1000), 'GET .*&page=2': page(2000), 'GET .*&page=3': [] };
  const nums = limit => JSON.parse(relayGh(['pr', 'list', '--state', 'merged', '--limit', limit, '--json', 'number'], { routes }).out);
  assert.equal(nums('500').length, 100);
  assert.equal(nums('60').length, 60);
});

test('pr list --search goes to search, scoped to this repo, and still knows the branch', () => {
  const r = relayGh(['pr', 'list', '--search', 'a b', '--state', 'merged', '--json', 'headRefName'], { routes: { 'GET search/issues.*': { total_count: 1, items: [{ number: 7 }] }, ...PR } });
  assert.deepEqual(JSON.parse(r.out), [{ headRefName: 'slice' }]);
  assert.match(decodeURIComponent(r.calls[0].call), /q=repo:o\/r is:pr is:merged a b&/);
});

test('issue list leaves pull requests out', () => {
  const issue = { ...pull(), number: 3 };
  const r = relayGh(['issue', 'list', '--json', 'number'], { routes: { 'GET repos/o/r/issues.*': [{ ...issue, number: 4, pull_request: {} }, issue] } });
  assert.deepEqual(JSON.parse(r.out), [{ number: 3 }]);
});

test('pr diff: the raw diff, or the file names', () => {
  const routes = { 'GET repos/o/r/pulls/7': 'diff --git a/x b/x\n', 'GET repos/o/r/pulls/7/files.*': [{ filename: 'x' }, { filename: 'y' }] };
  const raw = relayGh(['pr', 'diff', '7'], { routes });
  assert.equal(raw.out, 'diff --git a/x b/x\n');
  assert.ok(raw.calls[0].args.includes('Accept: application/vnd.github.diff'));
  assert.equal(relayGh(['pr', 'diff', '7', '--name-only'], { routes }).out, 'x\ny\n');
});

test('pr checks uses gh\'s exit codes: 0 pass, 1 fail, 8 pending, 1 when there are none', () => {
  const checks = (...cs) => relayGh(['pr', 'checks', '7'], { routes: { ...PR, 'GET .*/check-runs.*': { check_runs: cs.map(([status, conclusion]) => ({ name: 'T', status, conclusion })) }, 'GET .*/status\\?.*': { statuses: [] } } });
  assert.equal(checks(['completed', 'success'], ['completed', 'skipped']).code, 0);
  assert.equal(checks(['completed', 'failure'], ['queued', null]).code, 1);
  assert.equal(checks(['queued', null]).code, 8);
  assert.match(checks().err, /no checks reported/);
});

// ---------- writing ----------

function repo(commits) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'relay-gh-repo-'));
  const git = (...a) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false', ...a], { cwd: dir, stdio: 'pipe' });
  git('init', '-q', '-b', 'main'); git('commit', '-q', '--allow-empty', '-m', 'root'); git('update-ref', 'refs/remotes/origin/main', 'HEAD');
  git('switch', '-q', '-c', 'my-slice');
  for (const m of commits) git('commit', '-q', '--allow-empty', '-m', m);
  return dir;
}
const CREATE = { 'GET repos/o/r': { default_branch: 'main' }, 'POST repos/o/r/pulls': pull() };

test('pr create --fill --draft: one commit gives its subject and body; several give the branch and a list', () => {
  const one = relayGh(['pr', 'create', '--fill', '--draft'], { cwd: repo(['feat: x\n\nwhy "it" matters\n@here']), routes: CREATE });
  assert.equal(one.out, 'https://github.com/o/r/pull/7\n');
  assert.deepEqual(one.writes[0].input, { title: 'feat: x', body: 'why "it" matters\n@here', head: 'my-slice', base: 'main', draft: true });
  const two = relayGh(['pr', 'create', '--fill'], { cwd: repo(['feat: x', 'fix: y']), routes: CREATE });
  assert.deepEqual(two.writes[0].input, { title: 'my slice', body: '- feat: x\n- fix: y', head: 'my-slice', base: 'main', draft: false });
  const none = relayGh(['pr', 'create', '--fill'], { cwd: repo([]), routes: CREATE });
  assert.equal(none.code, 1);
  assert.deepEqual(none.writes, []);
});

test('a slice branch that tracks origin/main is still looked up by its own name', () => {
  const cwd = repo(['x']);
  execFileSync('git', ['config', 'branch.my-slice.merge', 'refs/heads/main'], { cwd });
  const r = relayGh(['pr', 'view', '--json', 'number'], { cwd, routes: { 'GET .*head=o%3Amy-slice.*': [pull({ head: { ref: 'my-slice', sha: SHA } })], ...PR } });
  assert.deepEqual(JSON.parse(r.out), { number: 7 });
});

test('pr edit: body from stdin, labels added and removed; a label already gone is fine', () => {
  const r = relayGh(['pr', 'edit', '7', '--body-file', '-', '--add-label', 'ready to land', '--remove-label', 'wip'], { stdin: 'new\nbody',
    routes: { ...PR, 'PATCH .*': {}, 'POST .*': [], 'DELETE .*': { fail: 'gh: Label does not exist (HTTP 404)' } } });
  assert.equal(r.code, 0);
  assert.deepEqual(r.writes.map(w => [w.call, w.input]), [
    ['PATCH repos/o/r/pulls/7', { body: 'new\nbody' }], ['POST repos/o/r/issues/7/labels', { labels: ['ready to land'] }], ['DELETE repos/o/r/issues/7/labels/wip', undefined]]);
});

test('pr ready: uses the cloud route once, and not at all when already ready', () => {
  const draft = relayGh(['pr', 'ready', '7'], { routes: { 'GET .*': pull({ draft: true }), 'POST .*': '' } });
  assert.deepEqual(draft.writes.map(w => w.call), ['POST repos/o/r/pulls/7/ccr/ready_for_review']);
  assert.deepEqual(relayGh(['pr', 'ready', '7'], { routes: PR }).writes, []);
});

test('pr update-branch returns only once the head has moved; up-to-date is a success', () => {
  const moved = pull({ head: { ref: 'slice', sha: SHA2 } });
  const r = relayGh(['pr', 'update-branch', '7'], { routes: { 'GET .*': { seq: [pull(), pull(), moved] }, 'PUT .*': {} } });
  assert.equal(r.code, 0);
  assert.equal(r.calls.filter(c => c.call.startsWith('GET')).length, 3);
  assert.equal(relayGh(['pr', 'update-branch', '7'], { routes: { ...PR, 'PUT .*': { fail: 'gh: There are no new commits on the base branch. (HTTP 422)' } } }).code, 0);
  assert.equal(relayGh(['pr', 'update-branch', '7'], { routes: { ...PR, 'PUT .*': { fail: 'gh: merge conflict (HTTP 422)' } } }).code, 1);
});

test('pr merge: pins the commit, then deletes the branch', () => {
  const r = relayGh(['pr', 'merge', '7', '--merge', '--delete-branch', '--match-head-commit', SHA], { routes: { ...PR, 'PUT .*': { merged: true, sha: SHA2 }, 'DELETE .*': '' } });
  assert.equal(r.code, 0);
  assert.deepEqual(r.writes.map(w => [w.call, w.input]), [['PUT repos/o/r/pulls/7/merge', { merge_method: 'merge', sha: SHA }], ['DELETE repos/o/r/git/refs/heads/slice', undefined]]);
});

test('pr merge: a refused merge fails and the branch survives', () => {
  const r = relayGh(['pr', 'merge', '7', '--squash', '--delete-branch', '--match-head-commit', SHA2], { routes: { ...PR, 'PUT .*': { fail: 'gh: Head branch was modified (HTTP 409)' } } });
  assert.equal(r.code, 1);
  assert.deepEqual(r.writes.map(w => w.call), ['PUT repos/o/r/pulls/7/merge']);
});

test('pr merge: a fork\'s branch is never deleted; a refused delete only warns', () => {
  const fork = pull({ head: { ref: 'main', sha: SHA, repo: { full_name: 'x/r' } } });
  const merged = { 'PUT .*': { merged: true, sha: SHA2 }, 'DELETE .*': { fail: 'nope (HTTP 403)' } };
  assert.equal(relayGh(['pr', 'merge', '7', '--merge', '-d'], { routes: { 'GET .*': fork, ...merged } }).writes.length, 1);
  const r = relayGh(['pr', 'merge', '7', '--merge', '-d'], { routes: { ...PR, ...merged } });
  assert.equal(r.code, 0);
  assert.match(r.err, /warning: merged, but the remote branch slice was not deleted/);
});

// ---------- the prompts that call it ----------

test('no command or agent calls bare `gh pr` / `gh issue`, and every `pr`/`issue` call they show parses', () => {
  const root = path.join(path.dirname(SCRIPT), '..');
  let shown = 0;
  for (const dir of ['commands', 'agents']) for (const f of fs.readdirSync(path.join(root, dir))) {
    const text = fs.readFileSync(path.join(root, dir, f), 'utf8').replace(/^allowed-tools:.*$/m, '');
    // Prose may name `gh pr` to say it is refused; a CALL has a subcommand after it.
    assert.doesNotMatch(text, /(?<![\w.-])gh (pr|issue) [a-z]/, `${dir}/${f}`);
    for (const [, kind, sub, rest] of text.matchAll(/`relay-gh\.mjs (pr|issue) ([a-z-]+)([^`]*)`/g)) {
      const args = rest.split(/ \| | 2>/)[0].replace(/"\$\([^)]*\)"/g, 'X').trim().split(/\s+/).filter(Boolean);
      if (args.at(-1) === '--json') continue; // "`pr view --json`" as a name, wrapped over a line
      assert.doesNotThrow(() => parseArgs(`${kind} ${sub}`, args), `${dir}/${f}: ${kind} ${sub}${rest}`);
      shown++;
    }
  }
  assert.ok(shown > 40, `only ${shown} calls found — has the pattern gone stale?`);
});
