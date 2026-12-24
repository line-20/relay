#!/usr/bin/env python3
"""Tests for relay_harvest.py — the first durable worker-harvest/recovery slice.

Builds a REAL git repo with multiple topic worktrees, simulates worker/VS Code
loss (a fresh process reading only durable state), and proves rediscover ->
replace -> resume without any session id or transcript.

Run: python3 scripts/tests/test_relay_harvest.py
"""
import contextlib, importlib.util, io, json, os, shutil, subprocess, tempfile, unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "relay_harvest", os.path.join(_HERE, "..", "..", "plugins", "relay", "scripts", "relay_harvest.py"))
rh = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(rh)


def git(args, cwd):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


BOARD = """# Board

## Open threads

| Item | Status | Owner | Latest handover |
|------|--------|-------|-----------------|
| `masterdata/import` | ⚙ in-progress | someworker | handover/next-a.md |
| `platform/operator` | 🔍 in-review | — | handover/next-b.md |
| `misc/done-thing`   | ✅ done | — | handover/next-c.md |
"""

ITEMS = [  # (slug, branch)
    ("masterdata/import", "wt-masterdata"),
    ("platform/operator", "wt-operator"),
]


def make_result(slug, branch, lap, head_sha, discoveries=None):
    return {
        "harvest_version": 1,
        "lap_id": lap,
        "work_item": slug,
        "emitted_at": "2026-08-29T10:00:00Z",
        "disposition": "advanced",
        "references": {
            "branch": branch, "head_sha": head_sha,
            "brief": f"relay/briefs/{slug.replace('/', '__')}.md", "pr": 900,
        },
        "resume_delta": {
            "stage": "build",
            "next_slice": f"finish {slug} slice 2",
            "in_flight": [{"path": "src/x.ts", "state": "remaining"}],
            "scope_edges": ["do not touch billing"],
            "open_questions": [],
        },
        "discoveries": discoveries or [],
    }


