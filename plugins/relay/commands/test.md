---
description: The verify step between build and ship — open (or reuse) a PR and write a consistent, structured test plan (preconditions, happy path, and the edge/error/tenant-isolation cases an LLM skips by default). Can then DRIVE the happy path in the browser, against a PR preview or the project's local stack. 'plan-only' prints the checklist without a PR.
argument-hint: "[focus/area · a PR number · 'plan-only' (checklist alone) · 'drive'/'run' (also run it in the browser) · 'no-drive' (PR + plan, never drive) · 'preview'/'local' (which environment)]"
---

## Usage
`/relay:test [focus | pr-number] [plan-only | drive | no-drive] [preview | local]` — also `/rlt` (bare, no prefix) and `/relay:rlt`

| Argument | Effect |
|---|---|
| `<focus/area>` | What the plan should centre on |
| `<pr-number>` | Use that PR instead of the current branch's |
| `plan-only` | Print the checklist only — opens, touches, requires no PR |
| `drive` / `run` | Also drive the happy path in the browser, without asking first |
| `no-drive` | PR mode, but skip the drive without asking |
| `preview` / `local` | Which environment to verify against |
| *(empty)* | PR mode — ensure a PR, write the plan, then drive per `test.drive` (unset ⇒ ask once) |

**Any command also takes** `small`·`medium`·`large` (session size) · `terse`·`verbose` (how much Relay narrates) · `plain`·`informed`·`expert` (terminal depth) · `ask`·`challenge`·`solo` (who decides) — per-call, winning over `relay.config.local.json` ([[conventions]]). **Reads config:** `test.target`, `test.drive`, `hooks.deploy`, `hooks.env.up`.

> **`?` prints this and stops.** If `$ARGUMENTS` is exactly `?`, `help`, `--help` or `-h`, print the
> signature line, the argument table and the words/config line above — verbatim, nothing else, not
> even this note — then **STOP**: no tools, no preamble, no action. `/relay:help <command>` prints
> the same thing.

> **Output** ([[conventions]]): honour `verbosity` (a per-call `terse`/`verbose` word in `$ARGUMENTS`, else `relay.config.local.json` `.verbosity`, else `normal`) — at **terse**, emit only STOP-gate questions and the final landing, no narration or intermediate recaps. Honour `audience` (a per-call `plain`/`informed`/`expert` word in `$ARGUMENTS`, else `relay.config.local.json` `.audience`, else unset) — how much depth surfaces in your **terminal** output; it never thins a **written artifact** (brief, report, ADR, handover), which always keeps full depth. `plain` = executive summary: the decisions and what you need from the user, minimal jargon; `informed` = lead with the decisions and what changed, keep the corrections and open questions that need the user, defer exhaustive evidence/`file:line` tables to the artifact; `expert` = full depth in the terminal too; unset ⇒ today’s default (no shaping). Never drop a STOP-gate question or the decision itself. Render every list (candidates / findings / plan rows) as a **GFM markdown table**, never stacked `Field: value` records or ASCII-rule separators; keep cells terse, overflow to numbered footnotes.

> **GitHub calls** go through `relay-gh.mjs` (Relay's `bin/`, on the Bash tool's PATH). It takes `gh`'s own
> arguments: on a laptop it simply runs `gh`; in a cloud session, where `gh pr`/`gh issue` are refused, it answers
> over REST. Not on PATH ⇒ `find "$HOME/.claude/plugins/cache" "$HOME/.claude/plugins/synced" -path '*/bin/relay-gh.mjs'`
> and run that with `node`. Exit `2` means it doesn't support that flag: say so, don't guess around it.

Answer one question for whoever tests this next: **if we deploy this change, what exactly
should we click through — including the ways it could break — to trust it?** Produce a plan
that's the *same shape every time*, so testing a Relay PR is muscle memory — then, if asked,
take it for a drive in the browser.

This collapses the asks you'd otherwise type by hand — *"commit this"*, *"open a PR"* and *"tell me
what to test"* — into one keystroke, and it's robust to the PR already existing or not: it commits a
dirty tree, then reuses an open PR or opens one, never a second. It never asks whether to commit or
open — that's the whole point. (Not ready to commit yet? Use **`plan-only`**, which touches nothing.)

**Modes** (from `$ARGUMENTS`):
- **Default (PR mode)** — ensure a PR: **commit the slice** if the tree is dirty, reuse or open the
  PR, write the plan into it. Then decide on driving (Step 6): `test.drive` in config says
  `always`/`never`, else **ask once**. Committing and opening the PR are *not* asks — only driving is.
- **`plan-only`** — just produce the plan and print it; **do not commit, open, touch, or require a
  PR**. Use when the work isn't PR-ready, or you only asked for "what to test". No commit, no drive,
  no ask.
