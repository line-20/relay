---
description: Generate a cold-start handover for the next phase, commit it where Relay's notes live (main, or state.branch), and print a compact terminal summary
argument-hint: "[optional focus, e.g. 'health monitoring metering']"
allowed-tools: Bash(gh pr view:*), Bash(relay-gh.mjs pr view:*), Bash(git log:*), Bash(git status:*), Bash(git diff:*), Bash(git branch:*), Bash(git fetch:*), Bash(git read-tree:*), Bash(git add:*), Bash(git write-tree:*), Bash(git commit-tree:*), Bash(git push:*), Bash(git show:*), Bash(git ls-tree:*), Bash(git checkout:*), Bash(git rev-parse:*), Bash(git worktree:*), Bash(date:*), Bash(mkdir:*), Bash(mktemp:*), Bash(rm:*), Bash(ls:*), Bash(python3:*), Bash(sed:*), Bash(cat:*), Bash(cp:*), Bash(find:*), Bash(mv:*), Read, Write, Edit, ExitWorktree
---

## Usage
`/relay:handover [focus]` — also `/rlh` (bare, no prefix) and `/relay:rlh`

| Argument | Effect |
|---|---|
| `<focus>` | What the next phase should plan around — "health monitoring metering" |
| *(empty)* | Infers the next item from the board |

**Any command also takes** `small`·`medium`·`large` (session size) · `terse`·`verbose` (how much Relay narrates) · `plain`·`informed`·`expert` (terminal depth) · `ask`·`challenge`·`solo` (who decides) — per-call, winning over `relay.config.local.json` ([[conventions]]). **Reads config:** `tidy.level` (prune + trim ride along).

> **`?` prints this and stops.** If `$ARGUMENTS` is exactly `?`, `help`, `--help` or `-h`, print the
> signature line, the argument table and the words/config line above — verbatim, nothing else, not
> even this note — then **STOP**: no tools, no preamble, no action. `/relay:help <command>` prints
> the same thing.

> **Output** ([[conventions]]): honour `verbosity` (a per-call `terse`/`verbose` word in `$ARGUMENTS`, else `relay.config.local.json` `.verbosity`, else `normal`) — at **terse**, emit only STOP-gate questions and the final landing, no narration or intermediate recaps. Honour `audience` (a per-call `plain`/`informed`/`expert` word in `$ARGUMENTS`, else `relay.config.local.json` `.audience`, else unset) — how much depth surfaces in your **terminal** output; it never thins a **written artifact** (brief, report, ADR, handover), which always keeps full depth. `plain` = executive summary: the decisions and what you need from the user, minimal jargon; `informed` = lead with the decisions and what changed, keep the corrections and open questions that need the user, defer exhaustive evidence/`file:line` tables to the artifact; `expert` = full depth in the terminal too; unset ⇒ today’s default (no shaping). Never drop a STOP-gate question or the decision itself. Render every list (candidates / findings / plan rows) as a **GFM markdown table**, never stacked `Field: value` records or ASCII-rule separators; keep cells terse, overflow to numbered footnotes.

> **GitHub calls** go through `relay-gh.mjs` (Relay's `bin/`, on the Bash tool's PATH). It takes `gh`'s own
> arguments: on a laptop it simply runs `gh`; in a cloud session, where `gh pr`/`gh issue` are refused, it answers
> over REST. Not on PATH ⇒ `find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay-gh.mjs'`
> and run that with `node`. Exit `2` means it doesn't support that flag: say so, don't guess around it.

> **Run by the loop.** `/ship` calls this for you (Phase 6) at the end of a shipped session.
> Invoke it standalone only to hand off **mid-thread** — when you're stopping *without*
> shipping and want a cold session (`/continue`) to resume later.

Produce a self-contained prompt that a FRESH session — with no access to this
conversation — can act on immediately to begin the next phase, WITHOUT needing to
re-research the state of the project.