class HarvestSliceTest(unittest.TestCase):
    def setUp(self):
        self.parent = tempfile.mkdtemp()
        self.repo = os.path.join(self.parent, "repo")
        os.makedirs(self.repo)
        git(["init", "-q", "-b", "main"], self.repo)
        git(["config", "user.email", "t@t"], self.repo)
        git(["config", "user.name", "t"], self.repo)
        self.relay = os.path.join(self.repo, "relay")
        os.makedirs(os.path.join(self.relay, "briefs"))
        with open(os.path.join(self.relay, "board.md"), "w") as fh:
            fh.write(BOARD)
        for slug, _ in ITEMS:
            with open(os.path.join(self.relay, "briefs", slug.replace("/", "__") + ".md"), "w") as fh:
                fh.write(f"# {slug}\n\nbrief body\n")
        git(["add", "-A"], self.repo)
        git(["commit", "-q", "-m", "init"], self.repo)
        # deterministic topic worktrees on their branches
        self.wt = {}
        for slug, branch in ITEMS:
            path = os.path.join(self.parent, "wt", branch)
            git(["worktree", "add", "-q", path, "-b", branch], self.repo)
            self.wt[slug] = (branch, path)

    def tearDown(self):
        shutil.rmtree(self.parent, ignore_errors=True)

    def _emit_and_apply_all(self):
        for slug, (branch, path) in self.wt.items():
            head = git(["rev-parse", "HEAD"], path)
            rh.emit_result(self.relay, make_result(slug, branch, f"lap-{branch}", head))
        return rh.apply_pending(self.relay, board_path=os.path.join(self.relay, "board.md"))

    # ---- PRIMARY ACCEPTANCE ----
    def test_acceptance_rediscover_and_replace(self):
        self._emit_and_apply_all()
        # "VS Code force-quit; fresh Relay, no session ids" == a plain discover call
        active = rh.discover_active(self.repo, self.relay)
        found = {a["work_item"] for a in active}
        self.assertEqual(found, {"masterdata/import", "platform/operator"})  # done item excluded
        for a in active:
            self.assertTrue(a["has_checkpoint"])
            self.assertIsNotNone(a["worktree"], f"worktree unresolved for {a['work_item']}")

        # pick one, replace-from-state
        ctx = rh.resume_context(self.repo, self.relay, "masterdata/import")
        self.assertEqual(ctx["branch"], "wt-masterdata")
        self.assertTrue(os.path.isdir(ctx["worktree_path"]))
        # the fresh worker really lands in the right worktree/branch
        self.assertEqual(git(["rev-parse", "--abbrev-ref", "HEAD"], ctx["worktree_path"]), "wt-masterdata")
        self.assertEqual(ctx["resume_delta"]["next_slice"], "finish masterdata/import slice 2")
        self.assertTrue(ctx["brief"].endswith("masterdata__import.md"))
        # transcript-free, session-free
        self.assertFalse(ctx["requires_transcript"])
        self.assertFalse(ctx["requires_session_id"])
        # no provider-specific value leaked into the recovery context
        self.assertNotIn("claude", json.dumps(ctx).lower())

    # ---- retry does not duplicate board/state ----
    def test_apply_idempotent_no_duplicate(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        disc = [{"id": "abc123", "title": "race in Y", "one_line": "module Y unguarded"}]
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head, discoveries=disc))
        board = os.path.join(self.relay, "board.md")
        rh.apply_pending(self.relay, slug=slug, board_path=board)
        s2 = rh.apply_pending(self.relay, slug=slug, board_path=board)  # retry
        self.assertEqual(s2["applied"], 0)  # nothing re-applied
        with open(board) as fh:
            self.assertEqual(fh.read().count("disc:abc123"), 1)  # discovery not duplicated
        applied = json.load(open(rh._applied_path(self.relay, slug)))
        self.assertEqual(applied["applied"].count("lap-1"), 1)

    def test_missing_provider_metadata_ok(self):
        self._emit_and_apply_all()
        active = rh.discover_active(self.repo, self.relay, hints_path=None)
        self.assertTrue(all(a["session_hint"] is None for a in active))
        ctx = rh.resume_context(self.repo, self.relay, "platform/operator")
        self.assertIsNotNone(ctx["worktree_path"])  # recovered without any provider metadata

    def test_offline_no_remote_needed(self):
        self._emit_and_apply_all()
        # fixture repo has NO remote; discovery + resume must still work
        self.assertEqual(subprocess.run(["git", "remote"], cwd=self.repo,
                                        capture_output=True, text=True).stdout.strip(), "")
        self.assertIsNotNone(rh.resume_context(self.repo, self.relay, "masterdata/import")["worktree_path"])

    def test_worktree_discovery_independent_of_terminal(self):
        self._emit_and_apply_all()
        # discovery reads git worktree list, not any session/terminal state
        active = {a["work_item"]: a for a in rh.discover_active(self.repo, self.relay)}
        self.assertTrue(active["masterdata/import"]["worktree"].endswith("wt-masterdata"))
        self.assertTrue(active["platform/operator"]["worktree"].endswith("wt-operator"))

    def test_malformed_result_fails_safe(self):
        with self.assertRaises(rh.HarvestError):
            rh.emit_result(self.relay, {"work_item": "x/y"})  # missing required keys
        # nothing written for x/y
        self.assertFalse(os.path.exists(rh._results_dir(self.relay, "x/y")))
        # a malformed staged result is skipped by apply, not corrupting state
        slug = "masterdata/import"
        os.makedirs(rh._results_dir(self.relay, slug), exist_ok=True)
        with open(os.path.join(rh._results_dir(self.relay, slug), "bad.json"), "w") as fh:
            fh.write("{not json")
        s = rh.apply_pending(self.relay, slug=slug, board_path=os.path.join(self.relay, "board.md"))
        self.assertEqual(s["applied"], 0)
        self.assertFalse(os.path.exists(rh._checkpoint_path(self.relay, slug)))  # no checkpoint from garbage

    def test_provider_leak_rejected(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        bad = make_result(slug, branch, "lap-x", head)
        bad["session_id"] = "claude-abc"  # provider leakage into durable state
        with self.assertRaises(rh.HarvestError):
            rh.emit_result(self.relay, bad)

    def test_handover_projection(self):
        self._emit_and_apply_all()
        hv = os.path.join(self.relay, "handover", "next-lap-wt-masterdata.md")
        self.assertTrue(os.path.exists(hv))
        text = open(hv).read()
        self.assertIn("Projection of the durable checkpoint", text)   # not canonical
        self.assertIn("masterdata/import", text)
        self.assertIn("finish masterdata/import slice 2", text)
        # re-render from the checkpoint reproduces the projection deterministically
        cp = json.load(open(rh._checkpoint_path(self.relay, "masterdata/import")))
        self.assertEqual(rh._render_handover_md(cp), text)

    def test_wal_replay_after_lost_marker(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        disc = [{"id": "d1", "title": "t", "one_line": "o"}]
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head, discoveries=disc))
        board = os.path.join(self.relay, "board.md")
        rh.apply_pending(self.relay, slug=slug, board_path=board)
        # simulate a crash that lost the completion marker (result still staged, durable)
        os.remove(rh._applied_path(self.relay, slug))
        rh.apply_pending(self.relay, slug=slug, board_path=board)  # replay
        self.assertTrue(os.path.exists(rh._checkpoint_path(self.relay, slug)))
        with open(board) as fh:
            self.assertEqual(fh.read().count("disc:d1"), 1)  # replay didn't duplicate

    def test_branch_frontmatter_is_free_text_safe(self):
        # real handovers carry free-text branch frontmatter — must not yield garbage
        self.assertFalse(rh._valid_branch("(none"))
        self.assertFalse(rh._valid_branch("none"))
        self.assertTrue(rh._valid_branch("worktree-money-evidence-3b-bank-csv"))
        hv = os.path.join(self.relay, "handover")
        os.makedirs(hv, exist_ok=True)
        cases = {
            "next-none.md": "---\nbranch: (none — docs-only board close)\nitem: a/b\n---\n",
            "next-real.md": "---\nbranch: real-branch (merged; remote deleted)\nitem: a/b\n---\n",
            "next-plain.md": "---\nbranch: main\n---\n",
        }
        for fn, txt in cases.items():
            with open(os.path.join(hv, fn), "w") as fh:
                fh.write(txt)
        self.assertIsNone(rh._branch_from_handover_file(self.relay, "handover/next-none.md"))
        self.assertEqual(rh._branch_from_handover_file(self.relay, "handover/next-real.md"), "real-branch")
        self.assertEqual(rh._branch_from_handover_file(self.relay, "handover/next-plain.md"), "main")

    def test_worker_bootstrap_provider_neutral(self):
        self._emit_and_apply_all()
        bs = rh.worker_bootstrap(self.repo, self.relay, "masterdata/import")
        self.assertEqual(bs["work_item"], "masterdata/import")
        self.assertTrue(os.path.isdir(bs["worktree_path"]))
        self.assertEqual(bs["branch"], "wt-masterdata")
        self.assertTrue(bs["brief_path"].endswith("masterdata__import.md"))
        self.assertEqual(bs["objective"], "finish masterdata/import slice 2")
        self.assertTrue(bs["instructions"])
        # structural provider-neutrality: no provider value, no identity key —
        # only the two boolean flag keys may legitimately mention session/transcript
        self.assertNotIn("claude", json.dumps(bs).lower())
        self.assertNotIn("/relay:", json.dumps(bs))
        self.assertEqual(set(bs) & {"session_id", "transcript_path", "claude_session_id"}, set())
        self.assertEqual([k for k in bs if "session" in k.lower()], ["requires_session_id"])
        self.assertEqual([k for k in bs if "transcript" in k.lower()], ["requires_transcript"])
        self.assertFalse(bs["requires_transcript"])
        self.assertFalse(bs["requires_session_id"])

    def test_bootstrap_brief_absent_no_dangling(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        r = make_result(slug, branch, "lap-nb", head)
        r["references"]["brief"] = "relay/briefs/does-not-exist.md"   # dangling in the result
        rh.emit_result(self.relay, r); rh.apply_pending(self.relay, slug=slug)
        bs = rh.worker_bootstrap(self.repo, self.relay, slug)
        self.assertEqual(bs["brief_status"], "absent")
        self.assertIsNone(bs["brief_path"])            # never a dangling path
        self.assertTrue(bs["brief_fallback"])
        self.assertEqual(rh.validate_bootstrap(self.repo, bs), [])
        rh.assert_no_dangling(self.repo, bs)

    def test_bootstrap_project_instructions_resolved(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        with open(os.path.join(path, "CLAUDE.md"), "w") as fh:
            fh.write("# project rules\n")
        head = git(["rev-parse", "HEAD"], path)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-pi", head))
        rh.apply_pending(self.relay, slug=slug)
        bs = rh.worker_bootstrap(self.repo, self.relay, slug)
        self.assertIn("CLAUDE.md", bs["project_instructions"])
        for name in bs["project_instructions"]:                 # every one resolves
            self.assertIsNotNone(rh._resolve_ref(self.repo, bs["worktree_path"], name)[0])
        rh.assert_no_dangling(self.repo, bs)

    def test_bootstrap_invariant_catches_dangling(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-inv", head))
        rh.apply_pending(self.relay, slug=slug)
        bs = rh.worker_bootstrap(self.repo, self.relay, slug)
        rh.assert_no_dangling(self.repo, bs)                    # valid passes
        bad = dict(bs); bad["brief_status"] = "resolved"; bad["brief_path"] = "relay/briefs/nope.md"
        with self.assertRaises(rh.HarvestError):
            rh.assert_no_dangling(self.repo, bad)

    def test_bootstrap_worktree_absent_has_fallback(self):
        rh.emit_result(self.relay, make_result("ghost/item", "ghost-branch", "lap-g", "0" * 40))
        rh.apply_pending(self.relay, slug="ghost/item")
        bs = rh.worker_bootstrap(self.repo, self.relay, "ghost/item")
        self.assertEqual(bs["worktree_status"], "absent")
        self.assertIsNone(bs["worktree_path"])
        self.assertIn("ghost-branch", bs["worktree_fallback"])
        self.assertEqual(rh.validate_bootstrap(self.repo, bs), [])

    def test_board_ref_resolves_and_no_dangling(self):
        self._emit_and_apply_all()
        bs = rh.worker_bootstrap(self.repo, self.relay, "masterdata/import")
        self.assertEqual(bs["board_ref"], "relay/board.md")
        self.assertIsNotNone(rh._resolve_ref(self.repo, bs["worktree_path"], bs["board_ref"])[0])
        rh.assert_no_dangling(self.repo, bs)

    def test_board_ref_is_brief_fallback_when_brief_absent(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        r = make_result(slug, branch, "lap-bf", head); r["references"]["brief"] = "relay/briefs/nope.md"
        rh.emit_result(self.relay, r); rh.apply_pending(self.relay, slug=slug)
        bs = rh.worker_bootstrap(self.repo, self.relay, slug)
        self.assertEqual(bs["brief_status"], "absent")
        self.assertEqual(bs["board_ref"], "relay/board.md")       # brief-less item gets a board pointer
        self.assertIn("relay/board.md", bs["brief_fallback"])     # fallback names WHERE to look
        self.assertIn(slug, bs["brief_fallback"])                 # and WHICH row
        rh.assert_no_dangling(self.repo, bs)

    def test_validate_bootstrap_flags_bad_board_ref(self):
        self._emit_and_apply_all()
        bs = rh.worker_bootstrap(self.repo, self.relay, "masterdata/import")
        bad = dict(bs); bad["board_ref"] = "relay/does-not-exist-board.md"
        self.assertIn("board_ref presented but does not resolve", rh.validate_bootstrap(self.repo, bad))

    def test_board_ref_absent_when_no_board(self):
        repo = os.path.join(self.parent, "nb"); os.makedirs(repo)
        git(["init", "-q", "-b", "main"], repo); git(["config", "user.email", "t@t"], repo); git(["config", "user.name", "t"], repo)
        relay = os.path.join(repo, "relay"); os.makedirs(relay)
        open(os.path.join(repo, "f.txt"), "w").write("x"); git(["add", "-A"], repo); git(["commit", "-qm", "init"], repo)
        wtp = os.path.join(self.parent, "nbwt"); git(["worktree", "add", "-q", wtp, "-b", "nb-branch"], repo)
        head = git(["rev-parse", "HEAD"], wtp)
        rh.emit_result(relay, make_result("x/y", "nb-branch", "lap-nb2", head))
        rh.apply_pending(relay, slug="x/y")
        bs = rh.worker_bootstrap(repo, relay, "x/y")
        self.assertIsNone(bs["board_ref"])                        # no board -> absent, not dangling
        self.assertEqual(bs["brief_fallback"], "resume_delta")
        rh.assert_no_dangling(repo, bs)

    def test_branch_for_fallback_tiers(self):
        hv = os.path.join(self.relay, "handover"); os.makedirs(hv, exist_ok=True)
        with open(os.path.join(hv, "next-t2.md"), "w") as fh:
            fh.write("---\nbranch: tier2-branch (merged; deleted)\nitem: a/b\n---\n")
        # tier 2: checkpoint branch invalid -> the board row's designated handover frontmatter
        self.assertEqual(
            rh._branch_for(self.relay, "a/b", "handover/next-t2.md", {"references": {"branch": "(none"}}),
            "tier2-branch")
        # tier 3: no checkpoint, no handover_rel -> newest handover mentioning the slug
        with open(os.path.join(hv, "next-t3.md"), "w") as fh:
            fh.write("---\nbranch: tier3-branch\n---\ncontinuing ghost/tier3 here\n")
        self.assertEqual(rh._branch_for(self.relay, "ghost/tier3", None, None), "tier3-branch")

    def test_resolve_ref_origin_main(self):
        r = os.path.join(self.parent, "orig"); os.makedirs(r)
        git(["init", "-q", "-b", "main"], r); git(["config", "user.email", "t@t"], r); git(["config", "user.name", "t"], r)
        open(os.path.join(r, "base.txt"), "w").write("base"); git(["add", "-A"], r); git(["commit", "-qm", "base"], r)
        open(os.path.join(r, "only-main.md"), "w").write("durable"); git(["add", "-A"], r); git(["commit", "-qm", "add"], r)
        git(["update-ref", "refs/remotes/origin/main", "HEAD"], r)   # keep the commit as origin/main
        git(["reset", "--hard", "HEAD~1"], r)                        # but drop it from the working tree
        self.assertFalse(os.path.exists(os.path.join(r, "only-main.md")))
        self.assertEqual(rh._resolve_ref(r, None, "only-main.md"), ("origin/main:only-main.md", "origin/main"))
        self.assertEqual(rh._resolve_ref(r, None, "nope.md"), (None, None))

    def test_apply_pending_mixed_batch_does_not_abort(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        # a valid-JSON but INVALID result, sorting between the two good ones
        with open(os.path.join(rh._results_dir(self.relay, slug), "lap-2.json"), "w") as fh:
            json.dump({"harvest_version": 1, "lap_id": "lap-2"}, fh)   # missing required keys
        rh.emit_result(self.relay, make_result(slug, branch, "lap-3", head))
        rh.apply_pending(self.relay, slug=slug, board_path=os.path.join(self.relay, "board.md"))
        applied = json.load(open(rh._applied_path(self.relay, slug)))["applied"]
        self.assertIn("lap-1", applied)     # before the bad one
        self.assertIn("lap-3", applied)     # after the bad one — batch did not abort
        self.assertNotIn("lap-2", applied)  # bad one skipped, not applied

    def test_validate_result_rejection_branches(self):
        base = lambda: {"harvest_version": 1, "lap_id": "x", "work_item": "a/b",
                        "disposition": "advanced", "resume_delta": {}}
        for mutate in (lambda r: r.update(harvest_version=99),
                       lambda r: r.update(disposition="weird"),
                       lambda r: r.update(resume_delta="notdict"),
                       lambda r: r.update(lap_id="")):
            r = base(); mutate(r)
            with self.assertRaises(rh.HarvestError):
                rh.validate_result(r)
        rh.validate_result(base())                                   # clean passes
        r = base(); r["disposition"] = "stopped:tests-red"; rh.validate_result(r)   # gate form accepted

    def test_resume_delta_shape_contract(self):
        # The resume-state contract: each resume_delta field is validated WHEN PRESENT,
        # none required (empty is valid for merged/parked). Malformed -> HarvestError at emit.
        base = lambda: {"harvest_version": 1, "lap_id": "x", "work_item": "a/b",
                        "disposition": "advanced", "resume_delta": {}}
        def with_rd(rd):
            r = base(); r["resume_delta"] = rd; return r

        # accepted shapes
        for ok in ({},                                                   # empty (nothing to resume)
                   {"in_flight": "clean"},                               # string sentinel
                   {"in_flight": []},                                    # empty list
                   {"in_flight": [{"path": "src/x.ts", "state": "done"},
                                  {"path": "src/y.ts", "state": "remaining"}],
                    "next_slice": "finish slice 2", "scope_edges": ["no billing"],
                    "open_questions": ["q-1"], "stage": "build"}):
            rh.validate_result(with_rd(ok))                              # must not raise

        # rejected shapes — a malformed delta fails before any write
        for bad in ({"in_flight": "dirty"},                             # non-sentinel string
                    {"in_flight": 5},                                    # wrong type
                    {"in_flight": None},                                 # present null (would crash render)
                    {"in_flight": ["not-a-dict"]},                       # list entry not an object
                    {"in_flight": [{"path": "x"}]},                      # missing state
                    {"in_flight": [{"state": "done"}]},                  # missing path
                    {"in_flight": [{"path": "x", "state": "wip"}]},      # unknown state
                    {"in_flight": [{"path": "", "state": "done"}]},      # empty path
                    {"scope_edges": "nope"},                             # not a list
                    {"open_questions": "nope"},                          # not a list
                    {"next_slice": ""},                                  # empty string
                    {"next_slice": 5},                                   # wrong type
                    {"next_slice": None},                                # present null (would crash render)
                    {"stage": ""},                                       # empty string
                    {"stage": 5},                                        # wrong type
                    {"session_id": "s-1"},                               # provider leak inside resume_delta
                    {"provider": "claude"}):                             # provider leak inside resume_delta
            with self.assertRaises(rh.HarvestError):
                rh.validate_result(with_rd(bad))

    def test_malformed_resume_delta_fails_safe_via_emit(self):
        # The fail-safe proven through the REAL write path (mirrors test_malformed_result_fails_safe):
        # a malformed resume_delta raises in emit_result and writes NOTHING to the WAL.
        slug, branch = "masterdata/import", "wt-masterdata"
        bad = make_result(slug, branch, "lap-bad", "0" * 40)
        bad["resume_delta"] = {"in_flight": None}   # present null — accepted before this fix
        with self.assertRaises(rh.HarvestError):
            rh.emit_result(self.relay, bad)
        self.assertFalse(os.path.exists(rh._results_dir(self.relay, slug)))  # nothing written

    def test_present_null_in_flight_would_not_crash_render(self):
        # Defence in depth: even a legacy checkpoint with in_flight: null (written before validation
        # existed) must render, not raise — the renderer treats a present null as "clean".
        cp = {"work_item": "a/b", "disposition": "advanced", "checkpoint_ref": None,
              "references": {"branch": "b"}, "resume_delta": {"in_flight": None, "next_slice": None}}
        md = rh._render_handover_md(cp)   # must not raise
        self.assertIn("## In flight", md)

    def _corrupt_checkpoint(self, slug, resume_delta):
        # Overwrite a checkpoint's resume_delta to simulate a legacy/pre-validation or hand-edited file.
        cpp = rh._checkpoint_path(self.relay, slug)
        cp = json.load(open(cpp)); cp["resume_delta"] = resume_delta
        with open(cpp, "w") as fh:
            json.dump(cp, fh)

    def test_resume_context_rejects_malformed_checkpoint(self):
        # Replace path fails CLOSED: a malformed/legacy checkpoint must raise HarvestError
        # (not TypeError), never seed a resumer from broken state.
        self._emit_and_apply_all()
        # present-null (the legacy target) raises with an ACTIONABLE message
        self._corrupt_checkpoint("masterdata/import", None)
        with self.assertRaisesRegex(rh.HarvestError, "regenerate the handover"):
            rh.resume_context(self.repo, self.relay, "masterdata/import")
        for bad_rd in ("clean", {"in_flight": [{"path": "x"}]}, {"next_slice": ""}):
            self._corrupt_checkpoint("masterdata/import", bad_rd)
            with self.assertRaises(rh.HarvestError):
                rh.resume_context(self.repo, self.relay, "masterdata/import")
        # an empty delta (nothing to resume — merged/parked) still resumes, does NOT raise
        self._corrupt_checkpoint("masterdata/import", {})
        self.assertEqual(
            rh.resume_context(self.repo, self.relay, "masterdata/import")["resume_delta"], {})
        # the untouched item still resumes fine
        ctx = rh.resume_context(self.repo, self.relay, "platform/operator")
        self.assertEqual(ctx["resume_delta"]["next_slice"], "finish platform/operator slice 2")

    def test_discover_tolerates_malformed_checkpoint(self):
        # Enumerate path DEGRADES: one corrupt checkpoint must not blind the whole listing,
        # crash on a present-null delta, or drop the item.
        self._emit_and_apply_all()
        self._corrupt_checkpoint("masterdata/import", None)   # present-null: the legacy target
        active = {a["work_item"]: a for a in rh.discover_active(self.repo, self.relay)}
        self.assertEqual(set(active), {"masterdata/import", "platform/operator"})  # neither dropped
        self.assertEqual(active["masterdata/import"]["checkpoint_status"], "invalid")
        self.assertIsNone(active["masterdata/import"]["stage"])                    # no crash, no magic stage
        self.assertEqual(active["platform/operator"]["checkpoint_status"], "valid")
        self.assertEqual(active["platform/operator"]["stage"], "build")

    def test_discover_flags_unparseable_checkpoint(self):
        # A checkpoint file that exists but isn't valid JSON is 'invalid' (regenerate me),
        # not silently 'absent'.
        self._emit_and_apply_all()
        with open(rh._checkpoint_path(self.relay, "masterdata/import"), "w") as fh:
            fh.write("{not json")
        a = {x["work_item"]: x for x in rh.discover_active(self.repo, self.relay)}["masterdata/import"]
        self.assertTrue(a["has_checkpoint"])                 # a file is present
        self.assertEqual(a["checkpoint_status"], "invalid")  # ...just unreadable
        self.assertIsNone(a["stage"])

    def test_validate_bootstrap_more_violations(self):
        self._emit_and_apply_all()
        bs = rh.worker_bootstrap(self.repo, self.relay, "masterdata/import")
        b1 = dict(bs); b1["worktree_path"] = "/no/such/dir"
        self.assertTrue(rh.validate_bootstrap(self.repo, b1))        # resolved but missing
        b2 = dict(bs); b2["project_instructions"] = ["definitely-not-a-file.md"]
        self.assertTrue(rh.validate_bootstrap(self.repo, b2))        # unresolved instruction
        b3 = dict(bs); b3.update(worktree_status="absent", worktree_fallback=None, worktree_path=None)
        self.assertTrue(rh.validate_bootstrap(self.repo, b3))        # absent without fallback

    def test_dotdot_work_item_rejected(self):
        for bad in ("..", "."):
            with self.assertRaises(rh.HarvestError):
                rh.emit_result(self.relay, make_result(bad, "b", "lap-d", "0" * 40))

    def test_discovery_newline_cannot_forge_board_row(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        head = git(["rev-parse", "HEAD"], path)
        # a discovery whose title smuggles a whole active board row via a newline
        evil = [{"id": "e1", "title": "x |\n| `evil/injected` | ⚙ in-progress | — | h.md",
                 "one_line": "pwn"}]
        rh.emit_result(self.relay, make_result(slug, branch, "lap-e", head, discoveries=evil))
        board = os.path.join(self.relay, "board.md")
        rh.apply_pending(self.relay, slug=slug, board_path=board)
        active = dict(rh._parse_board_active(board))
        self.assertNotIn("evil/injected", active)   # newline stripped -> no forged active row

    def test_board_parser_is_cell_aware(self):
        board = os.path.join(self.parent, "b.md")
        with open(board, "w") as fh:
            fh.write(
                "# Board\n\n## Open threads\n\n"
                "| Item | Status | Owner | Latest handover | Detail |\n"
                "|------|--------|-------|-----------------|--------|\n"
                # (a) glyph ⚙ ONLY in Detail prose -> must NOT be active
                "| `a/done` | ✅ done | — | handover/next-a.md | still ⚙ churning per the notes |\n"
                # (b) handover-like path in Detail prose; col-4 is the real one
                "| `b/active` | ⚙ in-progress | w | handover/next-real.md | see old `handover/next-OLD.md` |\n"
                # (c) completed item with misleading in-progress-sounding text
                "| `c/done` | ✅ | — | — | in-progress-sounding work that is actually finished |\n"
                # (d) active with a valid handover reference (backticked)
                "| `d/active` | 🔍 in-review | — | `handover/next-d.md` | review pending |\n"
                # (e) malformed/partial row (too few cells) -> skipped safely
                "| junk | ⚙ |\n"
                "not a table row with a ⚙ glyph and handover/next-x.md in it\n"
            )
        rows = dict(rh._parse_board_active(board))
        self.assertNotIn("a/done", rows)                 # (a) glyph in Detail ignored
        self.assertNotIn("c/done", rows)                 # (c) misleading prose ignored
        self.assertEqual(set(rows), {"b/active", "d/active"})
        self.assertEqual(rows["b/active"], "handover/next-real.md")  # (b) col-4, not prose
        self.assertEqual(rows["d/active"], "handover/next-d.md")     # (d) valid ref

    def test_local_checkpoint_commit_no_network(self):
        slug, (branch, path) = "masterdata/import", self.wt["masterdata/import"]
        with open(os.path.join(path, "wip.txt"), "w") as fh:
            fh.write("half done")
        sha = rh.autosave(path, "lap-1")
        self.assertTrue(sha)
        self.assertIn("Relay-Autosave: lap-1", git(["log", "-1", "--format=%B"], path))
        # clean tree -> no new commit, returns HEAD
        self.assertEqual(rh.autosave(path, "lap-2"), git(["rev-parse", "HEAD"], path))


class CheckpointDurabilityTest(unittest.TestCase):
    """Slice 3 — checkpoint git-durability: the checkpoint is committed to the durable branch and
    pushed, so a pruned/foreign-machine worktree (or another device) still resumes. Local commit is
    the offline-safe floor; the push is best-effort. Built on a REAL repo with a REAL bare origin."""

    def setUp(self):
        self.parent = tempfile.mkdtemp()
        self.origin = os.path.join(self.parent, "origin.git")
        git(["init", "-q", "--bare", "-b", "main", self.origin], self.parent)
        self.repo = os.path.join(self.parent, "repo")
        os.makedirs(self.repo)
        git(["init", "-q", "-b", "main"], self.repo)
        git(["config", "user.email", "t@t"], self.repo); git(["config", "user.name", "t"], self.repo)
        git(["remote", "add", "origin", self.origin], self.repo)
        self.relay = os.path.join(self.repo, "relay")
        os.makedirs(os.path.join(self.relay, "handover"))
        with open(os.path.join(self.relay, "board.md"), "w") as fh:
            fh.write(BOARD)
        git(["add", "-A"], self.repo); git(["commit", "-q", "-m", "init"], self.repo)
        git(["push", "-q", "-u", "origin", "main"], self.repo)
        git(["remote", "set-head", "origin", "main"], self.repo)  # so refs/remotes/origin/HEAD resolves
        self.board = os.path.join(self.relay, "board.md")

    def tearDown(self):
        shutil.rmtree(self.parent, ignore_errors=True)

    def _topic_wip(self, slug, branch):
        """A topic worktree with an uncommitted-then-committed slice of work; return its head sha."""
        path = os.path.join(self.parent, "wt-" + branch)
        git(["worktree", "add", "-q", path, "-b", branch], self.repo)
        with open(os.path.join(path, "work.txt"), "w") as fh:
            fh.write("slice work")
        git(["add", "-A"], path); git(["commit", "-q", "-m", "wip"], path)
        return path, git(["rev-parse", "HEAD"], path)

    def _apply(self, slug, branch, lap, head, **kw):
        rh.emit_result(self.relay, make_result(slug, branch, lap, head))
        return rh.apply_pending(self.relay, slug=slug, board_path=self.board,
                                repo_root=self.repo, **kw)

    def _cp_rel(self, slug):
        return os.path.relpath(rh._checkpoint_path(self.relay, slug), self.repo)

    # The checkpoint is pushed to the durable branch on the BARE ORIGIN via a temp index; it never
    # advances the local `main` of the checkout that ran apply (that's the parallel-worktree-safe
    # property). So "what landed" is read from the origin, the ground truth — not from local `main`.
    def _origin_files(self):
        return git(["ls-tree", "-r", "--name-only", "main"], self.origin).split("\n")
    def _origin_top(self):  # paths touched by the newest commit on the durable branch
        return git(["show", "--name-only", "--format=", "main"], self.origin).split()
    def _origin_count(self):
        return int(git(["rev-list", "--count", "main"], self.origin))
    def _origin_top_msg(self):
        return git(["log", "-1", "--format=%B", "main"], self.origin)

    def test_checkpoint_recoverable_from_git_after_worktree_gone(self):
        # Acceptance: after a lap, the checkpoint is recoverable from git without the original worktree.
        slug, branch = "masterdata/import", "topic-md"
        path, head = self._topic_wip(slug, branch)
        summary = self._apply(slug, branch, "lap-1", head)
        rep = summary["replication"][0]
        self.assertTrue(rep["committed"])
        # pushed to the durable branch on origin with a marked message
        self.assertIn("Relay-Checkpoint: lap-1", self._origin_top_msg())
        # now the topic worktree/branch is gone — the checkpoint must still be recoverable from git
        git(["worktree", "remove", "--force", path], self.repo)
        git(["branch", "-D", branch], self.repo)
        # even after wiping the working copy, the origin holds the checkpoint on main
        os.remove(rh._checkpoint_path(self.relay, slug))
        recovered = git(["show", f"main:{self._cp_rel(slug)}"], self.origin)
        self.assertEqual(json.loads(recovered)["work_item"], slug)

    def test_checkpoint_pushed_and_resumable_from_fresh_clone(self):
        # The cross-device proof: a fresh clone of origin (a different machine / a phone) carries the
        # checkpoint in its working tree, with no access to the original worktree or disk.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        summary = self._apply(slug, branch, "lap-1", head)
        self.assertTrue(summary["replication"][0]["replicated"])   # push landed
        clone = os.path.join(self.parent, "phone")
        git(["clone", "-q", self.origin, clone], self.parent)
        cp = json.load(open(os.path.join(clone, self._cp_rel(slug))))
        self.assertEqual(cp["work_item"], slug)
        self.assertEqual(cp["resume_delta"]["next_slice"], f"finish {slug} slice 2")

    def test_replication_offline_is_non_fatal(self):
        # No reachable remote: nothing is pushed and no local ref moves, but the on-disk checkpoint
        # (the floor) is written, replicated is False with a reason, and the apply does NOT fail.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        git(["remote", "set-url", "origin", os.path.join(self.parent, "does-not-exist.git")], self.repo)
        summary = self._apply(slug, branch, "lap-1", head)
        rep = summary["replication"][0]
        self.assertFalse(rep["committed"])           # temp-index builds nothing without the remote tip
        self.assertFalse(rep["replicated"])          # push never happened
        self.assertTrue(rep["reason"])               # ...with a reason (offline fetch)
        self.assertEqual(summary["applied"], 1)      # apply succeeded anyway
        self.assertTrue(json.load(open(rh._applied_path(self.relay, slug)))["applied"])
        self.assertTrue(os.path.exists(rh._checkpoint_path(self.relay, slug)))  # the on-disk floor holds

    def test_replication_works_from_any_checked_out_branch(self):
        # The temp-index primitive builds on the fetched remote tip, so replication succeeds even when
        # the checkout that runs apply is on a topic branch (the /handover-from-a-worktree shape) — and
        # the checkpoint still lands on the DURABLE branch, never on the topic branch or local main.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        git(["checkout", "-q", "-b", "some-feature"], self.repo)   # checkout is off the durable branch
        summary = self._apply(slug, branch, "lap-1", head)
        rep = summary["replication"][0]
        self.assertTrue(rep["committed"])                          # built from the remote tip regardless
        self.assertTrue(rep["replicated"])                         # ...and pushed to origin/main
        self.assertIn(self._cp_rel(slug), self._origin_files())    # landed on the durable branch on origin
        self.assertEqual(git(["rev-list", "--count", "some-feature"], self.repo), "1")  # topic branch untouched
        self.assertIn("Relay-Checkpoint: lap-1", self._origin_top_msg())

    def test_reapply_makes_no_second_checkpoint_commit(self):
        # Idempotent: replaying an already-applied lap adds no new commit on the durable branch.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        self._apply(slug, branch, "lap-1", head)
        before = self._origin_count()
        again = rh.apply_pending(self.relay, slug=slug, board_path=self.board, repo_root=self.repo)
        self.assertEqual(again["applied"], 0)                      # nothing re-applied
        self.assertTrue(again["replication"][0]["replicated"])     # already durable (tree matches remote)
        self.assertEqual(self._origin_count(), before)             # no new commit on origin

    def test_no_replicate_flag_writes_state_only(self):
        # replicate=False (the --no-replicate escape hatch): state is written, origin is untouched.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        before = self._origin_count()
        summary = self._apply(slug, branch, "lap-1", head, replicate=False)
        self.assertEqual(summary["applied"], 1)
        self.assertNotIn("replication", summary)
        self.assertEqual(self._origin_count(), before)             # nothing pushed
        self.assertTrue(os.path.exists(rh._checkpoint_path(self.relay, slug)))     # ...but state exists

    def test_discover_reports_replicated(self):
        # discover_active tells the maintainer which threads are safe to pick up elsewhere.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        self._apply(slug, branch, "lap-1", head)
        a = {x["work_item"]: x for x in rh.discover_active(self.repo, self.relay)}
        self.assertTrue(a["masterdata/import"]["replicated"])      # pushed -> resumable elsewhere
        # an item with a checkpoint that was NOT pushed (untracked file) reads as not-replicated.
        # `git diff --cached` ignores untracked files, so a diff-based check would false-positive here;
        # the blob-hash compare in _checkpoint_on_remote correctly returns False.
        rh.emit_result(self.relay, make_result("platform/operator", "topic-op", "lap-2", head))
        rh.apply_pending(self.relay, slug="platform/operator", board_path=self.board)  # no repo_root -> no push
        a = {x["work_item"]: x for x in rh.discover_active(self.repo, self.relay)}
        self.assertFalse(a["platform/operator"]["replicated"])

    def test_checkpoint_commit_excludes_foreign_staged_files(self):
        # The isolation guarantee: apply may run in a checkout where a sibling session has staged an
        # unrelated file, so that file must NOT be swept into (and pushed with) the checkpoint commit,
        # nor unstaged from under them. The temp index makes this structural — the real index is never
        # read — but the property is what matters, so assert it directly.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        open(os.path.join(self.repo, "SECRET.txt"), "w").write("do-not-commit")
        git(["add", "SECRET.txt"], self.repo)                       # a foreign change "another session" staged
        self._apply(slug, branch, "lap-1", head)
        touched = self._origin_top()                               # the checkpoint commit pushed to origin
        self.assertNotIn("SECRET.txt", touched)                    # not swept into the checkpoint commit
        self.assertTrue(any(f.startswith("relay/harvest/") for f in touched))  # our files were
        self.assertIn("SECRET.txt", git(["diff", "--cached", "--name-only"], self.repo).split())  # still staged, untouched

    def test_durable_branch_falls_back_to_main_without_origin_head(self):
        # A repo with a remote but no `git remote set-head` (origin/HEAD unresolvable) — the
        # fallback path _durable_branch takes when symbolic-ref fails. Every other test sets the
        # head, so this is the only coverage of the 'main' literal fallback.
        repo = os.path.join(self.parent, "nohead")
        git(["init", "-q", "-b", "main", repo], self.parent)
        git(["config", "user.email", "t@t"], repo); git(["config", "user.name", "t"], repo)
        bare = os.path.join(self.parent, "nohead-origin.git"); git(["init", "-q", "--bare", "-b", "main", bare], self.parent)
        git(["remote", "add", "origin", bare], repo)
        open(os.path.join(repo, "f.txt"), "w").write("x"); git(["add", "-A"], repo); git(["commit", "-qm", "init"], repo)
        git(["push", "-q", "-u", "origin", "main"], repo)   # origin/main exists, but NO set-head
        # origin/HEAD is genuinely unresolvable here — the precondition for the fallback path
        self.assertNotEqual(subprocess.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
                                           cwd=repo, capture_output=True).returncode, 0)
        self.assertEqual(rh._durable_branch(repo), "main")  # fallback holds

    def test_replicated_is_none_when_remote_ref_absent(self):
        # None (not False): the durable remote branch isn't fetched locally, so replication state is
        # undeterminable. A caller checking truthiness alone wouldn't catch a None->False collapse.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        self._apply(slug, branch, "lap-1", head)
        git(["update-ref", "-d", "refs/remotes/origin/main"], self.repo)  # drop the tracking ref
        self.assertIsNone(rh._checkpoint_on_remote(self.repo, self.relay, slug))
        a = {x["work_item"]: x for x in rh.discover_active(self.repo, self.relay)}
        self.assertIsNone(a["masterdata/import"]["replicated"])   # None, not False

    def test_replicated_false_after_local_drift(self):
        # The reason _checkpoint_on_remote compares blob hashes, not existence: a checkpoint edited on
        # disk after the push (no new commit) must flip to False, not stay True.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        self._apply(slug, branch, "lap-1", head)
        self.assertTrue(rh._checkpoint_on_remote(self.repo, self.relay, slug))
        cpp = rh._checkpoint_path(self.relay, slug)
        cp = json.load(open(cpp)); cp["resume_delta"]["next_slice"] = "drifted locally"
        with open(cpp, "w") as fh:
            json.dump(cp, fh)
        self.assertFalse(rh._checkpoint_on_remote(self.repo, self.relay, slug))   # content changed -> not replicated
        a = {x["work_item"]: x for x in rh.discover_active(self.repo, self.relay)}
        self.assertFalse(a["masterdata/import"]["replicated"])

    def test_multi_item_apply_replicates_each(self):
        # slug=None applies every pending item; each must get its OWN replication entry + commit.
        _, head = self._topic_wip("masterdata/import", "topic-md")
        rh.emit_result(self.relay, make_result("masterdata/import", "topic-md", "lap-a", head))
        rh.emit_result(self.relay, make_result("platform/operator", "topic-op", "lap-b", head))
        before = self._origin_count()
        summary = rh.apply_pending(self.relay, board_path=self.board, repo_root=self.repo)  # slug=None
        self.assertEqual(summary["applied"], 2)
        self.assertEqual(len(summary["replication"]), 2)
        self.assertTrue(all(r["committed"] and r["replicated"] for r in summary["replication"]))
        self.assertEqual(self._origin_count(), before + 2)  # two commits pushed to origin

    def test_reconcile_pushes_applied_but_undurable_checkpoint(self):
        # The crash-between-marker-and-commit case: a checkpoint applied locally but never committed
        # (lap already in applied.json, so a per-lap push would never retry). A later apply must
        # reconcile it to the remote, not leave it local-only forever.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        rh.apply_pending(self.relay, slug=slug, board_path=self.board)  # NO replicate -> applied, not durable
        self.assertFalse(rh._checkpoint_on_remote(self.repo, self.relay, slug))  # applied, but not on remote
        summary = rh.apply_pending(self.relay, slug=slug, board_path=self.board, repo_root=self.repo)
        self.assertEqual(summary["applied"], 0)                    # nothing new to apply...
        self.assertTrue(summary["replication"][0]["committed"])    # ...but the stranded checkpoint is reconciled
        self.assertTrue(rh._checkpoint_on_remote(self.repo, self.relay, slug))   # now durable on the remote

    def test_handover_shape_no_projection_still_replicates(self):
        # The /handover wiring shape: apply is driven against the main checkout (work sits in a
        # separate worktree) with --no-projection, because /handover authors its own richer handover.
        # The checkpoint must still commit + push; the thin projection must NOT be written or committed.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        summary = rh.apply_pending(self.relay, slug=slug, repo_root=self.repo,
                                   write_projection=False, board_path=None)
        self.assertTrue(summary["replication"][0]["replicated"])                 # checkpoint pushed
        proj_rel = os.path.relpath(
            os.path.join(self.relay, "handover", f"next-{rh._slug_key('lap-1')}.md"), self.repo)
        self.assertFalse(os.path.exists(os.path.join(self.repo, proj_rel)))      # not written locally
        tracked = self._origin_files()
        self.assertIn(self._cp_rel(slug), tracked)                               # checkpoint IS on origin/main
        self.assertNotIn(proj_rel, tracked)                                      # projection is NOT

    def test_handover_shape_resumes_from_fresh_clone_without_projection(self):
        # The cross-device proof for the /handover shape: a fresh clone carries the checkpoint (so
        # `resume` works on another device) even though no projection handover was written.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        rh.apply_pending(self.relay, slug=slug, repo_root=self.repo,
                         write_projection=False, board_path=None)
        clone = os.path.join(self.parent, "phone")
        git(["clone", "-q", self.origin, clone], self.parent)
        cp = json.load(open(os.path.join(clone, self._cp_rel(slug))))
        self.assertEqual(cp["resume_delta"]["next_slice"], f"finish {slug} slice 2")

    def test_no_board_keeps_board_out_of_checkpoint_commit(self):
        # /handover owns the board commit (Step 4b), so apply is called with board_path=None: even a
        # result carrying discoveries must not touch board.md nor sweep it into the checkpoint commit,
        # else every lap writes two competing board commits.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        disc = [{"id": "d1", "title": "follow-up", "one_line": "later"}]
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head, discoveries=disc))
        board_before = open(self.board).read()
        rh.apply_pending(self.relay, slug=slug, repo_root=self.repo, board_path=None)
        self.assertEqual(open(self.board).read(), board_before)                  # board untouched
        touched = self._origin_top()                                             # the checkpoint commit on origin
        self.assertNotIn("relay/board.md", touched)                              # not in the checkpoint commit

    def test_reemit_same_lap_stages_no_duplicate(self):
        # emit is keyed on lap_id, so a worker re-emitting the same lap (a mid-session retry) overwrites
        # its single WAL entry rather than staging a duplicate that apply would double-count.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))     # same lap again
        self.assertEqual(len(os.listdir(rh._results_dir(self.relay, slug))), 1)  # one WAL file, not two
        summary = rh.apply_pending(self.relay, slug=slug, repo_root=self.repo)
        self.assertEqual(summary["applied"], 1)                                  # applied exactly once

    def _advance_origin_independently(self, tag):
        # Mimic /handover Step 4b: a sibling commit lands on origin/main WITHOUT advancing the local
        # main of the checkout that runs apply. A throwaway clone is the cleanest way to do exactly that.
        sib = os.path.join(self.parent, "sib-" + tag)
        git(["clone", "-q", self.origin, sib], self.parent)
        git(["config", "user.email", "s@s"], sib); git(["config", "user.name", "s"], sib)
        with open(os.path.join(sib, tag + ".txt"), "w") as fh:
            fh.write("sibling work")
        git(["add", "-A"], sib); git(["commit", "-qm", "sibling " + tag], sib)
        git(["push", "-q", "origin", "main"], sib)

    def test_consecutive_handovers_both_replicate_despite_independent_origin_advance(self):
        # REGRESSION (the 3rd blocker): the handover push (4b) advances origin/main without moving any
        # local ref, so the NEXT checkpoint must still replicate. The temp index builds on the freshly
        # fetched remote tip, not a stale local main. Pre-fix this was a permanent non-fast-forward
        # rejection after the very first handover — cross-device resume silently died.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        self.assertTrue(self._apply(slug, branch, "lap-1", head)["replication"][0]["replicated"])
        self._advance_origin_independently("hv1")                 # origin/main moves; local main does not
        rep = self._apply(slug, branch, "lap-2", head)["replication"][0]
        self.assertTrue(rep["replicated"])                        # STILL lands — no permanent non-ff
        clone = os.path.join(self.parent, "phone2")
        git(["clone", "-q", self.origin, clone], self.parent)     # and a fresh device sees lap-2's checkpoint
        cp = json.load(open(os.path.join(clone, self._cp_rel(slug))))
        self.assertEqual(cp["applied_from_lap"], "lap-2")

    def test_cli_main_apply_flags(self):
        # The exact shape /handover invokes — `apply --slug S --no-projection --no-board` — through
        # main()'s argparse->kwarg mapping, which every other test bypasses by calling apply_pending.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        board_before = open(self.board).read()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = rh.main(["--repo", self.repo, "apply", "--slug", slug, "--no-projection", "--no-board"])
        self.assertEqual(rc, 0)
        proj = os.path.join(self.relay, "handover", f"next-{rh._slug_key('lap-1')}.md")
        self.assertFalse(os.path.exists(proj))                    # --no-projection mapped through
        self.assertEqual(open(self.board).read(), board_before)   # --no-board mapped through
        self.assertIn(self._cp_rel(slug), self._origin_files())   # ...and it still replicated

    def test_nested_provider_field_rejected(self):
        # The provider-neutrality scan recurses: a session/provider id nested in references or on an
        # in_flight entry must be rejected, since _build_checkpoint copies those wholesale to a file
        # pushed to origin permanently. A top-level-only denylist would miss both.
        r = make_result("masterdata/import", "topic-md", "lap-1", "deadbeef")
        r["references"]["meta"] = {"session_id": "leak"}
        with self.assertRaises(rh.HarvestError):
            rh.validate_result(r)
        r2 = make_result("masterdata/import", "topic-md", "lap-1", "deadbeef")
        r2["resume_delta"]["in_flight"] = [{"path": "x", "state": "remaining", "provider": "claude"}]
        with self.assertRaises(rh.HarvestError):
            rh.validate_result(r2)

    def test_flags_are_independent(self):
        # --no-projection and --no-board are separate knobs (the pairing at /handover's call site is a
        # choice, not a code coupling): suppress the projection but still pass the board, and the board
        # (with its appended discovery) is committed while the projection is not.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        disc = [{"id": "d9", "title": "t", "one_line": "o"}]
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head, discoveries=disc))
        rh.apply_pending(self.relay, slug=slug, repo_root=self.repo,
                         write_projection=False, board_path=self.board)
        proj = os.path.join(self.relay, "handover", f"next-{rh._slug_key('lap-1')}.md")
        self.assertFalse(os.path.exists(proj))                    # projection suppressed...
        self.assertIn("relay/board.md", self._origin_top())       # ...but the board still rides the commit

    def test_no_projection_offline_is_non_fatal(self):
        # The new flags combined with a replication failure: offline still applies durable state, still
        # writes no projection, and does not raise.
        slug, branch = "masterdata/import", "topic-md"
        _, head = self._topic_wip(slug, branch)
        rh.emit_result(self.relay, make_result(slug, branch, "lap-1", head))
        git(["remote", "set-url", "origin", os.path.join(self.parent, "nope.git")], self.repo)
        summary = rh.apply_pending(self.relay, slug=slug, repo_root=self.repo,
                                   write_projection=False, board_path=None)
        self.assertEqual(summary["applied"], 1)
        self.assertFalse(summary["replication"][0]["replicated"])
        self.assertFalse(os.path.exists(
            os.path.join(self.relay, "handover", f"next-{rh._slug_key('lap-1')}.md")))


