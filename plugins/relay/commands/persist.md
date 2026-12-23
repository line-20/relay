---
description: Harvest what a lap produced back into the project's living knowledge — guardrails and the design system (as the extends overlay only), AI memory, and human-readable release notes. One fact, one home: a lesson promoted to a durable surface retires the memory it supersedes rather than leaving a second copy to drift. Sprawl-guarded on the lessons; every user-facing change earns a release note. Phase (j) — the step that makes the spiral compound.
argument-hint: "[pr-number or slug — the lap to harvest from; omit for the most recent merge]"
---

## Usage
`/relay:persist [pr-number | slug]` — also `/rlp` (bare, no prefix) and `/relay:rlp`

| Argument | Effect |
|---|---|
| `<pr-number>` / `<track/slug>` | The lap to harvest from |
| *(empty)* | The most recent merge |

**Any command also takes** `small`·`medium`·`large` (session size) · `terse`·`verbose` (how much Relay narrates) · `plain`·`informed`·`expert` (terminal depth) · `ask`·`challenge`·`solo` (who decides) — per-call, winning over `relay.config.local.json` ([[conventions]]). **Reads config:** `persist.level`, `persist.cadence`, `persist.kinds`, `paths.adr`, `paths.design-system`.

> **`?` prints this and stops.** If `$ARGUMENTS` is exactly `?`, `help`, `--help` or `-h`, print the
> signature line, the argument table and the words/config line above — verbatim, nothing else, not
> even this note — then **STOP**: no tools, no preamble, no action. `/relay:help <command>` prints
> the same thing.

> **Output** ([[conventions]]): honour `verbosity` (a per-call `terse`/`verbose` word in `$ARGUMENTS`, else `relay.config.local.json` `.verbosity`, else `normal`) — at **terse**, emit only STOP-gate questions and the final landing, no narration or intermediate recaps. Honour `audience` (a per-call `plain`/`informed`/`expert` word in `$ARGUMENTS`, else `relay.config.local.json` `.audience`, else unset) — how much depth surfaces in your **terminal** output; it never thins a **written artifact** (brief, report, ADR, handover), which always keeps full depth. `plain` = executive summary: the decisions and what you need from the user, minimal jargon; `informed` = lead with the decisions and what changed, keep the corrections and open questions that need the user, defer exhaustive evidence/`file:line` tables to the artifact; `expert` = full depth in the terminal too; unset ⇒ today’s default (no shaping). Never drop a STOP-gate question or the decision itself. Render every list (candidates / findings / plan rows) as a **GFM markdown table**, never stacked `Field: value` records or ASCII-rule separators; keep cells terse, overflow to numbered footnotes.

> **GitHub calls** go through `relay-gh.mjs` (Relay's `bin/`, on the Bash tool's PATH). It takes `gh`'s own
> arguments: on a laptop it simply runs `gh`; in a cloud session, where `gh pr`/`gh issue` are refused, it answers
> over REST. Not on PATH ⇒ `find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay-gh.mjs'`
> and run that with `node`. Exit `2` means it doesn't support that flag: say so, don't guess around it.

Close the lap by feeding what it produced back into the project's living knowledge, so the next lap
starts smarter — and so a human can see what shipped. This is phase (j), the compounding step. It
**never writes code**, and it produces **two kinds of output**, each with its own discipline:

- **Lessons — the *inward*, compounding knowledge.** Guardrails overlay, design system, AI memory.
  Harvested **selectively**, filtered by the "was it non-obvious, and will it recur?" test — a
  lesson worth keeping, never a transcript. `/refine` and the review specialists read these next lap,
  so a lesson persisted once is enforced for free forever after.
- **Release notes — the *outward* deliverable.** A human-readable summary of what this lap shipped,
  in user-benefit language. **This is NOT filtered by the non-obvious test** — every change a user
  would *notice* earns a note, even one that taught nothing. Gated instead on "would a user notice?"