`$ARGUMENTS`, if present, is the focus or next target to plan around. If empty, infer the
next item from the roadmap/board.

> **Relay convention.** The durable records are `<root>/board.md` and
> `<root>/handover/next-*.md`, both on `main`. Run `/init` once if your repo
> doesn't have them yet.

**Resolve the Relay root first.** Durable state lives under a per-repo root — default `relay/`,
overridable via a `relay.config.json` at the repo root (`{ "root": "docs" }`). Resolve it once; read
every `<root>/…` path below relative to it. Absent config (or no `root` key) ⇒ `<root>` = `relay`,
so existing repos are unchanged.
```bash
ROOT="$(jq -r '.root // "relay"' relay.config.json 2>/dev/null || echo relay)"
```

## Step 0 — Finish-the-loop guard
Before generating anything, make sure you're not handing over mid-flow:

```bash
relay-gh.mjs pr view --json number,state,reviewDecision,url 2>/dev/null
```

- **No PR** (command empty/errors) → fine: a planning handover, or the work is already merged into main. Proceed.
- **state MERGED** → loop closed. Proceed.
- **state OPEN and the caller declared `parked`** (`/ship` gave up its merge-wait budget and says so: `$ARGUMENTS` contains `parked`) → handing over an open PR is the point. Skip the warning and the wait, and record `disposition: "parked"`. Only `/ship`'s give-up path passes this; a person typing `/handover` still gets the guard below.
- **state OPEN** → the loop isn't finished. Check `<root>/reviews/` for a report on this PR; if none, it's also unreviewed. WARN and STOP:
  `⚠ Handing over with PR #<n> still open (<reviewed | UNREVIEWED>): <url>. The flow expects it merged first.`
  Ask to either finish the loop (`/fix`, then merge) or reply "handover anyway" to continue. Wait for the answer.
- **state CLOSED (not merged)** → note it and ask the same way.

## Step 1 — Read the current state
1. `git branch --show-current`.
2. `git log --oneline -20`, then `git log --stat -5` — what landed recently.
3. `git status` and `git diff HEAD` — work in flight (staged, unstaged, untracked).
4. Read `<root>/board.md` — the front-door index. Identify **which board item** this session advanced (its `track/slug`) and which item comes next. The board's **Open threads** table, not "newest file", is the source of truth for what's in flight.
5. Read `<root>/roadmap.md` (if present) for the detailed narrative behind that item.
6. Read the handover the board links from *this* item (its "Latest handover" cell), if any, so you continue that thread rather than whatever file is newest by timestamp.
7. Draw on what you know from THIS session — decisions made, dead-ends hit, things deliberately deferred, things half-done — that git alone wouldn't reveal. This is the most valuable input. Do not skip it.

## Step 2 — Decide the next objective
- Name the board item (`track/slug`) the next session should pick up — an existing one, or a new slug you add to the right track.
- Ground it in the roadmap/brief: name the specific next phase/task and quote the relevant line(s).
- If `$ARGUMENTS` was given, plan around that, but still locate it on the board.
- If what comes next is ambiguous, say so in Open Questions rather than guessing silently.

## Step 3 — Write the handover (verbose is fine here)
This file is the durable record — be as detailed as it needs to be. It must STAND ALONE:
the next session has the repo's `CLAUDE.md` but no chat history.
- Refer to everything by path (and line where useful), never "the file we just edited".
- State decisions and their rationale explicitly — don't assume they're remembered.
- Front-load the research you just did so the next session doesn't repeat it.
- Pointers over dumps. Concrete.

`mkdir -p <root>/handover`, capture the timestamp once with `TS=$(date +%Y-%m-%d-%H%M)`
(reuse it in Steps 4–5), and write to `<root>/handover/next-$TS.md` using EXACTLY this
structure:

---
generated: <YYYY-MM-DD HH:MM>
branch: <branch>
item: <track/slug — the board item this thread belongs to>
phase: <roadmap phase/milestone>
---