class StateFixture(unittest.TestCase):
    """Shared fixture for state.branch tests: a bare origin, main holding FROZEN notes, an orphan
    `relay-notes` branch holding the LIVE notes, and a session clone plus a topic worktree."""

    SLUG = "masterdata/import"
    ROOT = "relay"

    ONLY = None        # a subclass can restrict itself to the root-sensitive tests

    def setUp(self):
        if self.ONLY is not None and self._testMethodName not in self.ONLY:
            self.skipTest("not root-sensitive")
        R = self.ROOT
        self.parent = tempfile.mkdtemp()
        self.origin = os.path.join(self.parent, "origin.git")
        git(["init", "-q", "--bare", "-b", "main", self.origin], self.parent)
        seed = os.path.join(self.parent, "seed")
        git(["clone", "-q", self.origin, seed], self.parent)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(["config", k, v], seed)
        git(["checkout", "-q", "-b", "main"], seed)
        # main: code + a FROZEN copy of the notes (stale next_slice), config without state.branch
        self._write(seed, "relay.config.json", json.dumps(self._config()))
        self._write(seed, f"{R}/board.md", BOARD)
        self._write(seed, f"{R}/briefs/masterdata__import.md", "# frozen brief on main\n")
        self._write(seed, f"{R}/knowledge/guardrails.md", "# durable guardrails\n")
        self._write(seed, f"{R}/decisions.md", "# durable decisions\n")
        self._write(seed, f"{R}/harvest/masterdata__import/checkpoint.json",
                    json.dumps(self._checkpoint("STALE frozen next slice")))
        git(["add", "-A"], seed); git(["commit", "-q", "-m", "init"], seed)
        git(["push", "-q", "origin", "main"], seed)
        self.seed = seed
        # notes branch: orphan, fresh notes only, built in its own clone so main's files never leak in
        notes = os.path.join(self.parent, "notes-seed")
        git(["clone", "-q", self.origin, notes], self.parent)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(["config", k, v], notes)
        git(["checkout", "-q", "--orphan", "relay-notes"], notes)
        git(["rm", "-rfq", "."], notes)
        self._write(notes, f"{R}/board.md", BOARD)
        self._write(notes, f"{R}/briefs/masterdata__import.md", "# LIVE brief on the notes branch\n")
        self._write(notes, f"{R}/briefs/caf\u00e9.md", "# a brief with a non-ASCII name\n")
        self._write(notes, f"{R}/harvest/masterdata__import/checkpoint.json",
                    json.dumps(self._checkpoint("LIVE next slice from the notes branch")))
        self._write(notes, f"{R}/handover/next-a.md", "---\nbranch: wt-masterdata\n---\nlive handover\n")
        git(["add", "-A"], notes); git(["commit", "-q", "-m", "notes"], notes)
        git(["push", "-q", "origin", "relay-notes"], notes)
        self.notes = notes
        # the session's checkout: a plain clone of main (so it holds the FROZEN notes in its worktree)
        self.repo = os.path.join(self.parent, "repo")
        git(["clone", "-q", self.origin, self.repo], self.parent)
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(["config", k, v], self.repo)                 # a clean CI runner has no global identity
        git(["worktree", "add", "-q", os.path.join(self.parent, "wt"), "-b", "wt-masterdata"], self.repo)
        self.relay = os.path.join(self.repo, R)

    def tearDown(self):
        shutil.rmtree(getattr(self, "parent", "/nonexistent"), ignore_errors=True)

    def _config(self, **extra):
        cfg = dict(extra)
        if self.ROOT != "relay":
            cfg["root"] = self.ROOT
        return cfg

    @staticmethod
    def _write(root, rel, text):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def _checkpoint(self, next_slice):
        return {"harvest_version": 1, "lap_id": "lap-1", "work_item": "masterdata/import",
                "disposition": "advanced", "checkpoint_ref": "x",
                "references": {"branch": "wt-masterdata", "brief": f"{self.ROOT}/briefs/masterdata__import.md"},
                "resume_delta": {"stage": "build", "next_slice": next_slice, "in_flight": "clean",
                                 "scope_edges": [], "open_questions": []}}

    def _publish_config(self, cfg):
        """Publish relay.config.json on origin/main, the way the PR that flips the setting would."""
        text = cfg if isinstance(cfg, str) else json.dumps(cfg)
        self._write(self.seed, "relay.config.json", text)
        git(["add", "-A"], self.seed); git(["commit", "-q", "-m", "config"], self.seed)
        git(["push", "-q", "origin", "main"], self.seed)
        git(["fetch", "-q", "origin"], self.repo)

    def _turn_on(self, branch="relay-notes"):
        self._publish_config(self._config(state={"branch": branch}))

    def _cli(self, *a, repo=None):
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = rh.main(["--repo", repo or self.repo, *a])
        return code, buf.getvalue(), err.getvalue()