> **What it writes, what it retires, and what it never writes.** Target surfaces are the **guardrails**
> overlay, the **design system**, **AI memory**, **release notes**, and — when the level enables them —
> **ADRs**, **procedures**, and **how-tos**. It is also the **only** command that removes an AI memory,
> and only ever the one **this lap superseded** by writing its content somewhere better (Steps 4–6) — a
> full retire lands automatically after that write; only a lossy **trim** whispers first (Step 5). For guardrails it only ever writes the **`extends` overlay** (the
> project's house rules) — **never a shipped baseline**. Establishing guardrails from scratch is
> `/guardrails`' job; `/persist` only grows the overlay. **Durable output lives OUTSIDE `<root>/`** (see
> [[conventions]] → *Persistence*) — `/persist` writes it to the project's docs tree via `paths.*`, so
> it outlives Relay.

## Step 0 — Resolve the root, the level, and the knowledge targets
```bash
ROOT="$(jq -r '.root // "relay"' relay.config.json 2>/dev/null || echo relay)"
GUARDRAILS="$(jq -r '.guardrails // empty | keys | join(",")' relay.config.json 2>/dev/null)"
LEVEL="$(jq -r 'if (.persist|type)=="object" then .persist.level else null end // "standard"' relay.config.json 2>/dev/null || echo standard)"
# durable destinations — new kinds default OUTSIDE root; legacy kinds keep their <root>/knowledge default
RELEASE_NOTES="$(jq -r '.paths["release-notes"] // empty' relay.config.json 2>/dev/null)"; : "${RELEASE_NOTES:=$ROOT/knowledge/release-notes.md}"
ADR_DIR="$(jq -r '.paths.adr // "docs/decisions"' relay.config.json 2>/dev/null)"
PROC_DIR="$(jq -r '.paths.procedures // "docs/procedures"' relay.config.json 2>/dev/null)"
HOWTO_DIR="$(jq -r '.paths["how-tos"] // "docs/how-tos"' relay.config.json 2>/dev/null)"
```
`GUARDRAILS` is the active dimensions whose overlays `/persist` may grow. **Empty ⇒ no guardrails
configured**: `/persist` can still write AI memory and release notes and can *offer* to seed a first
overlay, but it points at `/guardrails` for establishing a dimension — it won't invent one.

**`LEVEL` gates what this run is allowed to harvest** — the preset (a per-kind `persist.kinds` override
wins over it, e.g. `kinds.adr:false` at `full`):