# Handover: <next objective in a few words>

## Where we are
<2–3 sentences: the project, the current milestone, the immediate goal. Enough to orient cold.>

## What just landed
<Bullets. The last completed unit(s) of work with commit hashes / file paths. Include decisions or trade-offs that aren't obvious from the code.>

## In flight
<Uncommitted / half-done work, by path: what's done, what remains. "None — tree is clean." if so.>

## Next objective
<The next phase/task, grounded in the roadmap/brief (quote the relevant line). A goal, not a vague area.>

## Context you need (so you don't re-research)
<Key files and their roles FOR THIS TASK. Prior decisions, conventions, and gotchas that bear on the next chunk specifically. Not a tour of the repo.>

## Start here
<The first 2–4 concrete actions, specific enough to begin without exploration.>

## Done when
<Crisp done-criteria for this chunk. And the scope edges — what NOT to touch.>

## Open questions
<Anything unresolved the next session should decide or ask the user about. "None." if there are none.>

## Step 4 — Replicate the resume checkpoint (first), then commit the handover
Two durable records land on the notes branch this step (**`main`**, unless the project set `state.branch`, which `relay_harvest.py state-branch` prints): the structured **resume checkpoint** (so a fresh
clone on another machine/phone resumes with no access to this worktree) and the human-readable
**handover** + `<root>/board.md`. The checkpoint goes **first** — the handover is a projection of
it, so the notes branch should never advertise a handover whose checkpoint hasn't landed. Both go there
with no branch and no PR, without switching branches or disturbing your working tree. (With
`state.branch` set, nothing in this step touches `main`, so a merge queue is never disturbed.)

### 4a — Emit + apply the checkpoint
The checkpoint carries exactly the resume state you just wrote in Step 3 — the next objective, the
in-flight state, the scope edges, the open questions — as structured JSON the resume side reads
first (`/continue` → `relay_harvest.py resume`). Hand a harvest **result** built from that same
content to the runtime; it writes the canonical `<root>/harvest/<slug>/checkpoint.json` and pushes it
to the notes branch (`origin/main` by default) via a temp index built from the freshly-fetched remote tip — so this works from
**this worktree** (no reaching into the main checkout) and never touches any working tree, index, or
local branch.

**Security — build the result with the Write tool, never in the shell.** The result's free-text
fields (next objective, scope edges, open questions) are handover prose that can quote external
material. Do **not** interpolate them into a bash command (an unquoted heredoc or a `--arg` value
still lets `$(…)`/backticks in that text execute). Instead **use the Write tool** to write the JSON to
a scratch file — its content is data, never shell-evaluated — then let a static bash command read it.

Fill the fields from the handover you just wrote (`$SLUG` = the `item:` slug; `$TS` from Step 3,
reused as the opaque `lap_id`):
- `disposition`: `"merged"` if Step 0 found the PR MERGED or already on main; `"parked"` if handing
  over mid-thread (an OPEN PR you chose to hand over anyway).
- `resume_delta.next_slice`: the "Next objective", one line. `.in_flight`: `"clean"` if the tree is
  clean, else a list of `{ "path": "...", "state": "remaining" }`. `.scope_edges` / `.open_questions`:
  the "Done when" scope edges and the Open Questions, as string lists. `.stage`: the `phase:`.
- `references.head_sha`: the current `git rev-parse HEAD`. Carry **no** provider/session id — durable
  state is provider-neutral (the runtime rejects `session_id`/`provider` at any depth).