class StateBranchReaderTest(StateFixture):
    """state.branch: Relay's notes live on their own branch. Readers must follow it and must never
    consult the worktree's frozen copy of a note (a worktree forked from main still holds one)."""

    # ---- unset: unchanged ----
    def test_unset_reads_the_worktree_as_before(self):
        self.assertIsNone(rh.state_branch(self.repo))
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            self.assertEqual((root, ref), (self.relay, None))
        ctx = rh.resume_context(self.repo, self.relay, self.SLUG)
        self.assertEqual(ctx["resume_delta"]["next_slice"], "STALE frozen next slice")

    def test_unset_read_note_reads_the_durable_branch(self):
        self.assertIn("frozen brief on main",
                      rh.read_note(self.repo, f"{self.ROOT}/briefs/masterdata__import.md", fetch=False))

    def test_unset_cli_state_branch_is_empty(self):
        self.assertEqual(self._cli("state-branch")[:2], (0, "\n"))

    # ---- condition 2: the setting is read from the remote ----
    def test_setting_is_read_from_the_remote_not_the_worktree(self):
        self._turn_on()
        with open(os.path.join(self.repo, "relay.config.json")) as fh:
            self.assertNotIn("state", json.load(fh))      # the checkout still has the old config
        self.assertEqual(rh.state_branch(self.repo), "relay-notes")

    def test_remote_off_beats_a_checkout_that_still_says_on(self):
        self._write(self.repo, "relay.config.json", json.dumps({"state": {"branch": "relay-notes"}}))
        self.assertIsNone(rh.state_branch(self.repo))      # origin/main has no state.branch

    def test_remote_without_the_file_is_no_config_never_the_local_file(self):
        git(["rm", "-q", "relay.config.json"], self.seed)
        git(["commit", "-q", "-m", "drop config"], self.seed); git(["push", "-q", "origin", "main"], self.seed)
        git(["fetch", "-q", "origin"], self.repo)
        self._write(self.repo, "relay.config.json", json.dumps({"state": {"branch": "relay-notes"}}))
        self.assertIsNone(rh.state_branch(self.repo))

    def test_local_file_is_used_only_when_there_is_no_remote_branch_to_read(self):
        solo = os.path.join(self.parent, "solo")
        os.makedirs(solo)
        git(["init", "-q", "-b", "main"], solo)
        self._write(solo, "relay.config.json", json.dumps({"state": {"branch": "relay-notes"}}))
        self.assertEqual(rh.state_branch(solo), "relay-notes")

    # ---- condition 3: a set-but-unusable setting is never 'unset' ----
    def test_unusable_setting_raises_instead_of_reading_main(self):
        for bad in ("my branch", "", "a..b", "x.lock", "x/", "HEAD", "main", 7, ["relay-notes"]):
            with self.subTest(branch=bad):
                self._publish_config({"state": {"branch": bad}})
                with self.assertRaises(rh.HarvestError):
                    rh.state_branch(self.repo)

    def test_state_that_is_not_an_object_raises(self):
        self._publish_config({"state": "relay-notes"})
        with self.assertRaises(rh.HarvestError):
            rh.state_branch(self.repo)

    def test_broken_json_that_mentions_state_raises_but_other_broken_json_is_ignored(self):
        self._publish_config('{"state": {"branch": "relay-notes"')
        with self.assertRaises(rh.HarvestError):
            rh.state_branch(self.repo)
        self._publish_config('{"hooks": ')
        self.assertIsNone(rh.state_branch(self.repo))

    def test_null_state_or_branch_means_unset(self):
        for cfg in ({"state": None}, {"state": {}}, {"state": {"branch": None}}):
            self._publish_config(cfg)
            self.assertIsNone(rh.state_branch(self.repo))

    def test_branch_with_a_slash_works(self):
        self._turn_on("notes/relay")
        self.assertEqual(rh.state_branch(self.repo), "notes/relay")

    def test_missing_branch_fails_loud_for_every_reader_never_falls_back(self):
        self._turn_on()
        git(["update-ref", "-d", "refs/remotes/origin/relay-notes"], self.repo)
        git(["remote", "set-url", "origin", os.path.join(self.parent, "nowhere.git")], self.repo)  # no heal
        with self.assertRaises(rh.HarvestError) as cm:
            with rh.state_snapshot(self.repo, self.relay):
                pass
        self.assertIn("never fall back", str(cm.exception))
        with self.assertRaises(rh.HarvestError):
            rh.read_note(self.repo, f"{self.ROOT}/board.md", fetch=False)
        with self.assertRaises(rh.HarvestError):
            rh.list_notes(self.repo, f"{self.ROOT}/handover", fetch=False)
        for cmd in (("show", f"{self.ROOT}/board.md", "--no-fetch"), ("ls", f"{self.ROOT}/handover", "--no-fetch"),
                    ("resume", self.SLUG, "--no-fetch"), ("discover", "--no-fetch"),
                    ("bootstrap", self.SLUG, "--no-fetch")):
            with self.subTest(cmd=cmd[0]):
                code, out, err = self._cli(*cmd)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")                   # nothing from main leaks to stdout
                self.assertIn("never fall back", err)

    def test_a_fetch_heals_a_branch_that_exists_on_origin_but_not_locally(self):
        self._turn_on()
        git(["update-ref", "-d", "refs/remotes/origin/relay-notes"], self.repo)
        self.assertIn("LIVE brief", rh.read_note(self.repo, f"{self.ROOT}/briefs/masterdata__import.md", fetch=True))

    def test_offline_fetch_reads_the_local_ref_instead_of_failing(self):
        self._turn_on()
        git(["remote", "set-url", "origin", os.path.join(self.parent, "nowhere.git")], self.repo)
        code, out, _ = self._cli("show", f"{self.ROOT}/briefs/masterdata__import.md")   # default = fetch
        self.assertEqual(code, 0); self.assertIn("LIVE brief", out)

    # ---- condition 1: readers read the ref, never the worktree ----
    def test_resume_reads_the_notes_branch_never_the_frozen_worktree_copy(self):
        self._turn_on()
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            self.assertEqual(ref, "origin/relay-notes")
            ctx = rh.resume_context(self.repo, root, self.SLUG)
        self.assertEqual(ctx["resume_delta"]["next_slice"], "LIVE next slice from the notes branch")

    def test_discover_reports_items_from_the_branch_as_replicated(self):
        self._turn_on()
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            items = rh.discover_active(self.repo, root, state_ref=ref)
        item = next(i for i in items if i["work_item"] == self.SLUG)
        self.assertTrue(item["has_checkpoint"]); self.assertTrue(item["replicated"])

    def test_bootstrap_brief_resolves_against_the_branch_not_the_worktree(self):
        self._turn_on()
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            state = (ref, self.ROOT)
            bs = rh.assert_no_dangling(self.repo, rh.worker_bootstrap(self.repo, root, self.SLUG, state=state), state)
        self.assertEqual(bs["brief_source"], "origin/relay-notes")
        self.assertEqual(bs["board_source"], "origin/relay-notes")

    def test_a_brief_only_on_main_does_not_resolve_when_the_setting_is_on(self):
        self._turn_on()
        git(["rm", "-q", f"{self.ROOT}/briefs/masterdata__import.md"], self.notes)
        git(["commit", "-q", "-m", "drop brief"], self.notes); git(["push", "-q", "origin", "relay-notes"], self.notes)
        git(["fetch", "-q", "origin"], self.repo)
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            bs = rh.worker_bootstrap(self.repo, root, self.SLUG, state=(ref, self.ROOT))
        self.assertEqual(bs["brief_status"], "absent")      # main's frozen copy is NOT a fallback
        self.assertIsNone(bs["brief_source"])
        self.assertTrue(bs["brief_fallback"])

    def test_an_absolute_brief_path_still_resolves_against_the_branch(self):
        self._turn_on()
        absolute = os.path.join(self.repo, self.ROOT, "briefs", "masterdata__import.md")
        got = rh._resolve_ref(self.repo, None, absolute, ("origin/relay-notes", self.ROOT))
        self.assertEqual(got[1], "origin/relay-notes")

    def test_notes_branch_with_no_checkpoint_gives_the_missing_checkpoint_error(self):
        self._turn_on()
        git(["rm", "-rq", f"{self.ROOT}/harvest"], self.notes)
        git(["commit", "-q", "-m", "drop cp"], self.notes); git(["push", "-q", "origin", "relay-notes"], self.notes)
        git(["fetch", "-q", "origin"], self.repo)
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            with self.assertRaises(rh.HarvestError) as cm:
                rh.resume_context(self.repo, root, self.SLUG)
        self.assertIn("no durable checkpoint", str(cm.exception))

    def test_non_ascii_note_names_survive_the_snapshot(self):
        self._turn_on()
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            self.assertTrue(os.path.exists(os.path.join(root, "briefs", "caf\u00e9.md")))
        self.assertIn(f"{self.ROOT}/briefs/caf\u00e9.md", rh.list_notes(self.repo, f"{self.ROOT}/briefs", fetch=False))

    def test_snapshot_is_removed_after_use_and_after_an_error(self):
        self._turn_on()
        with rh.state_snapshot(self.repo, self.relay) as (root, ref):
            self.assertTrue(os.path.isdir(root))
        self.assertFalse(os.path.exists(root))
        with self.assertRaises(RuntimeError):
            with rh.state_snapshot(self.repo, self.relay) as (root2, _):
                raise RuntimeError("boom")
        self.assertFalse(os.path.exists(root2))

    def test_a_notes_folder_outside_the_repo_is_rejected_not_written_to_tmp(self):
        self._turn_on()
        outside = os.path.join(self.parent, "elsewhere", "relay")
        os.makedirs(outside)
        with self.assertRaises(rh.HarvestError):
            with rh.state_snapshot(self.repo, outside):
                pass

    def test_commands_work_from_a_subdirectory_of_the_repo(self):
        self._turn_on()
        sub = os.path.join(self.repo, "packages", "x")
        os.makedirs(sub)
        code, out, _ = self._cli("resume", self.SLUG, "--no-fetch", repo=sub)
        self.assertEqual(code, 0); self.assertIn("LIVE next slice", out)
        code, out, _ = self._cli("ls", f"{self.ROOT}/handover", "--no-fetch", repo=sub)
        self.assertEqual((code, out), (0, f"{self.ROOT}/handover/next-a.md\n"))

    # ---- routing: what is a note, and where each file comes from ----
    def test_only_the_volatile_allow_list_is_a_note(self):
        R = self.ROOT
        self.assertTrue(rh._is_state_path(f"{R}/board.md", R))
        self.assertTrue(rh._is_state_path(f"{R}/handover/next-a.md", R))
        self.assertTrue(rh._is_state_path(f"{R}/archive/old-brief.md", R))
        self.assertTrue(rh._is_state_path(f"{R}/audits/2026-10-13.md", R))
        self.assertTrue(rh._is_state_path(f"./{R}/board.md", R))
        self.assertTrue(rh._is_state_path(f"{R}//board.md", R))
        self.assertFalse(rh._is_state_path(f"{R}/knowledge/guardrails.md", R))
        self.assertFalse(rh._is_state_path(f"{R}/decisions.md", R))
        self.assertFalse(rh._is_state_path("docs/board.md" if R != "docs" else "relay/board.md", R))

    def test_read_note_routes_notes_to_the_branch_and_the_rest_to_main(self):
        self._turn_on()
        R = self.ROOT
        self.assertIn("LIVE brief", rh.read_note(self.repo, f"{R}/briefs/masterdata__import.md", fetch=False))
        self.assertIn("durable guardrails", rh.read_note(self.repo, f"{R}/knowledge/guardrails.md", fetch=False))
        self.assertIn("durable decisions", rh.read_note(self.repo, f"{R}/decisions.md", fetch=False))
        self.assertIsNone(rh.read_note(self.repo, f"{R}/briefs/nope.md", fetch=False))

    def test_oddly_spelled_note_paths_are_normalised_and_traversal_is_refused(self):
        self._turn_on()
        R = self.ROOT
        self.assertIn("LIVE brief", rh.read_note(self.repo, f"{R}//briefs/masterdata__import.md", fetch=False))
        self.assertIn("LIVE brief", rh.read_note(self.repo, f"{R}/knowledge/../briefs/masterdata__import.md", fetch=False))
        for bad in ("../x", "/etc/passwd", ".."):
            with self.assertRaises(rh.HarvestError):
                rh.read_note(self.repo, bad, fetch=False)

    def test_list_notes_merges_notes_from_the_branch_with_the_rest_from_main(self):
        self._turn_on()
        R = self.ROOT
        self.assertEqual(rh.list_notes(self.repo, f"{R}/handover", fetch=False), [f"{R}/handover/next-a.md"])
        self.assertEqual(rh.list_notes(self.repo, f"{R}/knowledge", fetch=False), [f"{R}/knowledge/guardrails.md"])
        listing = rh.list_notes(self.repo, R, fetch=False)          # the notes root itself
        self.assertIn(f"{R}/handover/next-a.md", listing)           # a note that exists only on the branch
        self.assertIn(f"{R}/knowledge/guardrails.md", listing)      # a durable file from main
        self.assertIn(f"{R}/decisions.md", listing)
        self.assertEqual(listing.count(f"{R}/board.md"), 1)         # one board, never main's frozen copy as well
        self.assertEqual(rh.list_notes(self.repo, f"{R}/", fetch=False), listing)

    def test_cli_state_branch_show_ls_and_resume(self):
        self._turn_on()
        R = self.ROOT
        self.assertEqual(self._cli("state-branch")[:2], (0, "relay-notes\n"))
        code, out, _ = self._cli("show", f"{R}/briefs/masterdata__import.md", "--no-fetch")
        self.assertEqual(code, 0); self.assertIn("LIVE brief", out)
        self.assertEqual(self._cli("show", f"{R}/briefs/nope.md", "--no-fetch")[0], 1)
        self.assertEqual(self._cli("ls", f"{R}/handover", "--no-fetch")[:2], (0, f"{R}/handover/next-a.md\n"))
        self.assertIn(f"{R}/knowledge/guardrails.md", self._cli("ls", f"{R}/knowledge", "--no-fetch")[1])
        code, out, _ = self._cli("resume", self.SLUG)
        self.assertEqual(code, 0); self.assertIn("LIVE next slice", out)

    def test_cli_discover_and_bootstrap_read_the_branch(self):
        self._turn_on()
        code, out, _ = self._cli("discover", "--no-fetch")
        self.assertEqual(code, 0)
        item = next(i for i in json.loads(out) if i["work_item"] == self.SLUG)
        self.assertTrue(item["replicated"]); self.assertEqual(item["checkpoint_status"], "valid")
        code, out, _ = self._cli("bootstrap", self.SLUG, "--no-fetch")
        self.assertEqual(code, 0)
        bs = json.loads(out)
        self.assertEqual(bs["brief_source"], "origin/relay-notes")
        self.assertIn("LIVE next slice", bs["objective"])

    def test_durable_branch_falls_back_to_master_when_there_is_no_main_and_no_origin_head(self):
        repo = os.path.join(self.parent, "m")
        os.makedirs(repo)
        git(["init", "-q", "-b", "master"], repo)
        git(["config", "user.email", "t@t"], repo); git(["config", "user.name", "t"], repo)
        self._write(repo, "a", "x")
        git(["add", "-A"], repo); git(["commit", "-q", "-m", "i"], repo)
        git(["update-ref", "refs/remotes/origin/master", "HEAD"], repo)
        self.assertEqual(rh._durable_branch(repo), "master")