| level | harvests |
|---|---|
| `none` | nothing — the codebase is the only deliverable (report and stop) |
| `lean` | AI memory + release notes only |
| `standard` (default) | guardrails overlay + design system + memory + release notes (today's harvest) |
| `full` | standard **+ ADRs + procedures + how-tos** |

Destinations: `RELEASE_NOTES` and the design-system/guardrails overlays keep their `<root>/knowledge/`
default when no `paths.*` relocates them (back-compat); the **new** kinds — ADRs (`ADR_DIR`), procedures
(`PROC_DIR`), how-tos (`HOWTO_DIR`) — default **outside** `<root>` in the project's docs tree.

## Step 1 — Identify the lap and gather the evidence
`$ARGUMENTS` names the lap — a PR number or a `track/slug`. If empty, take the **most recent merge**
(`git log --merges -1` / `relay-gh.mjs pr list --state merged --limit 1`). Gather everything the lap produced,
because the lessons live in the gap between what was planned and what actually shipped:
- The **diff** — what really changed (`relay-gh.mjs pr diff <n>` or `git diff` for the merged range).
- The **review report** — `<root>/reviews/pr-<n>-*.md`: its findings are the richest lesson source
  (a 🔴 that recurred, a fix pattern applied more than once). Read its *Refuted findings* too:
  a specialist that keeps getting refuted the same way is telling you the project has a pattern
  nobody has written down ("the tenant filter lives in the repository layer, not the query") —
  that's guardrail material, and writing it down stops the false finding recurring every lap.
- The **brief** — `<root>/briefs/<slug>.md`: its **Threat model**, the **alternatives it beat**, and
  any decision recorded mid-flight.
- The **handover(s)** for the thread, and `git log` for the work.

## Step 2 — Extract only the durable, non-obvious lessons
Apply **memory's test: was it non-obvious, and will it recur?** If the code, the git history, or an
existing doc already records it, it is **not** a lesson — skip it. Sprawl is the enemy of a knowledge
layer; a doc nobody trusts because it's bloated is worse than no doc. Look for:
- **A rule the review kept finding** — a 🔴/🟡 that appeared here and could reappear anywhere. It
  should become a guardrail rule so next lap's `/refine` and review catch it *up front*, not after.
- **A design pattern / component / token** the change introduced that belongs in the design system —
  generalising what `ui-ux-designer` already does for one design guide.
- **A security lesson** from the threat model or a security finding → the `security`/`privacy` overlay.
- **An architectural decision** worth recording (ADR-worthy) — at `level: full` this is a **first-class
  target** (write an ADR, Step 6); below `full`, **capture it as deferred** (list it, don't write it).
- **A process or operating lesson** — how *we* work (→ a **procedure**) or how to run/operate something
  (→ a **how-to**) — also **first-class at `full`**, deferred below it.
- **A non-obvious gotcha** for **AI memory** — the decision and its *why*, one fact each.

Each candidate carries its **evidence** (finding ID, `file:line`, PR#) — persist cited facts, not
assertions.

## Step 2.5 — Draft the release note (the outward deliverable — a different gate)
Separately from the lessons, ask: **did this lap change something a user would notice?** — a new or
changed feature, a fixed bug they hit, a behaviour or UI difference. If yes, it earns a release note;
this gate is **user-visibility, not non-obviousness**, so don't suppress it just because the change
taught you nothing. If the lap is **purely internal** (a refactor, a dep bump, infra) with no
user-visible effect, write **no** release note and say so — an internal-only lap has nothing to
announce.

When it applies, draft **1–3 lines in the user's language**, not the committer's:
- **Benefit-first, plain language.** "You can now export a workspace to CSV," not "added
  `exportWorkspace()` to the reports module." Say what the user can now do, or what no longer breaks.
- **Follow the project's copy voice.** Read the copy/voice rules (the `i18n`/UX guardrails or
  `CLAUDE.md`) and match them — **British English** for English copy, the project's tone and
  pronoun conventions. Release notes are user-facing copy; hold them to the copy bar.
- **Not the CHANGELOG.** A dev-facing CHANGELOG (semver, technical, per-commit) is a different
  artefact; if the project keeps one, the release note is the *human* companion to it, not a copy of
  it. Categorise lightly if the project already does (**New** / **Improved** / **Fixed**).
- **The project's note convention wins over this default.** In directory mode (Step 6), read the notes
  directory's own `README.md` — and any style guide it links to — **before drafting**. Whatever it sets
  overrides the shape above: the file name, the allowed headings, per-bullet word limits, a public part
  versus an internal part, and translated twins (e.g. a `pr-<n>.nl.md` beside `pr-<n>.md`, in that
  language's UI vocabulary). Such a project often keeps a note for an internal-only lap too, under its
  internal heading — follow it rather than writing nothing. No README ⇒ the default above.

## Step 3 — Route each output to a surface (defer what isn't a first-slice target)
| Output | Target now | Mechanism |
|---|---|---|
| Recurring review rule / security bar | guardrails `extends` overlay for its dimension | Step 5 |
| Design pattern / token / component | the design-system doc | Step 5 |
| Non-obvious decision + why | AI memory | Step 5 |
| **User-visible change (from Step 2.5)** | **the release notes (`$RELEASE_NOTES`)** | **Step 5** |
| Architectural decision (ADR-worthy) | **at `full`:** `$ADR_DIR/<date>-<slug>.md` · **below:** deferred | Step 5/6 |
| Process lesson (→ procedure) / operating steps (→ how-to) | **at `full`:** `$PROC_DIR` / `$HOWTO_DIR` · **below:** deferred | Step 5/6 |
| Architecture diagram / manual | **deferred** | list it, don't write it |

Gate each row by `LEVEL` (Step 0): `none` routes nothing; `lean` only memory + release notes;
`standard` the first four rows; `full` all of them. List every **deferred** item explicitly so nothing
is lost — it's the backlog for a later persist slice (or a level bump), not a silent drop.

> **One fact, one home.** Each row routes to **exactly one** surface. A lesson written to a guardrail,
> the design system, an ADR, a procedure or a how-to is **not also written to AI memory** — the
> durable surface is the copy `/refine` and the review specialists read, and a second copy in memory
> is free to drift out of step with it. Memory is for the fact that has **no** repo home: a machine
> reality, a working agreement, a gotcha that belongs to no document. When you catch yourself wanting
> both, the repo wins.

## Step 4 — Dedupe against what's already written, and find what this write supersedes
Before proposing any write, read the target doc and confirm it doesn't already say this. If it does,
drop the candidate (or, if the existing line is weaker, propose a **sharpening** of it, not a
duplicate). Persist the decision and the why — never the play-by-play of how you got there.

Then look the other way. **For every row targeting a durable surface, check whether AI memory already
holds that fact** — a memory written on an earlier lap, before the content had a repo home. Read the
memory index and open anything whose subject matches. Classify each hit:

- **Fully superseded** — the durable write says everything the memory says, or more. Mark it
  **retire**; it becomes a removal row in Step 5.
- **Partly superseded** — the memory also carries something the durable surface won't hold (a machine
  reality, a working agreement). Mark it **trim**: propose the reduced memory text, keeping only the
  part with no repo home, and say what moved out.
- **Not superseded** — leave it alone and don't mention it.

A memory whose content now lives in a guide is not harmless clutter: it is a *second, weaker copy of a
rule*, and the next session may read either one.

## Step 5 — Bank the harvest, then report it — whisper only on a lossy trim
You steered this content in-session, so `/persist` does **not** stop to re-approve a shared learning.
It **writes the harvest** and **tells you what landed**, compactly. The axis is **reversibility**, not
blast radius: an *addition* is cheap to undo, so it auto-writes; only a genuinely *lossy* edit pauses.
(A wrong rule that slips through is adapted when it bites — the gate exists to prevent *data loss*, not
a wrong rule.)

**Auto-write — no gate, every addition.** Write **now**, without stopping, everything Step 3 routed as
an ADD: AI-memory additions, the release note, and (at `standard`/`full`) the guardrails-`extends`
overlay and design-system additions, plus any ADR/procedure/how-to at `full`. The Step-2 non-obvious
filter + Step-4 dedupe still decide *what* is worth writing (that is the real sprawl guard, not the
STOP), and writes stay **idempotent**. Fires **regardless of `autonomy.decide`** — additive and
reversible. **Fail safe:** a write that cannot complete is reported **unwritten**, never as harvested.
The release note is user-facing copy — write it to the project's voice (British English, Step 2.5's
rules); the user may reword it afterwards.

**Retire — no gate.** A **full retire** (Step 4 found the memory *fully* carried by a durable write
that just landed) is removed **last, after that write commits** — its content already lives elsewhere,
so nothing is lost and the digest lets you catch a mis-judged one. Never retire a memory this lap did
not supersede.

**Trim — the one whisper.** A **trim** drops part of a memory's wording on the claim the durable
surface now carries it — the only genuinely lossy call, because a wrong claim loses the dropped wording
with no copy. So **before a trim, ask once, terse** (regardless of autonomy — this is a data-loss
guard, not a decision):
> trim `staging-box-quirks` → «box IP + login only», dropping «the query rule» (now in the security overlay) — ok?

**The digest replaces the wall of text.** Report what landed as a **compact, reversible** list —
honour `terse`, one clause per surface, never a re-summary of the session:
> Banked (pr-471): security overlay +1 rule · design-system +`<StatusPill>` · memory +1 · release note · retired `tenant-filter-in-sql`. Reverse any: edit the doc, or restore the memory from git.
Note the **deferred** lessons and the **Distilled** marker set on each brief. If the lap produced
nothing durable and nothing user-visible, say **"nothing to persist"** — don't manufacture a digest.

## Step 6 — Write mechanics
Step 5 decided *what* happens to each surface (auto-write, full retire, or a whispered trim); this
section is the **how** for each. Write **surgically and idempotently** — update in place, never clobber
hand-authored content:
- **Guardrails (`extends` overlay ONLY):** append the rule to the dimension's house-rules file (the
  path in its `extends`). If the dimension has **no** `extends` file yet, create one
  (`<root>/knowledge/<dim>-house.md`), add the rule, and register it by **surgically merging** the
  path into that dimension's `extends` array in `relay.config.json` (preserve every other key — see
  the merge pattern `/init` uses). **Never touch a baseline.**