Write the result JSON (Write tool) to a scratch path — e.g. your session scratchpad, or
`<root>/harvest/.pending-result.json` — as an object shaped exactly like:
```json
{ "harvest_version": 1, "lap_id": "<$TS>", "work_item": "<$SLUG>",
  "disposition": "merged",
  "resume_delta": { "next_slice": "…", "in_flight": "clean",
                    "scope_edges": ["…"], "open_questions": ["…"], "stage": "…" },
  "references": { "head_sha": "<$HEAD_SHA>" } }
```
Then emit + apply in this worktree (static command — no free text on the command line). The runtime
ships in the plugin's `bin/`, so it's on PATH once Relay is installed; resolve it portably (installed →
plugin cache → this repo's own source) and invoke via `python3`:
```bash
SLUG="<track/slug from the handover's item: frontmatter>"
RH="$(command -v relay_harvest.py 2>/dev/null)"
[ -z "$RH" ] && RH="$(find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay_harvest.py' 2>/dev/null | sort -V | tail -1)"
[ -z "$RH" ] && RH="plugins/relay/bin/relay_harvest.py"   # running from Relay's own checkout
python3 "$RH" emit < <scratch-result.json>
python3 "$RH" apply --slug "$SLUG" \
  --no-projection --no-board          # /handover authors its own richer handover and owns board.md
rm -f <scratch-result.json>
```

Read the `apply` summary's `replication[0]`: `replicated: true` means the checkpoint is on
the remote notes branch — cross-device resume is live for this thread. `committed: true, replicated: false`
means the commit was built but the push didn't land (offline, or a sibling advanced the remote
between the fetch and the push) — nothing local changed, so the next lifecycle run rebuilds from a
fresh fetch and re-pushes (self-heal). `committed: false` with a `reason` is a no-op (offline fetch,
or no remote branch yet) — also non-fatal. In every case resume falls back to the Markdown handover
exactly as before, so **never let a checkpoint outcome block the handover push below** — the handover
is the floor, the checkpoint is the upgrade. Note a non-`true` result in Step 5.

### 4b — Commit the handover + board
Each Bash call is a fresh shell, so every block below resolves `$RH` itself and uses literal values (`<TS>` from
Step 3, `<track/slug>` from the `item:` frontmatter).