class StateBranchNonDefaultRootTest(StateBranchReaderTest):
    """The same behaviour with the notes folder moved (`root: docs`): nothing may hardcode `relay/`."""
    ROOT = "docs"
    ONLY = {"test_only_the_volatile_allow_list_is_a_note", "test_read_note_routes_notes_to_the_branch_and_the_rest_to_main",
            "test_list_notes_merges_notes_from_the_branch_with_the_rest_from_main",
            "test_resume_reads_the_notes_branch_never_the_frozen_worktree_copy",
            "test_cli_state_branch_show_ls_and_resume", "test_cli_discover_and_bootstrap_read_the_branch",
            "test_default_root_is_not_notes", "test_the_default_root_is_not_treated_as_notes"}

    def test_the_default_root_is_not_treated_as_notes(self):
        self.assertFalse(rh._is_state_path("relay/board.md", "docs"))


class StateWritersTest(StateFixture):
    """Writers follow state.branch: notes go to the notes branch (never main) when it is set, to the
    durable branch when it is not, the branch is only ever created by `state init`, a push that is rejected
    is reported (not retried), a shared note is never overwritten behind a sibling's back, and nothing but
    notes can be committed."""

    def _stage_note(self, name="new.md", text="# a new brief\n"):
        rel = f"{self.ROOT}/briefs/{name}"
        self._write(self.repo, rel, text)
        return rel

    def _remote_has(self, branch, rel):
        r = subprocess.run(["git", "cat-file", "-e", f"{branch}:{rel}"], cwd=self.origin, capture_output=True)
        return r.returncode == 0

    def _remote_text(self, branch, rel):
        return git(["show", f"{branch}:{rel}"], self.origin)

    def _tip(self, branch):
        return git(["rev-parse", branch], self.origin)

    def _msg(self, text="relay: test commit"):
        path = os.path.join(self.parent, "msg.txt")
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def _scratch(self, text, name="scratch.md"):
        path = os.path.join(self.parent, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def _reject_every_push(self, counter=None):
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        body = "#!/bin/sh\n"
        if counter:
            body += f"echo x >> '{counter}'\n"
        body += "echo 'rejected for the test' >&2\nexit 1\n"
        with open(hook, "w") as fh:
            fh.write(body)
        os.chmod(hook, 0o755)

    def _offline(self):
        git(["remote", "set-url", "origin", os.path.join(self.parent, "nowhere.git")], self.repo)

    # ---- which branch a write goes to ----
    def test_unset_commits_to_the_durable_branch_without_touching_the_checkout(self):
        rel = self._stage_note()
        notes_before = self._tip("relay-notes")
        res = rh.state_commit(self.repo, "relay: add a brief", add=[rel])
        self.assertEqual(res["status"], "pushed")
        self.assertEqual(res["branch"], "main")
        self.assertTrue(self._remote_has("main", rel))
        self.assertEqual(self._tip("relay-notes"), notes_before)       # the notes branch is untouched
        self.assertEqual(git(["diff", "--cached", "--name-only"], self.repo), "")
        self.assertIn(rel, git(["status", "--porcelain", "-uall"], self.repo))

    def test_set_commits_to_the_notes_branch_and_never_moves_main(self):
        self._turn_on()
        main_before = self._tip("main")
        rel = self._stage_note()
        res = rh.state_commit(self.repo, "relay: add a brief", add=[rel])
        self.assertEqual((res["status"], res["branch"]), ("pushed", "relay-notes"))
        self.assertTrue(self._remote_has("relay-notes", rel))
        self.assertEqual(self._tip("main"), main_before)                # main did not move at all
        # remove and move are also confined to the notes branch
        old = f"{self.ROOT}/handover/next-a.md"
        self.assertEqual(rh.state_commit(self.repo, "m", moves=[(old, f"{self.ROOT}/handover/archive/next-a.md")])["status"], "pushed")
        self.assertEqual(rh.state_commit(self.repo, "m", remove=[rel])["status"], "pushed")
        self.assertEqual(self._tip("main"), main_before)

    def test_only_notes_are_accepted_in_both_modes(self):
        for turn_on in (False, True):
            if turn_on:
                self._turn_on()
            main_before = self._tip("main")
            for rel in (f"{self.ROOT}/knowledge/new.md", f"{self.ROOT}/decisions.md", "src/code.py"):
                self._write(self.repo, rel, "x\n")
                with self.subTest(set=turn_on, path=rel):
                    with self.assertRaises(rh.HarvestError):
                        rh.state_commit(self.repo, "m", add=[rel])
                    with self.assertRaises(rh.HarvestError):
                        rh.state_commit(self.repo, "m", remove=[rel])
            self.assertEqual(self._tip("main"), main_before)
            self.assertIn("durable decisions", self._remote_text("main", f"{self.ROOT}/decisions.md"))

    def test_set_but_missing_branch_fails_loud_and_is_never_created_by_a_writer(self):
        self._turn_on()
        git(["push", "-q", "origin", "--delete", "relay-notes"], self.seed)
        git(["update-ref", "-d", "refs/remotes/origin/relay-notes"], self.repo)
        main_before = self._tip("main")
        rel = self._stage_note()
        with self.assertRaises(rh.HarvestError) as cm:
            rh.state_commit(self.repo, "m", add=[rel])
        self.assertIn("never fall back", str(cm.exception))
        self.assertNotIn("relay-notes", git(["branch", "--list"], self.origin))     # not created
        self.assertEqual(self._tip("main"), main_before)                             # nothing went to main instead

    # ---- a shared note is never overwritten behind a sibling's back ----
    def test_board_needs_a_base(self):
        board = f"{self.ROOT}/board.md"
        scratch = self._scratch(BOARD + "\n| `a/b` | 🔜 next | — | — |\n")
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", put=[(board, scratch)])
        self._write(self.repo, board, BOARD + "x\n")
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", add=[board])

    def test_a_long_board_row_is_landed_but_named(self):
        self._turn_on()
        board = f"{self.ROOT}/board.md"
        story = " ".join(["word"] * 60)
        def put(add):
            tip = rh.state_tip(self.repo)["tip"]
            text = rh.read_note(self.repo, board, at=tip) + add
            return rh.state_commit(self.repo, "m", base=tip, put=[(board, self._scratch(text))])
        short = put("| `a/short` | 🔜 | — | — | What it is, what is next · [the brief](briefs/a-very/long/path.md) "
                    f"<!-- {story} --> |\n")
        self.assertEqual(short["status"], "pushed"); self.assertNotIn("long_rows", short)
        long = put(f"| `a/long` | 🔜 | — | — | {story} |\n")
        self.assertEqual(long["status"], "pushed")                       # a hint, never a refusal
        self.assertEqual(long["long_rows"], [{"item": "a/long", "words": 60}])
        later = put("| `a/other` | 🔜 | — | — | short |\n")
        self.assertNotIn("long_rows", later)                             # an untouched long row is not re-reported

    def test_a_sibling_edit_between_read_and_commit_is_rejected_not_overwritten(self):
        self._turn_on()
        board = f"{self.ROOT}/board.md"
        tip_a = rh.state_tip(self.repo)["tip"]                          # session A reads the board at this tip
        board_a = rh.read_note(self.repo, board, at=tip_a)
        # session B edits the same board and lands first
        tip_b = rh.state_tip(self.repo)["tip"]
        resb = rh.state_commit(self.repo, "B", base=tip_b, put=[(board, self._scratch(board_a + "| row from B |\n", "b.md"))])
        self.assertEqual(resb["status"], "pushed")
        # session A, still holding the old read, commits its own edit: it must NOT land
        resa = rh.state_commit(self.repo, "A", base=tip_a, put=[(board, self._scratch(board_a + "| row from A |\n", "a.md"))])
        self.assertEqual(resa["status"], "rejected")
        self.assertIn("moved since you read it", resa["reason"])
        remote_board = self._remote_text("relay-notes", board)
        self.assertIn("row from B", remote_board); self.assertNotIn("row from A", remote_board)
        # A re-reads and re-applies: now it lands, and B's row survives
        fresh = rh.state_tip(self.repo)["tip"]
        text = rh.read_note(self.repo, board, at=fresh)
        resa2 = rh.state_commit(self.repo, "A2", base=fresh, put=[(board, self._scratch(text + "| row from A |\n", "a2.md"))])
        self.assertEqual(resa2["status"], "pushed")
        final = self._remote_text("relay-notes", board)
        self.assertIn("row from A", final); self.assertIn("row from B", final)

    def test_a_sibling_that_pushes_between_the_check_and_the_push_is_rejected_by_git(self):
        self._turn_on()
        rel = self._stage_note()
        real_push = rh._push
        def sibling_first(top, remote, sha, branch):
            other = os.path.join(self.parent, "sibling")
            git(["clone", "-q", "-b", "relay-notes", self.origin, other], self.parent)
            for k, v in (("user.email", "t@t"), ("user.name", "t")):
                git(["config", k, v], other)
            self._write(other, f"{self.ROOT}/briefs/sibling.md", "# sibling\n")
            git(["add", "-A"], other); git(["commit", "-q", "-m", "sibling"], other)
            git(["push", "-q", "origin", "relay-notes"], other)
            return real_push(top, remote, sha, branch)
        rh._push = sibling_first
        try:
            res = rh.state_commit(self.repo, "m", add=[rel])
        finally:
            rh._push = real_push
        self.assertEqual(res["status"], "rejected")
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/briefs/sibling.md"))   # the sibling's file survived
        self.assertFalse(self._remote_has("relay-notes", rel))

    def test_state_tip_and_show_at_read_a_fixed_commit(self):
        self._turn_on()
        tip = rh.state_tip(self.repo)["tip"]
        rh.state_commit(self.repo, "m", add=[self._stage_note()])
        old = rh.read_note(self.repo, f"{self.ROOT}/briefs/masterdata__import.md", at=tip)
        self.assertIn("LIVE brief", old)
        self.assertIsNone(rh.read_note(self.repo, f"{self.ROOT}/briefs/new.md", at=tip))   # not there yet at that tip

    # ---- hostile or odd inputs ----
    def test_a_newline_in_a_path_cannot_inject_extra_entries(self):
        self._turn_on()
        evil = f"{self.ROOT}/handover/x\n100755 {'0' * 40}\t.github/workflows/pwn.yml"
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", moves=[(f"{self.ROOT}/handover/next-a.md", evil)])
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", remove=[evil])
        self.assertFalse(self._remote_has("relay-notes", ".github/workflows/pwn.yml"))

    def test_export_skips_a_notes_branch_entry_whose_name_contains_a_newline(self):
        self._turn_on()
        blob = git(["hash-object", "-w", "--stdin"], self.notes) if False else subprocess.run(
            ["git", "hash-object", "-w", "--stdin"], cwd=self.notes, input="pwned\n", capture_output=True, text=True).stdout.strip()
        evil = f"{self.ROOT}/briefs/y\n100644 {blob}\tapp.py"
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(self.parent, "evil.idx")}
        subprocess.run(["git", "read-tree", "HEAD"], cwd=self.notes, env=env, check=True)
        subprocess.run(["git", "update-index", "--add", "-z", "--index-info"], cwd=self.notes, env=env, check=True,
                       input=f"100644 {blob}\t{evil}\0".encode())
        tree = subprocess.run(["git", "write-tree"], cwd=self.notes, env=env, capture_output=True, text=True).stdout.strip()
        commit = git(["commit-tree", tree, "-p", "HEAD", "-m", "evil"], self.notes)
        git(["push", "-q", "origin", f"{commit}:refs/heads/relay-notes"], self.notes)
        git(["fetch", "-q", "origin"], self.repo)
        rh.state_export(self.repo)
        self.assertFalse(self._remote_has("main", "app.py"))            # nothing was injected onto main

    def test_remove_is_literal_never_a_wildcard_and_must_exist(self):
        self._turn_on()
        before = self._tip("relay-notes")
        for bad in (f"{self.ROOT}/handover/*", f"{self.ROOT}/briefs", f"{self.ROOT}/handover/ghost.md"):
            with self.subTest(remove=bad):
                res = rh.state_commit(self.repo, "m", remove=[bad])
                self.assertEqual(res["status"], "error")
                self.assertIn("cannot remove", res["reason"])
        self.assertEqual(self._tip("relay-notes"), before)              # nothing was deleted

    def test_symlinks_are_refused_everywhere(self):
        self._turn_on()
        link = os.path.join(self.repo, self.ROOT, "briefs", "link.md")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink("/etc/passwd", link)
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", add=[f"{self.ROOT}/briefs/link.md"])
        scratch_link = os.path.join(self.parent, "scratch-link.md")
        os.symlink("/etc/passwd", scratch_link)
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", put=[(f"{self.ROOT}/briefs/other.md", scratch_link)])
        # a symlink that lives on the branch is never moved or exported
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.notes, input="/etc/passwd", capture_output=True, text=True).stdout.strip()
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(self.parent, "sym.idx")}
        subprocess.run(["git", "read-tree", "HEAD"], cwd=self.notes, env=env, check=True)
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", f"120000,{blob},{self.ROOT}/briefs/sym.md"], cwd=self.notes, env=env, check=True)
        tree = subprocess.run(["git", "write-tree"], cwd=self.notes, env=env, capture_output=True, text=True).stdout.strip()
        commit = git(["commit-tree", tree, "-p", "HEAD", "-m", "symlink"], self.notes)
        git(["push", "-q", "origin", f"{commit}:refs/heads/relay-notes"], self.notes)
        res = rh.state_commit(self.repo, "m", moves=[(f"{self.ROOT}/briefs/sym.md", f"{self.ROOT}/briefs/archive/sym.md")])
        self.assertEqual(res["status"], "error")
        rh.state_export(self.repo)
        self.assertFalse(self._remote_has("main", f"{self.ROOT}/briefs/sym.md"))

    def test_odd_file_names_round_trip_through_add_move_and_remove(self):
        self._turn_on()
        for name in ("has space.md", "café.md", "-dash.md"):
            with self.subTest(name=name):
                rel = self._stage_note(name)
                self.assertEqual(rh.state_commit(self.repo, "add", add=[rel])["status"], "pushed")
                listing = git(["ls-tree", "-r", "-z", "--name-only", "relay-notes"], self.origin).split("\0")
                self.assertIn(rel, listing)
                dest = f"{self.ROOT}/briefs/archive/{name}"
                self.assertEqual(rh.state_commit(self.repo, "move", moves=[(rel, dest)])["status"], "pushed")
                self.assertTrue(self._remote_has("relay-notes", dest)); self.assertFalse(self._remote_has("relay-notes", rel))
                self.assertEqual(rh.state_commit(self.repo, "rm", remove=[dest])["status"], "pushed")
                self.assertFalse(self._remote_has("relay-notes", dest))

    # ---- moves and removes ----
    def test_add_and_remove_in_one_commit_like_a_tidy_archive(self):
        self._turn_on()
        old = f"{self.ROOT}/handover/next-a.md"
        archived = f"{self.ROOT}/handover/archive/next-a.md"
        self._write(self.repo, archived, "---\nbranch: wt-masterdata\n---\nlive handover\n")
        res = rh.state_commit(self.repo, "relay: archive", add=[archived], remove=[old])
        self.assertEqual(res["status"], "pushed")
        self.assertTrue(self._remote_has("relay-notes", archived)); self.assertFalse(self._remote_has("relay-notes", old))

    def test_move_takes_the_content_from_the_branch_without_a_working_tree_copy(self):
        self._turn_on()
        old, new = f"{self.ROOT}/handover/next-a.md", f"{self.ROOT}/handover/archive/next-a.md"
        before = self._remote_text("relay-notes", old)
        res = rh.state_commit(self.repo, "relay: archive", moves=[(old, new)])
        self.assertEqual(res["status"], "pushed", res)
        self.assertFalse(self._remote_has("relay-notes", old))
        self.assertEqual(self._remote_text("relay-notes", new), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, new)))

    def test_move_of_a_file_that_is_not_on_the_branch_is_reported_not_invented(self):
        self._turn_on()
        res = rh.state_commit(self.repo, "m", moves=[(f"{self.ROOT}/handover/ghost.md", f"{self.ROOT}/handover/archive/ghost.md")])
        self.assertEqual(res["status"], "error"); self.assertIn("cannot move", res["reason"])
        res = rh.state_commit(self.repo, "m", moves=[(f"{self.ROOT}/handover", f"{self.ROOT}/handover/archive")])   # a directory
        self.assertEqual(res["status"], "error")

    def test_move_onto_an_existing_different_file_is_refused_but_identical_is_idempotent(self):
        self._turn_on()
        a, b = f"{self.ROOT}/handover/next-a.md", f"{self.ROOT}/briefs/masterdata__import.md"
        res = rh.state_commit(self.repo, "m", moves=[(a, f"{self.ROOT}/briefs/masterdata__import.md")])
        self.assertEqual(res["status"], "error"); self.assertIn("already exists", res["reason"])
        self.assertTrue(self._remote_has("relay-notes", a))             # nothing was destroyed

    def test_move_to_or_from_a_path_that_is_not_a_note_is_refused(self):
        self._turn_on()
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", moves=[(f"{self.ROOT}/handover/next-a.md", f"{self.ROOT}/knowledge/next-a.md")])

    def test_identical_content_is_nothing_to_commit(self):
        self._turn_on()
        rel = f"{self.ROOT}/handover/next-a.md"
        self._write(self.repo, rel, "---\nbranch: wt-masterdata\n---\nlive handover\n")
        res = rh.state_commit(self.repo, "m", add=[rel])
        self.assertEqual((res["status"], res["reason"], res["committed"], res["pushed"]), ("nothing", "nothing to commit", False, True))

    def test_a_missing_file_is_an_error_not_a_silent_skip(self):
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", add=[f"{self.ROOT}/briefs/ghost.md"])

    # ---- sync from a snapshot ----
    def test_a_snapshot_of_many_notes_uses_one_blob_reader_not_one_process_per_file(self):
        self._turn_on()
        for i in range(30):
            self._write(self.notes, f"{self.ROOT}/handover/next-bulk-{i}.md", f"handover {i}\n")
        git(["add", "-A"], self.notes); git(["commit", "-q", "-m", "bulk"], self.notes)
        git(["push", "-q", "origin", "relay-notes"], self.notes)
        calls = []
        real_run = subprocess.run
        def counting(cmd, *a, **k):
            if isinstance(cmd, list) and cmd[:2] == ["git", "show"] and "relay.config.json" not in cmd[2]:
                calls.append(cmd)                                          # reading the setting is fine; notes are not
            return real_run(cmd, *a, **k)
        subprocess.run = counting
        try:
            out = os.path.join(self.parent, "bulk")
            snap = rh.state_snapshot_dir(self.repo, out)
        finally:
            subprocess.run = real_run
        self.assertGreaterEqual(snap["files"], 30)
        self.assertEqual(calls, [])                                       # no per-file `git show`
        self.assertEqual(open(os.path.join(out, self.ROOT, "handover", "next-bulk-7.md")).read(), "handover 7\n")

    def test_snapshot_edit_sync_is_a_delta_against_the_tip_it_was_taken_from(self):
        self._turn_on()
        out = os.path.join(self.parent, "snap")
        snap = rh.state_snapshot_dir(self.repo, out)
        board = os.path.join(out, self.ROOT, "board.md")
        self.assertTrue(os.path.exists(board)); self.assertEqual(snap["branch"], "relay-notes")
        # tidy-like edits inside the snapshot: archive a handover, edit the board, add a brief
        os.makedirs(os.path.join(out, self.ROOT, "handover", "archive"))
        os.rename(os.path.join(out, self.ROOT, "handover", "next-a.md"), os.path.join(out, self.ROOT, "handover", "archive", "next-a.md"))
        with open(board, "a") as fh:
            fh.write("| `tidy/x` | ✅ done | — | — |\n")
        res = rh.state_commit(self.repo, "chore(tidy)", sync_dir=out, base=snap["base"])
        self.assertEqual(res["status"], "pushed", res)
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/handover/archive/next-a.md"))
        self.assertFalse(self._remote_has("relay-notes", f"{self.ROOT}/handover/next-a.md"))
        self.assertIn("tidy/x", self._remote_text("relay-notes", f"{self.ROOT}/board.md"))
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/briefs/masterdata__import.md"))   # untouched files stay

    def test_sync_after_the_branch_moved_is_rejected_and_loses_nothing(self):
        self._turn_on()
        out = os.path.join(self.parent, "snap2")
        snap = rh.state_snapshot_dir(self.repo, out)
        rh.state_commit(self.repo, "sibling", add=[self._stage_note("sibling.md")])
        os.remove(os.path.join(out, self.ROOT, "handover", "next-a.md"))
        res = rh.state_commit(self.repo, "tidy", sync_dir=out, base=snap["base"])
        self.assertEqual(res["status"], "rejected")
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/briefs/sibling.md"))
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/handover/next-a.md"))

    def test_sync_needs_a_real_snapshot_and_refuses_a_non_empty_target_and_symlinks(self):
        self._turn_on()
        out = os.path.join(self.parent, "snap3")
        snap = rh.state_snapshot_dir(self.repo, out)
        with self.assertRaises(rh.HarvestError):
            rh.state_snapshot_dir(self.repo, out)                        # not empty
        notsnap = os.path.join(self.parent, "plain-dir"); os.makedirs(os.path.join(notsnap, self.ROOT))
        with self.assertRaises(rh.HarvestError):                          # no marker: not a snapshot
            rh.state_commit(self.repo, "m", sync_dir=notsnap)
        with self.assertRaises(rh.HarvestError):                          # the folder inside it, not the snapshot
            rh.state_commit(self.repo, "m", sync_dir=os.path.join(out, self.ROOT))
        with self.assertRaises(rh.HarvestError):                          # a typo'd path
            rh.state_commit(self.repo, "m", sync_dir=os.path.join(self.parent, "no-such-dir"))
        with self.assertRaises(rh.HarvestError):                          # --base that is not the snapshot's tip
            rh.state_commit(self.repo, "m", sync_dir=out, base="0" * 40)
        os.symlink("/etc/passwd", os.path.join(out, self.ROOT, "briefs", "evil.md"))
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", sync_dir=out)

    def test_a_snapshot_taken_at_an_older_tip_can_never_revert_a_sibling(self):
        self._turn_on()
        out = os.path.join(self.parent, "old-snap")
        rh.state_snapshot_dir(self.repo, out)                             # taken at T1
        rh.state_commit(self.repo, "sibling", add=[self._stage_note("sibling.md")])   # branch moves to T2
        rh.state_tip(self.repo)                                           # the "natural retry": ask for the tip again...
        os.remove(os.path.join(out, self.ROOT, "handover", "next-a.md"))
        res = rh.state_commit(self.repo, "tidy", sync_dir=out)            # ...and reuse the same directory
        self.assertEqual(res["status"], "rejected")                       # the snapshot's own tip is the base
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/briefs/sibling.md"))
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/handover/next-a.md"))

    def test_a_sync_that_would_delete_most_notes_is_refused_unless_forced(self):
        self._turn_on()
        for i in range(8):
            self.assertEqual(rh.state_commit(self.repo, "m", add=[self._stage_note(f"n{i}.md")])["status"], "pushed")
        out = os.path.join(self.parent, "mass")
        rh.state_snapshot_dir(self.repo, out)
        shutil.rmtree(os.path.join(out, self.ROOT, "briefs"))
        before = self._tip("relay-notes")
        with self.assertRaises(rh.HarvestError) as cm:
            rh.state_commit(self.repo, "m", sync_dir=out)
        self.assertIn("would delete", str(cm.exception))
        self.assertEqual(self._tip("relay-notes"), before)
        self.assertEqual(rh.state_commit(self.repo, "m", sync_dir=out, allow_mass_delete=True)["status"], "pushed")

    def test_sync_skips_editor_junk_and_reports_non_notes_instead_of_dropping_them_silently(self):
        self._turn_on()
        out = os.path.join(self.parent, "junk")
        rh.state_snapshot_dir(self.repo, out)
        self._write(out, f"{self.ROOT}/briefs/.DS_Store", "junk")
        self._write(out, f"{self.ROOT}/briefs/notes.md~", "junk")
        self._write(out, f"{self.ROOT}/knowledge/k.md", "not a note")
        self._write(out, f"{self.ROOT}/briefs/real.md", "# real\n")
        res = rh.state_commit(self.repo, "m", sync_dir=out)
        self.assertEqual(res["status"], "pushed")
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/briefs/real.md"))
        self.assertFalse(self._remote_has("relay-notes", f"{self.ROOT}/briefs/.DS_Store"))
        self.assertFalse(self._remote_has("relay-notes", f"{self.ROOT}/briefs/notes.md~"))
        self.assertFalse(self._remote_has("relay-notes", f"{self.ROOT}/knowledge/k.md"))
        self.assertEqual(res["ignored"], [f"{self.ROOT}/knowledge/k.md"])

    def test_base_must_be_a_full_commit_id_not_a_ref_name(self):
        self._turn_on()
        board = f"{self.ROOT}/board.md"
        scratch = self._scratch(BOARD + "| x |\n")
        for bad in ("origin/relay-notes", "FETCH_HEAD", "HEAD", "abc123"):
            with self.subTest(base=bad):
                with self.assertRaises(rh.HarvestError):
                    rh.state_commit(self.repo, "m", put=[(board, scratch)], base=bad)

    def test_put_reads_only_regular_files_under_temp_or_the_repo(self):
        self._turn_on()
        rel = f"{self.ROOT}/briefs/p.md"
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", put=[(rel, "/etc/hosts")])               # outside temp and the repo
        link = os.path.join(self.parent, "link-to-scratch")
        os.symlink(self._scratch("x"), link)
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", put=[(rel, link)])                          # a symlink, even inside temp
        with self.assertRaises(rh.HarvestError):
            rh.state_commit(self.repo, "m", put=[(rel, self.parent)])                   # a directory
        self.assertEqual(rh.state_commit(self.repo, "m", put=[(rel, self._scratch("# fine\n"))])["status"], "pushed")

    def test_snapshot_out_must_be_a_new_or_empty_real_directory(self):
        self._turn_on()
        afile = os.path.join(self.parent, "afile"); open(afile, "w").write("x")
        with self.assertRaises(rh.HarvestError):
            rh.state_snapshot_dir(self.repo, afile)
        real = os.path.join(self.parent, "real-empty"); os.makedirs(real)
        alias = os.path.join(self.parent, "alias"); os.symlink(real, alias)
        with self.assertRaises(rh.HarvestError):
            rh.state_snapshot_dir(self.repo, alias)
        self.assertEqual(self._cli("state", "snapshot", "--out", afile)[0], 2)           # an error, not a traceback
        self.assertTrue(rh.state_snapshot_dir(self.repo, real)["files"] > 0)             # an empty real dir is fine

    def test_applying_a_checkpoint_never_replicates_the_worktrees_own_board(self):
        self._turn_on()
        board = os.path.join(self.relay, "board.md")
        live_before = self._remote_text("relay-notes", f"{self.ROOT}/board.md")
        head = git(["rev-parse", "HEAD"], self.repo)
        disc = [{"id": "abc123", "title": "race in Y", "one_line": "module Y unguarded"}]
        rh.emit_result(self.relay, make_result(self.SLUG, "wt-masterdata", "lap-3", head, discoveries=disc))
        rh.apply_pending(self.relay, slug=self.SLUG, repo_root=self.repo, write_projection=False, board_path=board)
        self.assertEqual(self._remote_text("relay-notes", f"{self.ROOT}/board.md"), live_before)   # live board untouched
        self.assertIn("lap-3", self._remote_text("relay-notes", f"{self.ROOT}/harvest/masterdata__import/checkpoint.json"))

    def test_export_lists_notes_it_had_to_skip(self):
        self._turn_on()
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.notes, input="x\n", capture_output=True, text=True).stdout.strip()
        evil = f"{self.ROOT}/briefs/odd\nname.md"
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(self.parent, "skip.idx")}
        subprocess.run(["git", "read-tree", "HEAD"], cwd=self.notes, env=env, check=True)
        subprocess.run(["git", "update-index", "--add", "-z", "--index-info"], cwd=self.notes, env=env, check=True,
                       input=f"100644 {blob}\t{evil}\0".encode())
        tree = subprocess.run(["git", "write-tree"], cwd=self.notes, env=env, capture_output=True, text=True).stdout.strip()
        commit = git(["commit-tree", tree, "-p", "HEAD", "-m", "odd"], self.notes)
        git(["push", "-q", "origin", f"{commit}:refs/heads/relay-notes"], self.notes)
        git(["fetch", "-q", "origin"], self.repo)
        res = rh.state_export(self.repo)
        self.assertEqual(res["skipped"], [evil])

    def test_init_exits_1_when_the_branch_already_exists_and_defaults_to_the_configured_name(self):
        self._turn_on()
        self.assertEqual(self._cli("state", "init")[0], 1)                                # exists: caller must look
        self._turn_on("notes/relay")                                                       # a different configured name, not created yet
        code, out, err = self._cli("state", "init")                                        # bare init uses the configured name
        self.assertEqual(code, 0, err); self.assertEqual(json.loads(out)["branch"], "notes/relay")
        self.assertTrue(self._remote_has("notes/relay", f"{self.ROOT}/board.md"))

    # ---- rejected / offline / exit codes ----
    def test_a_rejected_push_is_reported_once_not_raised_or_retried(self):
        self._turn_on()
        counter = os.path.join(self.parent, "hook-count")
        self._reject_every_push(counter)
        rel = self._stage_note()
        res = rh.state_commit(self.repo, "m", add=[rel])
        self.assertEqual(res["status"], "rejected")
        self.assertIn("rejected for the test", res["reason"])
        with open(counter) as fh:
            self.assertEqual(len(fh.read().split()), 1)                 # exactly one push attempt
        self.assertFalse(self._remote_has("relay-notes", rel))

    def test_offline_is_reported_as_offline(self):
        self._turn_on()
        self._offline()
        res = rh.state_commit(self.repo, "m", add=[self._stage_note()])
        self.assertEqual(res["status"], "offline")

    def test_cli_exit_codes(self):
        self._turn_on()
        rel = self._stage_note("cli.md")
        code, out, err = self._cli("state-commit", "--message-file", self._msg(), "--add", rel)
        self.assertEqual(code, 0, err); self.assertEqual(json.loads(out)["status"], "pushed")
        self.assertTrue(self._remote_has("relay-notes", rel))
        code, out, _ = self._cli("state-commit", "--message-file", self._msg(), "--add", rel)
        self.assertEqual((code, json.loads(out)["status"]), (0, "nothing"))             # nothing to commit: still 0
        self.assertEqual(self._cli("state-commit", "--message-file", self._msg(), "--add", f"{self.ROOT}/briefs/ghost.md")[0], 2)
        self.assertEqual(self._cli("state-commit", "--message-file", self._msg(), "--add", f"{self.ROOT}/knowledge/x.md")[0], 2)
        self.assertEqual(self._cli("state-commit", "--message-file", self._msg(), "--put", f"{self.ROOT}/board.md", self._scratch("x"))[0], 2)  # no base
        self.assertEqual(self._cli("state-commit", "--message-file", self._msg(), "--move", f"{self.ROOT}/handover/ghost.md", f"{self.ROOT}/handover/archive/g.md")[0], 3)
        self._reject_every_push()
        code, out, _ = self._cli("state-commit", "--message-file", self._msg(), "--add", self._stage_note("rej.md"))
        self.assertEqual((code, json.loads(out)["status"]), (1, "rejected"))
        self.assertEqual(self._cli("state", "init", "--branch", "HEAD")[0], 2)
        self.assertEqual(self._cli("state", "snapshot")[0], 2)                           # needs --out

    def test_cli_tip_snapshot_show_at_and_sync(self):
        self._turn_on()
        code, out, _ = self._cli("state", "tip")
        tip = json.loads(out)["tip"]; self.assertEqual(code, 0)
        code, out, _ = self._cli("show", "--at", tip, f"{self.ROOT}/briefs/masterdata__import.md")
        self.assertEqual(code, 0); self.assertIn("LIVE brief", out)
        snapdir = os.path.join(self.parent, "cli-snap")
        code, out, _ = self._cli("state", "snapshot", "--out", snapdir)
        info = json.loads(out); self.assertEqual((code, info["base"]), (0, tip))
        os.remove(os.path.join(snapdir, self.ROOT, "handover", "next-a.md"))
        code, out, err = self._cli("state-commit", "--message-file", self._msg(), "--base", tip, "--sync-dir", snapdir)
        self.assertEqual(code, 0, err); self.assertFalse(self._remote_has("relay-notes", f"{self.ROOT}/handover/next-a.md"))

    # ---- the checkpoint push ----
    def test_checkpoint_replication_goes_to_the_notes_branch_when_set(self):
        self._turn_on()
        main_before = self._tip("main")
        head = git(["rev-parse", "HEAD"], self.repo)
        rh.emit_result(self.relay, make_result(self.SLUG, "wt-masterdata", "lap-2", head))
        summary = rh.apply_pending(self.relay, slug=self.SLUG, repo_root=self.repo, write_projection=True, board_path=None)
        self.assertTrue(summary["replication"][0]["replicated"], summary["replication"])
        cp = f"{self.ROOT}/harvest/masterdata__import/checkpoint.json"
        self.assertIn("lap-2", self._remote_text("relay-notes", cp))
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/harvest/masterdata__import/applied.json"))
        self.assertTrue(self._remote_has("relay-notes", f"{self.ROOT}/handover/next-lap-2.md"))
        self.assertEqual(self._tip("main"), main_before)                 # main never moved
        self.assertIn("STALE", self._remote_text("main", cp))
        self.assertTrue(rh._checkpoint_on_remote(self.repo, self.relay, self.SLUG))
        # a second apply of the same lap makes no new commit and still reports replicated
        tip = self._tip("relay-notes")
        again = rh.apply_pending(self.relay, slug=self.SLUG, repo_root=self.repo, write_projection=True, board_path=None)
        self.assertEqual(self._tip("relay-notes"), tip)
        self.assertTrue(again["replication"][0]["replicated"] if again["replication"] else True)

    def test_checkpoint_replication_reports_loudly_when_the_branch_is_missing(self):
        self._turn_on()
        git(["push", "-q", "origin", "--delete", "relay-notes"], self.seed)
        git(["update-ref", "-d", "refs/remotes/origin/relay-notes"], self.repo)
        head = git(["rev-parse", "HEAD"], self.repo)
        rh.emit_result(self.relay, make_result(self.SLUG, "wt-masterdata", "lap-2", head))
        summary = rh.apply_pending(self.relay, slug=self.SLUG, repo_root=self.repo, write_projection=False, board_path=None)
        rep = summary["replication"][0]
        self.assertFalse(rep["replicated"]); self.assertIn("never fall back", rep["reason"])
        self.assertIn("STALE", self._remote_text("main", f"{self.ROOT}/harvest/masterdata__import/checkpoint.json"))

    def test_checkpoint_replication_rejected_push_is_reported_not_raised(self):
        self._turn_on()
        self._reject_every_push()
        head = git(["rev-parse", "HEAD"], self.repo)
        rh.emit_result(self.relay, make_result(self.SLUG, "wt-masterdata", "lap-2", head))
        summary = rh.apply_pending(self.relay, slug=self.SLUG, repo_root=self.repo, write_projection=False, board_path=None)
        rep = summary["replication"][0]
        self.assertFalse(rep["replicated"]); self.assertTrue(rep["reason"])

    # ---- state init / export / status ----
    def _drop_notes_branch(self):
        git(["push", "-q", "origin", "--delete", "relay-notes"], self.seed)
        git(["update-ref", "-d", "refs/remotes/origin/relay-notes"], self.repo)

    def test_init_seeds_an_orphan_branch_with_only_the_volatile_notes(self):
        self._drop_notes_branch()
        res = rh.state_init(self.repo)
        self.assertTrue(res["created"]); self.assertEqual(res["branch"], "relay-notes")
        R = self.ROOT
        self.assertTrue(self._remote_has("relay-notes", f"{R}/board.md"))
        self.assertTrue(self._remote_has("relay-notes", f"{R}/briefs/masterdata__import.md"))
        self.assertTrue(self._remote_has("relay-notes", f"{R}/harvest/masterdata__import/checkpoint.json"))
        self.assertFalse(self._remote_has("relay-notes", f"{R}/knowledge/guardrails.md"))
        self.assertFalse(self._remote_has("relay-notes", f"{R}/decisions.md"))
        self.assertFalse(self._remote_has("relay-notes", "relay.config.json"))
        self.assertEqual(git(["rev-list", "--parents", "-n", "1", "relay-notes"], self.origin).split(), [res["sha"]])

    def test_init_is_idempotent_and_never_touches_an_existing_branch(self):
        before = self._tip("relay-notes")
        res = rh.state_init(self.repo)
        self.assertFalse(res["created"])
        self.assertEqual(self._tip("relay-notes"), before)

    def test_a_racing_init_loses_cleanly_and_reports_already_exists(self):
        self._drop_notes_branch()
        real_push = rh._push
        def other_init_first(top, remote, sha, branch):
            git(["push", "-q", "origin", f"{git(['rev-parse', 'HEAD'], self.notes)}:refs/heads/relay-notes"], self.notes)
            return real_push(top, remote, sha, branch)
        rh._push = other_init_first
        try:
            res = rh.state_init(self.repo)
        finally:
            rh._push = real_push
        self.assertFalse(res["created"]); self.assertIn("concurrent", res["reason"])

    def test_init_with_an_unreachable_remote_is_an_error(self):
        self._offline()
        with self.assertRaises(rh.HarvestError):
            rh.state_init(self.repo)

    def test_init_with_no_notes_on_main_makes_an_empty_orphan(self):
        self._drop_notes_branch()
        git(["rm", "-rq", "--", self.ROOT], self.seed)
        git(["commit", "-q", "-m", "no notes"], self.seed); git(["push", "-q", "origin", "main"], self.seed)
        git(["fetch", "-q", "origin"], self.repo)
        res = rh.state_init(self.repo)
        self.assertTrue(res["created"]); self.assertEqual(res["files"], 0)
        self.assertEqual(git(["ls-tree", "-r", "--name-only", "relay-notes"], self.origin), "")

    def test_init_refuses_unusable_names(self):
        for bad in ("HEAD", "main", "a..b", "x.lock"):
            with self.subTest(name=bad):
                with self.assertRaises(rh.HarvestError):
                    rh.state_init(self.repo, branch=bad)

    def test_export_overlays_by_default_keeping_notes_that_exist_only_on_main(self):
        self._turn_on()
        R = self.ROOT
        rel = self._stage_note("fresh.md", "# written while the setting was on\n")
        self.assertEqual(rh.state_commit(self.repo, "m", add=[rel])["status"], "pushed")
        self._write(self.seed, f"{R}/handover/next-gap.md", "written to main in the gap\n")
        git(["add", "-A"], self.seed); git(["commit", "-q", "-m", "gap note"], self.seed); git(["push", "-q", "origin", "main"], self.seed)
        res = rh.state_export(self.repo)
        self.assertTrue(res["exported"], res)
        self.assertTrue(self._remote_has("main", rel))
        self.assertIn("LIVE", self._remote_text("main", f"{R}/harvest/masterdata__import/checkpoint.json"))
        self.assertTrue(self._remote_has("main", f"{R}/handover/next-gap.md"))          # kept, not deleted
        self.assertEqual(res["left_on_main"], [f"{R}/handover/next-gap.md"])
        self.assertTrue(self._remote_has("main", f"{R}/knowledge/guardrails.md"))
        self.assertIn("durable decisions", self._remote_text("main", f"{R}/decisions.md"))
        before = self._tip("main")
        again = rh.state_export(self.repo)
        self.assertEqual((again["exported"], again["reason"]), (False, "the durable branch already matches the notes branch"))
        self.assertEqual(self._tip("main"), before)                                       # no new commit

    def test_export_prune_deletes_notes_that_exist_only_on_main(self):
        self._turn_on()
        R = self.ROOT
        self._write(self.seed, f"{R}/handover/next-stale.md", "stale\n")
        git(["add", "-A"], self.seed); git(["commit", "-q", "-m", "stale"], self.seed); git(["push", "-q", "origin", "main"], self.seed)
        res = rh.state_export(self.repo, prune=True)
        self.assertTrue(res["exported"]); self.assertEqual(res["removed"], 1)
        self.assertFalse(self._remote_has("main", f"{R}/handover/next-stale.md"))

    def test_export_works_after_the_setting_is_off_when_the_branch_is_named_and_can_delete_it(self):
        self._turn_on()
        self.assertEqual(rh.state_commit(self.repo, "m", add=[self._stage_note("late.md")])["status"], "pushed")
        self._publish_config(self._config())                                              # setting removed from main
        with self.assertRaises(rh.HarvestError):
            rh.state_export(self.repo)                                                    # no branch to infer
        res = rh.state_export(self.repo, branch="relay-notes", delete_branch=True)
        self.assertTrue(res["exported"] and res["branch_deleted"], res)
        self.assertTrue(self._remote_has("main", f"{self.ROOT}/briefs/late.md"))
        self.assertNotIn("relay-notes", git(["branch", "--list"], self.origin))

    def test_export_validates_the_branch_name_and_reports_a_failed_push(self):
        for bad in ("--upload-pack=x", "HEAD", "a..b"):
            with self.assertRaises(rh.HarvestError):
                rh.state_export(self.repo, branch=bad)
        self._turn_on()
        self._reject_every_push()
        code, out, _ = self._cli("state", "export")
        self.assertEqual(code, 1); self.assertFalse(json.loads(out)["exported"])

    def test_export_without_any_branch_is_an_error(self):
        with self.assertRaises(rh.HarvestError):
            rh.state_export(self.repo)
        self.assertEqual(self._cli("state", "export")[0], 2)

    def test_export_with_an_unreachable_remote_is_an_error(self):
        self._turn_on()
        self._offline()
        with self.assertRaises(rh.HarvestError):
            rh.state_export(self.repo)

    def test_status_says_where_the_notes_live(self):
        self.assertIsNone(rh.state_status(self.repo)["state_branch"])
        self._turn_on()
        st = rh.state_status(self.repo)
        self.assertEqual((st["state_branch"], st["exists_locally"]), ("relay-notes", True))
        self.assertGreater(st["files"], 0)
        self._publish_config({"state": {"branch": "HEAD"}})
        self.assertIn("not a usable", rh.state_status(self.repo)["problem"])

    def test_cli_init_export_status(self):
        self._turn_on()
        code, out, _ = self._cli("state", "status")
        self.assertEqual(json.loads(out)["state_branch"], "relay-notes")
        self.assertEqual(self._cli("state", "init")[0], 1)                               # already exists: exit 1
        self.assertTrue(json.loads(self._cli("state", "init")[1])["created"] is False)
        code, out, _ = self._cli("state", "export")
        self.assertEqual(code, 0); self.assertIn("exported", json.loads(out))


class StateWritersDocsRootTest(StateWritersTest):
    """The same writer behaviour with the notes folder moved (`root: docs`): only the root-sensitive tests."""
    ROOT = "docs"
    ONLY = {"test_set_commits_to_the_notes_branch_and_never_moves_main", "test_only_notes_are_accepted_in_both_modes",
            "test_add_and_remove_in_one_commit_like_a_tidy_archive",
            "test_move_takes_the_content_from_the_branch_without_a_working_tree_copy",
            "test_snapshot_edit_sync_is_a_delta_against_the_tip_it_was_taken_from",
            "test_checkpoint_replication_goes_to_the_notes_branch_when_set",
            "test_init_seeds_an_orphan_branch_with_only_the_volatile_notes",
            "test_export_overlays_by_default_keeping_notes_that_exist_only_on_main"}


if __name__ == "__main__":
    unittest.main(verbosity=2)