- **`drive`/`run`** — do PR mode, then **drive the plan in the browser** (Step 6) without asking.
- **`no-drive`** — do PR mode, then **skip the drive** without asking, whatever `test.drive` says.

This is NOT `/ship`. `/ship` ships (merges). `/test` **stops at a tested-but-unmerged
PR** (or a printed checklist) — a human (or Claude, in drive mode) exercises it against the
preview before anyone merges. Merge later with `/ship` or by hand once it passes.

**This is the step between build and ship, not an optional extra.** `/ship`'s review fan-out is the
most expensive phase in the loop; running it on a change nobody has clicked through is the waste
this command exists to prevent. `/next` and `/continue` point here when a slice is built, and
`/ship` checks for a pass from here before it spends the review.

## Step 1 — Ensure a PR (commit the slice if needed; never merge here)
**`plan-only` mode → skip this whole step.** Don't commit, open, push, or require anything — go
straight to Step 2 and emit the plan to the terminal in Step 5. (Still read the diff; the plan is
only as good as Step 2, PR or no PR.)

1. If `$ARGUMENTS` is a **PR number**, use that PR and skip to Step 2.
2. `git branch --show-current`. If it's `main`/`master`/the default branch, **STOP** — there's
   nothing to open a PR for.
3. **Dirty tree? Commit it — don't ask.** Getting the slice onto a PR is the whole point of the
   command, and in Relay's worktree-per-session model the tree *is* this session's slice waiting to
   be captured. `git status`; if anything is uncommitted or untracked:
   - Author a **Conventional-Commits** message grounded in the real diff (`git diff HEAD` +
     `git status --porcelain`): `type(scope): summary` subject, then a short body — what changed and
     why, in the repo's existing commit voice. Read the scope from the paths touched; don't invent one.
   - `git add -A && git commit`. This **never asks**: committing is additive and reversible (a
     `git reset` undoes it), not the destructive tree operation a safety gate guards
     ([[conventions]] → autonomy). If the driver isn't ready to commit, that's what `plan-only` is for.
4. `relay-gh.mjs pr view --json number,url,state,isDraft` — **PR already exists?** Push any commits it's
   missing (`git push`) so it reflects what you just committed, then use it.
5. **No PR yet:** push (`git push -u origin <branch>`), then `relay-gh.mjs pr create --fill --draft`. Keep it a
   **draft** — this command's whole point is a *pre-merge* test pass.

## Step 2 — Read the change (ground every step in the real diff, not guesses)
A plan invented from the PR title is worthless. Read what actually changed — from the **right**
source for the mode:
1. Read the diff and its meaningful hunks:
   - default / drive: `git diff origin/main...HEAD --stat` (the branch's committed change);
   - **PR-number** argument: `relay-gh.mjs pr diff <n>` (you may not be on that PR's branch — the branch
     diff would be wrong or empty);
   - **plan-only**: also `git diff HEAD` and `git status --porcelain` for **uncommitted + untracked**
     work — plan-only exists for not-yet-PR-ready trees, whose changes aren't in the committed diff.
2. Inventory what the diff **touches**, because each maps to test cases:
   - user-facing surfaces — routes/screens, endpoints, CLI, emails, background jobs;
   - data-model changes — new/changed fields, migrations, constraints;
   - auth / permission touchpoints — role checks, ownership, visibility;
   - multi-tenant boundaries — anything keyed by tenant/org/workspace;
   - external integrations — third-party calls, webhooks, payments.
3. Read the project's `CLAUDE.md` for the **domain invariants** (tenant model, roles, the rules
   that must never break). This is what makes the non-happy-path cases *real* for this project
   rather than generic filler.