- **Design system:** append the pattern/token to the design-system doc (`<root>/knowledge/ui-design.md`,
  honouring a `paths.design-system` override) in its Relay-managed section.
- **AI memory (additions — auto, no gate):** write each non-obvious decision as one fact
  (decision + why + how-to-apply) via the harness's memory mechanism, if available — and **only for
  facts with no repo home** (Step 3's *one fact, one home*). Additive and reversible, so they land
  without a STOP; **removals are handled in the retire/trim bullet.**
- **Retire / trim — do it LAST, and only for writes that actually landed.** For each **full retire**
  (auto, per Step 5), remove the memory *and its index entry* through the same mechanism you write
  memory with; for each **trim**, rewrite the memory to the reduced text **only after Step 5's whisper
  returned ok** (a declined trim leaves the memory untouched). Order matters: a memory is removed only
  after the durable write that replaces it is committed, so a failed write never costs you the copy you
  had. If a durable write was skipped or failed, its retire/trim is dropped too — say so in the digest
  rather than removing anyway. **Never retire a memory this lap did not supersede**; general tidying of
  the memory layer is not `/persist`'s job.
- **Release notes (auto, no gate):** add the drafted note to `$RELEASE_NOTES` (create the file with a top-level
  heading if it's the first note). Group under the **current release heading** — the project's version
  (from its version manifest or the latest tag) or an **`## Unreleased`** section that accretes until a
  release cuts. Newest release on top; within a release, group by **New / Improved / Fixed** if the
  project does. **Idempotent** — re-running `/persist` on the same lap must **update, not double**: if
  this change already has a note, refine it in place rather than adding a second.
  **Directory mode:** if `$RELEASE_NOTES` names a **directory** (it exists as one, or the configured path ends in
  `/`), write this lap's note to `$RELEASE_NOTES/pr-<n>.md` instead — one file per PR, so two laps can never
  conflict on it. A rerun updates that file in place. Inside, use the **folder's convention** when it has a
  `README.md` (Step 2.5: its name pattern, headings, word limits, internal section and translated twins — write
  every twin it asks for in this same lap); otherwise the three-line note with optional **New / Improved /
  Fixed** heading. **Write only this lap's file**: when this lap changes something an earlier note describes,
  say so in this lap's own `pr-<n>.md`, never by editing the earlier PR's note (that file belongs to the
  release that shipped it, and editing it collides with any open PR touching it). If the README names a check
  for the notes (a test or script), **run it** on the files you wrote before committing, and fix what it
  reports. Relay ships no collector: the project's own release flow reads the fragments, if it wants a single
  published file. A path that is a file keeps today's single-file behaviour.
- **ADR (`full` only):** write one file per decision to `$ADR_DIR/<YYYY-MM-DD>-<slug>.md` using the
  **date-slug, no-counter** convention ([[conventions]] → *Persistence*) — no sequential number
  (concurrent worktrees would race over it), referred to by slug. Include a `Status: Accepted` line;
  to reverse or replace an earlier ADR, add `Superseded-by-<slug>` / `Reversed` to the **old** file and
  **never delete it**. Create `$ADR_DIR` (and its README/template) if absent.
- **Procedures / how-tos (`full` only):** append or create the doc under `$PROC_DIR` (how *we* work) or
  `$HOWTO_DIR` (how to operate/run), in the doc's Relay-managed section — same surgical, idempotent
  discipline as the design system.
- **Stamp the Distilled marker on each harvested brief.** Add (or update) a line
  `**Distilled:** <date> · pr-<n>` under the brief's status — or `**Distilled:** <date> · nothing-durable`
  when the lap taught nothing durable. This is the contract `/tidy` reads before it may prune a spent
  brief ([[conventions]] → *Persistence*); without it, tidy keeps the brief and defers to `/persist`.

Commit the durable docs — guardrails overlay, design system, **release notes** (`$RELEASE_NOTES`),
and any **ADRs/procedures/how-tos** written above — plus any `extends` config pointer, back onto the
durable branch (`main`); main-owned, so edit from main's copy and push surgically. From a feature branch use
a temporary index so you don't switch branches (a `state-commit` call refuses these paths: they are not notes):
```bash
DURABLE="$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's#^origin/##')"; DURABLE="${DURABLE:-main}"
git fetch origin "$DURABLE"
TMPIDX="$(mktemp -u)"; export GIT_INDEX_FILE="$TMPIDX"
git read-tree FETCH_HEAD && git add -- <the durable doc paths>
TREE="$(git write-tree)"; unset GIT_INDEX_FILE; rm -f "$TMPIDX"
COMMIT="$(git commit-tree "$TREE" -p FETCH_HEAD -m "docs(persist): <what was harvested>")"
git push origin "$COMMIT:refs/heads/$DURABLE"
```
(On `main` itself a normal `git add && git commit && git push` is fine.) AI memory is written through the
harness, not necessarily via this commit.

**In-branch mode (when `/ship` calls you from the `hooks.land` hand-off, step 1b).** The project lands PRs
through a merge queue, and every commit that reaches `main` outside it makes the queue rebuild its batches. So
**do not push to `main`**: skip the temp-index block above and commit the same durable doc paths **on the current
PR branch** with `git add -- <paths> && git commit -m "docs(persist): <what was harvested>" -- <paths>` (the
trailing `-- <paths>` keeps anything else already staged out of the commit); `/ship` pushes them together with the
fixes, so code and docs go through one CI run and land in one squash. The release-note file (or directory file)
rides the PR like the other docs. The **Distilled marker is not stamped** in this mode — the docs have not
reached `main` yet, and a marker ahead of its docs would let `/tidy` prune lessons that never landed. Write
`distilled: pending pr-<n>` into the handover instead.

**Who stamps a pending marker.** Once `relay-gh.mjs pr view <n> --json state -q .state` is `MERGED`, whichever of
`/continue` or `/tidy` (which `/handover` runs each lap) sees it first stamps it, with the *Two homes* write
below. Take `<n>` only if it is digits (`^[0-9]+$`), else skip that line. **Idempotent:** skip a brief that
already has a `**Distilled:**` line. Never stamp a PR that is open, closed unmerged, or unreadable.

**Two homes, in this order (when the project sets `state.branch`).** The durable docs live on `main`; the brief's
`**Distilled:**` marker is a note and lives on the notes branch. They can no longer land in one commit, so the
**durable docs land first and the marker only after they are on `main`** (and, if the durable docs go through a
merge queue, only after that PR has merged). Write the marker with the runtime: read the brief at a recorded tip
(`python3 "$RH" state tip`, then `show --at <BASE> <root>/briefs/<slug>.md` into a scratch file), add the marker,
and `MSG="$(mktemp)"; printf '%s\n' "docs(persist): distilled <slug>" > "$MSG"; python3 "$RH" state-commit --base <BASE> --message-file "$MSG" --put <root>/briefs/<slug>.md <scratch>`. If the
durable write did not land, do **not** write the marker: `/tidy` prunes a brief that carries one, and a marker ahead
of its docs would lose the knowledge. Without `state.branch` the marker goes the same way (the notes live on `main`).

## Step 6.5 — Sweep the memory index for slow drift (size-driven, global)
Steps 4–6 only sweep memories **this lap** superseded. `MEMORY.md` (the auto-memory index, one line
per memory, loaded into every session) also drifts *between* laps — orphaned files, stale pointers,
facts promoted to a house rule on some earlier lap and never swept — until it hits its load cap and
forces a manual hand-trim. This step is the missing **global** sweep, keyed on **size**, not on this
lap's harvest. Skip it only at `LEVEL: none` (nothing touches memory there); run it at `lean`/`standard`/`full`.

Run Relay's shipped checker — pure Node, no deps — **after** the Step-6 writes and retires land, so it
measures the post-harvest index and never fights this lap's own removals. It ships in the plugin's
`bin/`, so it's on the Bash tool's PATH once Relay is installed; resolve it portably (installed →
plugin cache → this repo's own source), and run it through `node` so a lost exec bit can't break it:
```bash
MC="$(command -v relay-memory-check.mjs 2>/dev/null)"
[ -z "$MC" ] && MC="$(find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay-memory-check.mjs' 2>/dev/null | sort -V | tail -1)"
[ -z "$MC" ] && MC="plugins/relay/bin/relay-memory-check.mjs"   # running from Relay's own checkout
node "$MC"                                                       # add --dry-run to preview
```
It resolves the project's memory dir from the cwd itself (override with `--memory-dir` for a test
fixture). It does the **deterministic, lossless** parts on its own and reports them — **index an
orphan** (a memory file with no pointer line — additive), **drop a stale pointer** (an index line
whose target file is already gone). These need no gate; they lose nothing. Fold its one-line
`Deterministic sweep:` result into the Step-7 digest.

Then read its `STATUS:` line:
- **`STATUS: ok`** — the index is under the working-set ceiling. Nothing more to do; note the size in
  the digest and move on.
- **`STATUS: over`** — the index is over the ceiling. The script prints a **byte/entry budget** and a
  **ranked retire-candidate table** (most-likely-superseded first). This is the one part a script must
  **not** do blindly, so it hands it to you: for each candidate, **open the memory file and confirm its
  fact now lives in a durable surface** — a house rule (`<root>/knowledge/*`), an ADR, a guide. Retire
  **only** the ones you can point to a home for (cite it); that memory is a second, weaker copy. **Leave
  anything with no repo home** — a machine reality, a working agreement, a gotcha that belongs to no
  document — even if it's old. Retire enough confirmed-superseded entries to clear the budget; if too
  few qualify, stop at the ones that do and say so rather than retiring a fact into oblivion.

Retire through the **same memory mechanism Step 6 uses** — remove the file **and** its index line —
and only **after** you've cited the durable home. This is the deliberate, size-gated, evidence-required
exception to Step 6's "never retire a memory this lap did not supersede": that rule bars *opportunistic*
tidying; this sweep fires only when the index is genuinely over its ceiling, and only on facts with a
proven home elsewhere. A retired memory becomes **cold storage** (on disk in git history, no longer
auto-recalled) — the right state for a fact that now lives in a house rule. Treat `MEMORY.md` as a
bounded **working set**, not a full ledger.

## Step 7 — Report
State, outcome-first: **what was harvested and where** (each lesson → its surface), the **release
note** written (or that the lap was internal-only, so none), **which memories were retired or trimmed**
and what now carries them, the **memory-index sweep** (Step 6.5) — its deterministic fix line, the
index size, and any drift-superseded memories retired (with the home each moved to) — **what was
deferred** to a later persist slice, and that next lap's
`/refine` and the review specialists now read the grown overlay — the lesson is enforced from here on. If a lap taught no durable lesson **and** shipped nothing
user-visible, say so plainly: **"nothing to persist — no durable lesson, no user-visible change"** is
a valid, sprawl-respecting outcome, not a failure. (A common case: a user-visible lap that taught
nothing still gets a release note but no lesson — that's correct, not a half-result.)

**Reflect — the loop edge.** Persist doesn't end the loop; it feeds the next lap. Seeing this result
may spark a next move — surface it: if it's a **new** idea, `/relay:explore` it; if it **changes this**
idea, `/relay:refine` it again with the result as input. Re-entering `/explore` (new) or `/refine`
(changed) is how the spiral turns — name the reflect move rather than letting the thread just stop.