First note the tip you are about to read the board from, and read it at exactly that tip (the commit is built on
it, so a sibling's change in between is rejected, not overwritten):
```bash
RH="$(command -v relay_harvest.py 2>/dev/null)"
[ -z "$RH" ] && RH="$(find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay_harvest.py' 2>/dev/null | sort -V | tail -1)"
[ -z "$RH" ] && RH="plugins/relay/bin/relay_harvest.py"   # running from Relay's own checkout
python3 "$RH" state tip                                                      # prints {"branch": …, "tip": "<BASE>"}: note it
python3 "$RH" show --at <BASE> <root>/board.md > /tmp/relay-board-<TS>.md    # the board as of that tip
```
Edit **`/tmp/relay-board-<TS>.md`** (not the working tree's board, which may be a frozen leftover) for this
thread's item (`item:` slug from the frontmatter):
- Update its row in the **Open threads** table — set `Status`, `Owner`, and
  `Latest handover` → `handover/next-<TS>.md`. **`Owner` = `—` for a hand-off.**
  Writing a handover means you are RELINQUISHING the thread for a cold session to
  resume, so no live session owns it (the branch is still discoverable via the
  handover's `branch:` frontmatter). Only name a worktree/branch here when a
  *different* live session is actively on it — never your own, which you're ending;
  Owner = your own branch reads to `/continue` as "occupied" and blocks the pickup.
  Add the row if the item is new; if the item is now **done**, remove it from Open
  threads and add it to its track's ✅ Done line (a board with no **Tracks** section keeps no
  done lines: just drop the row, git and this handover hold the record).
- **One line per item.** `Detail` = what it is + what's next, **about 20 words**, plus links to its
  brief/notes. **Replace** the old text, never append to it: no PR history, review results or slice
  logs. That story belongs in the handover you just wrote, or in the brief. If the board links a
  **loose-ends** file, small leftovers of a shipped item go there as one line instead of a row; if
  it links an **icebox**, 💡 ideas go there.
- Keep edits minimal and surgical — one thread, one item.

Then commit the handover and the edited board onto the notes branch, built on `<BASE>`. The message goes in a
file, never on the command line:
```bash
RH="$(command -v relay_harvest.py 2>/dev/null)"
[ -z "$RH" ] && RH="$(find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay_harvest.py' 2>/dev/null | sort -V | tail -1)"
[ -z "$RH" ] && RH="plugins/relay/bin/relay_harvest.py"   # running from Relay's own checkout
MSG="$(mktemp)"; printf '%s\n' "docs(handover+board): <TS> — <track/slug>" > "$MSG"
python3 "$RH" state-commit --base <BASE> --message-file "$MSG" \
  --add "<root>/handover/next-<TS>.md" --put <root>/board.md /tmp/relay-board-<TS>.md
echo "exit: $?"; rm -f "$MSG" /tmp/relay-board-<TS>.md
```
It prints a JSON status (`status`, `branch`, `sha`, `reason`). If it lists `long_rows`, a row you wrote is a
story: check the full text is in the handover or brief, shorten the row, and commit again. Exit codes:
- `0` pushed (or nothing to commit).
- `1` the notes branch moved since you read it, or the remote is unreachable. Go back to `state tip`, re-read the
  board, **re-apply your one row to the fresh copy** and commit again (up to 3 attempts); then STOP and say so —
  the handover is untracked on this branch and the edit is just one row.
- `2` refused. If the message says `state.branch` is set but the branch is missing: **never create it from here
  and never fall back to `main`**; tell the user to run `relay_harvest.py state init`. Other refusals: show the message.
- `3` could not build the commit (git identity, a gitignored path…): show the message and STOP.

## Step 4.5 — Tidy the record (archive superseded notes, trim done rows)
`/handover` and `/review` mint a new file every session and the board keeps every row it ever
opened, so `<root>/handover/`, `<root>/reviews/` and *Open threads* all grow without bound. Since
you've just synced with the notes branch and are already committing there, do the housekeeping in the same
breath — nothing is deleted, git keeps full history, so this is always safe and reversible. **Skip
this step entirely if Step 4's push FAILED** (you're not synced with main; don't touch the record).

> This is the **per-lap subset** of `/tidy` — the same rules and the same worktree-safe commit,
> triggered here because a lap is exactly when the record goes stale. `/tidy` remains the fuller,
> recurring housekeeper (it also merges briefs and honours the Distilled invariant); run it on demand
> or on a schedule when the record needs more than this per-ship sweep.

```bash
TIDY_LEVEL="$(jq -r '.tidy.level // "standard"' relay.config.json 2>/dev/null || echo standard)"
TRIM_OP="$(jq -r '.tidy.ops.trim // "unset"' relay.config.json 2>/dev/null || echo unset)"
```

**PRUNE — always, unless `TIDY_LEVEL` is `none`.** The rule is "keep only what's still live":
- **Handovers** — the board's *Open threads* table is the source of truth. Archive every
  `<root>/handover/next-*.md` on the notes branch whose basename is **not** linked from `<root>/board.md`
  (the one you just wrote IS linked, so it stays). Keep the ones the board still points at.
- **PR reviews** — a review doc is consumed at merge time. Keep the **20 most recent**
  `<root>/reviews/*.md` (`tidy.retention.reviews`) and archive the rest.

**TRIM — the done rows, gated by level.** Apply `/tidy`'s TRIM rule exactly (it is canonical there,
Step 4): a ✅ row leaves *Open threads* and collapses to a one-line `✅ Done: <slug>` entry on its
track (dropped outright on a board with no Tracks section), while a **near-done tail** — shipped with
one loose end — **stays** an Open-threads row, or moves to the loose-ends file if the board links one. Every
KEEP-live guard still applies: never touch a row whose topic is owned by a live worktree, is ⚙/🔍,
is locked, or is still open/queued. What the level decides is only whether you **apply** or **say**:

| `TIDY_LEVEL` | Behaviour |
|---|---|
| `none` | skip Step 4.5 altogether |
| `lean` | prune only — then **report** what trim would clear, and stop there |
| `standard` (default) | prune + **apply** trim in this same commit |
| `full` | as `standard`; brief merges still belong to `/tidy`, which can auto-apply them |

**First run in a repo asks once — STOP.** When trim is eligible (`standard`/`full`) and `TRIM_OP` is
`unset`, the owner has never been asked. Report the count and the board's size and ask:

> `13 rows on the board are done (board: 127 KB). Trim them from now on?`

On **yes**, surgically merge `"trim": true` into `.tidy.ops` in `relay.config.json` (preserve every
other key — the merge pattern `/init` uses), include the config change in this commit, and apply. On
**no**, write `"trim": false` the same way and skip. Either answer is remembered, so this gate fires
once per repo and never again — an owner who wants it automatic from the start can set
`tidy.ops.trim` ahead of time and is never asked at all. An explicit `true`/`false` always wins over
the level preset.

Do it on the notes branch with the same runtime as Step 4, from a **snapshot** (the checkout's own `<root>/` may be
a frozen leftover): `python3 "$RH" state snapshot --out "$(mktemp -d)"` (resolve `$RH` as in Step 4; it prints
`dir` and `base`: note both). Inside `<dir>/<root>/` do the moves — `mv` unlinked handovers into
`handover/archive/`, over-retention reviews into `reviews/archive/` — and edit `board.md` for the trim, then commit
everything as **one** housekeeping commit, a delta against `<base>`:
`MSG="$(mktemp)"; printf '%s\n' "chore(handover): housekeeping" > "$MSG"; python3 "$RH" state-commit --sync-dir <dir> --message-file "$MSG"` (pass the snapshot directory itself; message in a file; exit codes
as in Step 4: on `1` take a fresh snapshot and redo the moves, up to 3 attempts, then STOP). If nothing
qualifies, skip the commit. Report one line naming each op that did something
(e.g. "archived 3 handovers, 5 reviews · trimmed 13 done rows") or say "nothing to archive".

## Step 5 — Print a COMPACT terminal summary
Do NOT paste the full handover into the terminal. Print only a short summary plus the
open questions:

```
📋 Handover → <root>/handover/next-$TS.md   (pushed to <notes branch>: <short-sha>)
   Item:   <track/slug>  →  <new status on the board>
   Next:   <next objective, one line>
   Landed: <what just landed, one line>
   Resume: <checkpoint on the notes branch ✓ — resumable on any device | built, push pending (self-heals next lap) | not replicated (offline)>
```

The `Resume:` line reflects Step 4a's `replication[0]` — `✓` when `replicated: true`. If it wasn't
replicated, say so plainly (the handover still works; only the structured cross-device resume is
degraded to the Markdown fallback until a later lap re-pushes).

Then print the Open Questions IN FULL — these need attention before the next session:

```
❓ Open questions:
   - <question 1>
   - <question 2>
```

If there are none, print `❓ Open questions: none.`
If the push failed in Step 4, replace the `(pushed to <notes branch>: …)` note with
`(NOT pushed — commit it yourself)` and say why.

Finally, print the **ready-to-paste continuation line** as the very last thing —
the exact command the next session runs, carrying this handover's real path so the
cold session picks up *this* thread with no hunting:
`→ Next session (after /clear): /rlc <root>/handover/next-$TS.md`

Emit the literal path (e.g. `/rlc relay/handover/next-2026-08-22-0821.md`), never the
`<root>`/`$TS` placeholders. If Step 4's push FAILED, still print the line — the file
exists locally — but add ` (commit it first)` so the cold session isn't reading
a handover that never shipped.

## Step 6 — Leave a clean tree and release the worktree
End the session with **nothing stray left behind** — no orphaned handover file, no
half-written board, no worktree lock blocking the next `/continue`. This part regularly
gets skipped, so do it explicitly.

**Only if Step 4's push SUCCEEDED** (the notes branch now holds both files — the durable copy
`/continue` reads), clean the local working tree of the now-redundant artifacts:

```bash
rm -f "<root>/handover/next-$TS.md"                        # committed to the notes branch via the temp index, but still UNTRACKED here
rm -f "<root>/harvest/<slug>/checkpoint.json" "<root>/harvest/<slug>/applied.json"  # Step 4a wrote these here; they're on the notes branch now, untracked in this worktree
git checkout HEAD -- <root>/board.md 2>/dev/null || true    # restore the branch's board (idempotent with Step 4)
git status --porcelain                                    # expect EMPTY
```

If `git status --porcelain` is empty, the tree is clean. **If anything *else* is stray,
report it and STOP — do NOT auto-delete unrelated work** (a parallel session may be mid-flight).

**If the push FAILED, skip the cleanup entirely** — those files are the only copy. Leave
them, keep the worktree, and the user will commit them.

**In a cloud session (`[ "$CLAUDE_CODE_REMOTE" = true ]`) there is no worktree to release**, so skip the rest of this
step. Instead check that this branch's commits are pushed (`git log --oneline HEAD --not --remotes` prints nothing) and
push them if not: the container is temporary, and anything unpushed goes with it. If you can't push, say so.

Then release the worktree. **Worktrees are keyed to the topic, not the slice** — the tree is
long-lived and the slice-branch inside it rotates, so a merged slice does NOT mean "delete the
tree". Default to **keeping** it:
- **Loop closed** (this PR is MERGED, or there was no PR and the work is already on main; tree
  clean) → **keep the topic worktree** — the next `/next`/`/continue` on this topic will
  re-baseline it (`reset --hard origin/main`) and cut the next slice-branch. Just leave it clean
  and drop any lock so the next slice isn't blocked. With the native tool that means
  `ExitWorktree({ action: "keep" })` (NOT `"remove"`) — it returns you to the main checkout but
  leaves the tree on disk. Removing it only recreates the per-slice churn this design removed.
  **Only remove the tree if the topic itself is done** — no open or queued board item shares it,
  so nothing will reuse it. To remove: if THIS session *created* the tree via `EnterWorktree`,
  `ExitWorktree({ action: "remove" })` works (it refuses a dirty/unmerged tree). But a tree you
  **entered via `path`** (the reuse case) can only be *kept* by `ExitWorktree` — so there,
  `ExitWorktree({ action: "keep" })` then `git worktree remove <path>` from the **main checkout**
  (a bare `remove` refuses a dirty tree; don't `--force`).
- **In flight** (unmerged — you handed over mid-thread) → keep the worktree/branch's work
  but drop any lock so the next `/continue` isn't blocked. Board `Owner = —` alone is NOT
  enough — a concurrent-session guard keys off the live process, not the board text.

**Sibling worktrees — prune dead entries, REPORT the rest, never remove another session's.**
Other sessions may own live worktrees with uncommitted work, and a forced removal has no undo,
so this is report-only:
- `git worktree prune` — drops administrative entries for worktree dirs already deleted by
  hand. Safe; touches no live tree.
- Then, if any *other* worktree is **merged into main, clean, AND its topic is no longer live**
  on the board (nothing open/queued will reuse it), **name it and suggest the one-liner** to
  remove it (`git worktree remove <path>`) — but do NOT run it. **Do NOT flag a clean+merged tree
  whose topic is still live** — that's a resting topic tree waiting for its next slice, not an
  orphan. A dirty or unmerged sibling may be a live session's work; leave it and note only that
  it exists.

Then remind the user to `/clear` this session before the cold one runs `/continue`.