## Step 3 — Pick the verify target (the project owns the environment, both ways)
Testing needs something reachable to test *against*, and there are two ways to get one — a
**dedicated test environment** (the project's PR preview / review env) or a **local stack**.

> **The boundary that keeps this portable** — the same one `/deploy` holds. Relay names the phase
> and *sequences* it; it never owns an environment. It doesn't invent a preview, and it doesn't
> hand-start or hand-kill a local stack — a local stack may be shared with a sibling session, and
> only the project knows whether it's safe to touch. Relay dispatches **the project's own command**
> for each target. If the project hasn't got one, Relay offers to help you write it and wire it up
> (Step 3b) — that's the help it gives, instead of guessing.

**`plan-only` mode → decide the target on paper and stop there.** Name it in the plan's
Preconditions so the reader knows what to reach for, but **don't dispatch anything** — no `/deploy`,
no `hooks.env.up`. Plan-only never brings an environment up. Skip Step 3b's offer too.

**Choose the target** — first match wins:
1. `preview` / `local` in `$ARGUMENTS`.
2. `relay.config.json` → `.test.target` (`preview` | `local` | `ask`):
   ```bash
   TARGET="$(jq -r '.test.target // empty' relay.config.json 2>/dev/null)"
   ```
   `ask` ⇒ put the choice to the user once, with what's actually available on each side.
3. **Auto** (nothing configured): **preview if the project has one**, else local. Discover, don't
   assume — `CLAUDE.md`/README for a documented preview-URL pattern, `relay-gh.mjs pr checks <n>` for a
   deploy/preview check, `relay.config.json` → `hooks.deploy`.

**Preview target** → the plan's "how to reach it" steps use the **preview URL** and its documented
login, and it's what Step 6 drives. Getting a *trustworthy* one is `/deploy`'s job, not this
command's: `/deploy <n>` drives the project's own pipeline (dispatching `hooks.deploy` if the
project declared one), waits for the build, smoke-checks it and security-gates it. Run it when the
preview is still building or you want it gated; grab the URL from the PR's deploy check if it's
already green. If it's mid-build and you don't want to wait, leave a clear `<preview-url>`
placeholder plus how to find it — the plan still stands.

**Local target** → the environment comes up through **`hooks.env.up`**, the project's own stack
command (see [[conventions]] → Hooks):
```bash
ENV_UP="$(jq -r '.hooks.env.up // empty' relay.config.json 2>/dev/null)"
```
- **Hook declared** → dispatch it, and use whatever reachable URL/port it reports as the plan's
  target. **Note in your Report that *this session* brought the environment up** — `/ship` tears
  down at the end of the session **only** what Relay itself started here. Never reach past the hook
  to start or stop services by hand.
- **No hook** → Step 3b.

Never hardcode a URL or a login — read it from the project. Say which target you used in the Report.

### Step 3b — No env hook? Offer to build one (once), then fall back gracefully
The project has no declared way to bring a local environment up. **Offer once, and STOP for the
answer:** *"No `hooks.env` configured. Want me to draft this project's stack up/down command and
wire it into `relay.config.json`? (y/N)"*
- **Yes** → use the `authoring-skills` skill to draft the pair as project commands/skills, grounded
  in how this repo actually runs (its `CLAUDE.md`, compose file, package scripts, Makefile). The
  `down` command is the project's place to be **sibling-safe** — to refuse, or no-op, when another
  session is still using the stack. Then add the entry **surgically** — `relay.config.json` is
  project truth with other keys in it, so merge, never overwrite:
  ```bash
  base='{}'; [ -f relay.config.json ] && base="$(cat relay.config.json)"
  printf '%s' "$base" | jq '.hooks.env = { up: "stack-up", down: "stack-down" }' \
    > relay.config.json.tmp && mv relay.config.json.tmp relay.config.json
  ```
- **No / declined** → fall back to the run command from `CLAUDE.md` and put it in the plan's
  **Preconditions** as a step *the user* performs. Relay doesn't run it. That's a complete result —
  a plan you drive yourself. If nothing ends up reachable, skip the drive (Step 6) rather than block.

## Step 4 — Build the plan (the fixed structure IS the value)
Always the same headings, in this order, so every PR reads the same. Include a category **only if
the diff actually implicates it** — don't pad, but don't quietly drop a category the change does
touch. Every step is a concrete action + its expected result, as a `- [ ]` checkbox to tick.

1. **What changed** — 1–3 plain-English bullets, framed as a user sees it.
2. **Preconditions** — the state/data/roles/tenants needed first; the preview URL (or local run)
   and how to log in.
3. **Happy path** — numbered, click-level steps that reach the actual screen/endpoint changed,
   each with the expected result.
4. **Non-happy paths** — the discipline; this is what an LLM skips by default, so be deliberate.
   Enumerate the ones the diff touches:
   - **Invalid / boundary input** — empty, too long, wrong type, malformed, zero/negative.
   - **Error & failure states** — network/backend failure, 4xx/5xx, timeout, partial save, retry.
   - **Auth / permission** — unauthenticated, wrong role, expired session, forbidden action.
   - **Tenant / data isolation** — as tenant B, can you read/edit tenant A's data? (Always test
     this on a multi-tenant project — it's the highest-cost, easiest-missed failure.)
   - **Concurrency / staleness** — two tabs, double-submit, edit-then-someone-else-edited, refresh
     mid-operation.
   - **Idempotency** — re-submit / replay where money, state, or external calls are involved.
   - **Threat-model scenarios** — if the brief was refined and carries a `## Threat model` (from
     `/refine`), turn each real threat into a test: exercise the attack and prove its **mitigation
     holds** (it fails closed). This closes the security thread — a threat *modelled* in `/refine` and
     *gated* in `/deploy` is now *verified* here, not taken on faith.
   Each with a concrete step and the **safe** result you expect (rejected, scoped out, no leak).
5. **Regression watch** — nearby surfaces this change could dent; quick sanity checks.
6. **Not covered** — be honest about what this plan does NOT test (perf, browsers, etc.).

## Step 5 — Deliver the plan
**`plan-only` mode → print the plan straight to the terminal** as a `## 🧪 Test drive` block, then
**skip Step 6 and go to Step 7**. Don't create a scratch file, don't touch git or `gh`.

**PR mode → write it into the PR body (idempotent):**
- Wrap it as a `## 🧪 Test drive` section. If the body already has one, replace that section and
  leave everything above/below it intact; else append it. Use `relay-gh.mjs pr edit <n> --body-file <tmp>`
  with the merged body (write the new body to a scratch file first).
- **Don't change the PR's draft/ready state** — only a PR *you* opened in Step 1 is a draft; leave
  a reused PR as you found it. Never `relay-gh.mjs pr ready`, never merge — it gets exercised first.

## Step 6 — Drive it in the browser (explicit, or ask once)
**Decide whether to drive** — first match wins:
1. `drive`/`run` in `$ARGUMENTS` → drive, no question.
2. `plan-only` or `no-drive` in `$ARGUMENTS`, or the caller already said not to → **skip** this step.
3. Config `test.drive` (`ask` | `always` | `never`) — `relay.config.local.json` wins over
   `relay.config.json`, so a driver can override the project default:
   ```bash
   DRIVE="$(jq -r '.test.drive // empty' relay.config.local.json 2>/dev/null)"
   : "${DRIVE:=$(jq -r '.test.drive // empty' relay.config.json 2>/dev/null)}"; : "${DRIVE:=ask}"
   ```
   - `always` → drive, no question.
   - `never` → **skip** this step.
   - `ask` (or unset, or any other value) → **ask once and STOP for the answer:** *"Want me to drive
     the happy path against the preview in Chrome and report back? (y/N)"* Skip on no; a plan alone
     is a complete result.

**If driving:**
1. **Need a reachable target** — the one Step 3 settled on. Preview: the URL, once its deploy check
   is green; run **`/deploy <n>`** first if it's still building or you want it gated (incl.
   security) before trusting it. Local: the URL the `hooks.env.up` dispatch reported. If nothing's
   reachable yet and you don't want to wait, say so and **skip the drive** rather than blocking —
   the plan still stands.
2. **Use the Claude-in-Chrome browser tools** (load them via ToolSearch if they're deferred; open
   a fresh tab, don't hijack the user's). Record with `gif_creator` — grab a few frames before
   and after each action so the clip is watchable.
3. **Run the happy path**, then the **safe** non-happy-path checks — the ones that *should fail
   closed*: invalid input rejected, permission-denied for the wrong role, a tenant-B **read**
   probe that must return nothing. These prove the guard works without changing data.
4. **Guardrails — do NOT let the drive cause harm:**
   - **No irreversible/destructive actions** (deletes, payments, real emails/SMS, publishing)
     unless the caller explicitly authorised them. List them as *"not driven — verify by hand."*
   - **Isolation probes stay read-only** — attempt to *view* another tenant's data, never mutate.
   - **Avoid native `alert`/`confirm`/`prompt` dialogs** — they freeze the browser session. If a
     step would trigger one, note it and skip rather than click into it.
   - If browser tools error 2–3 times or a page won't load, **stop and report** what you got —
     don't thrash.
5. **Record the outcome per step:** pass / fail / blocked, with what you observed. Tick the
   `- [ ]` boxes that passed. In PR mode, post a **results comment** on the PR (`relay-gh.mjs pr comment`)
   with the pass/fail summary and update the ticked boxes in the body. Note: `gh` can't attach a
   binary — give the **GIF's local path** in the comment and the terminal report (the user drags it
   into the PR if they want it embedded); don't paste a local path as if it renders. In
   `plan-only`/terminal, just print the summary.

## Step 7 — Report
One compact block: **where the plan is** (the PR url, or "printed above"), the **target** (preview
vs local, and how it was chosen — argument, config, or auto; if you drove or skipped because of
`test.drive`, say so), and a count — *N happy-path steps, M
non-happy-path cases across <categories>*. If you drove it, add a one-line **pass/fail tally** and
the **GIF path**. If a preview URL is live, print it so the user can click straight through; if the
deploy is still running, say where it'll appear. **If this session brought a local environment up
via `hooks.env.up`, say so** — `/ship` reads that as the teardown it's allowed to do at the end.
Don't recap the plan itself — it's on the PR (or just above).

Then point at the next step: **`/relay:ship`** once the plan passes (it picks the verified PR up
from here), or `/relay:fix` if driving turned something red.

**Reflect, if the results warrant it.** If driving surfaced something that changes the plan — a broken
assumption, a better approach, a scope the brief got wrong — that's a reflect signal: `/relay:refine`
the brief (or `/relay:explore` a new idea) with what you learnt, rather than forcing the current plan
through. Testing is allowed to send the work back a stage.
