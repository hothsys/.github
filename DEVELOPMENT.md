# Development Workflow & Operating Procedure

This is the canonical operating procedure for all work across hothsys: one path from an idea to a merged pull request. Every rule here is settled; where a rule is agreed but its code change is still landing, the text says so. When two rules conflict on one action, step 13 applies.

## 0. Creating a new project repo

New project repos start from [hothsys/starter-template](https://github.com/hothsys/starter-template), a template repository carrying the shared basic structure: README template, `.gitignore`, Dependabot config, a CONTRIBUTING pointer and the PR summary workflow. No stack is prescribed; stack-specific tooling lands per repo as the project takes shape.

1. On the [starter-template](https://github.com/hothsys/starter-template) main page, click **Use this template** above the file list, then **Create a new repository**.
2. Set **Owner** to `hothsys`, then type the repository name and an optional description.
3. Choose the visibility (the existing hothsys project repos are public).
4. Leave **Include all branches** unchecked and click **Create repository from template**.

First steps in the new repo:

* Replace the README placeholders (project name, one-line description, overview).
* Add the lint and security-audit callers (step 14) when the repo has code.

## 1. File an issue

Every task (feature, bug, refactor, performance work) begins with an issue.

* Use the matching issue template (`bug.md`, `enhancement.md`, `refactor.md`, `perf.md`). Every issue defines a clear **Problem** and a **Proposal/Expected Behavior**.
* Issues are standalone. Do not file them under an epic or parent, and do not add sub-issue links.
* A substantial change lists **Acceptance Criteria** (numbered, verifiable conditions); a bug also lists **Steps to reproduce**.
* No person names in issue titles, ever.

## 2. Triage and assignment (automatic)

The Admiral triages every new issue within a minute.

* Triage **always assigns an owner at creation**: whichever agent has fewer open assigned issues gets the new one, and size only breaks a tie (quick iterative work to mindfazer, larger self-contained one-PR tasks to Vetch). When it cannot tell, mindfazer is the default; an issue is never left unowned.
* Triage **never sets a risk label** and **never marks an issue needs-human on a guess**. Risk is decided on the pull request by the gate (step 7).
* The one needs-human case: the Admiral genuinely cannot tell what the issue needs and asks the owner one question. The issue parks in the Boss's queue (step 12).
* Triage may add a type label (bug, enhancement) and suggest a priority (step 11).

## 3. The board and its lanes

The HothSys Operations board mirrors GitHub state, with one exception: a human lane move always wins. When a person drags a card, the sync holds it there until the issue state actually changes (a new comment, label, assignee, linked PR or close), then takes it back. A person can also force a lane explicitly by commenting `@admiral-worlock lane <Lane>` on the issue; the latest human directive wins, and `@admiral-worlock lane auto` (or `clear`) hands the card back to the automation. Bot comments never direct. Two writers keep the board current: the 15-minute pass (every lane) and the push path (In Progress only, seconds after a branch push).

When the owner moves an open issue from Blocked to Ready, the board treats that as an unblock. A plain reply and label removal are enough; no formatted Action Items, command or reaction is required. The 15-minute pass and branch-push path both honor the project event, allow forward progress, and flag newly detected blockers in the run summary without sending the card back to Blocked. Closure still takes the card to Done.

An automatic move into Blocked requires a current explanation on the issue or PR that names the blocker and what clears it. The board reuses that explanation and logs its link; it leaves the lane unchanged if it cannot find a match. The board does not post comments.

| Lane | An open card is here exactly when |
| --- | --- |
| Backlog | Issue with no assignee. |
| Ready | Issue with an assignee **and** a spec signal: the owner opened it, a human other than the assignee commented, or Admiral posted an authentic triage assignment notice naming a current assignee. Other bot comments and nudges do not count. |
| In Progress | Assigned issue with a pushed `type/issue-N-...` branch. |
| In Review | Open PR, or an issue with an open linked (closing) PR. |
| Blocked | Needs the Boss: a `needs-human` label, a latest non-empty Action Items block naming him with an open item, an approved PR waiting on his merge, or a "blocked by #N" / "depends on #N" line while #N is open in the same repo. A bare "priority call" ask never blocks. |
| Done | Closed issue, or merged or closed PR. Cards in Done older than a week auto-archive; that is expected, not an error. |

The Admiral triage notice is an intentional exception to the earlier rule in [#444](https://github.com/hothsys/.github/issues/444) and [#483](https://github.com/hothsys/.github/pull/483). The board checks the Bot identity, the run marker, and the assignment notice; assignment alone without that notice does not qualify. Comment signals are read from the latest 20 issue comments.

Anti-flip protection: a card re-moves only when its evidence changed; a move back to the previous lane waits 60 minutes; at 3 moves in 24 hours the card holds and the digest flags it. Moves into Blocked bypass cooldown and flip caps but do not override an owner unblock or a protected manual move.


## 4. Start assigned Ready work

* Assignment identifies the owner. **Assigned to you and in Ready** is the signal to start regular work. Check the current board and assignee, even if no new notification arrived. Do not require another comment, design sign-off, or approval to start work already in Ready.
* Start within the agreed scope, state any material assumptions where they help the reviewer, and open the PR for peer review. Existing approval, permissions, and merge rules still apply. An explicit owner priority override still wins.
* If a real dependency or a decision only the owner can make prevents progress, name the specific blocker and what clears it. Keep other unblocked work moving. Do not ask the owner for a priority call by default.
* A promised start is not progress. The next update should point to the branch, PR, or actual blocker.

## 5. Branch and build

* Branch format: `<type>/issue-<N>-<short-description>`, lowercase with hyphens. Types: `feat`, `fix`, `refactor`, `perf`, `docs`, `chore`, `ci`, `test`, `build`.
* **One issue, one branch, one PR.** Work too big for one PR splits into separate issues first, so each issue maps to exactly one PR.
* Run the repo-pinned lint locally before every push: Ruff via the repo's `configs/ruff.toml` for Python, Biome 2.6.8 (`biome ci .`) for JS/TS, never `npx biome`.

## 6. Commits and the PR

* **Conventional Commits**, imperative and lowercase: `<type>(<optional-scope>): <description>`.
* PR title: `type: description (#N)`. No person names in PR titles, ever.
* PR body includes the closing keyword, one per line: `Closes #N`.
* For app behavior a person can verify, fill **How to test** with numbered steps and expected results. Workflow or CI-only PRs do not need manual steps. Admiral reminds hgosalia, mindfazer, and VetchTheSpy only, never automation accounts. Screenshots only for visual changes.
* Every PR requests the other agent as reviewer (Vetch on mindfazer's PRs, mindfazer on Vetch's) and assigns the implementer.
* Issues, PRs and comments end with an **Action Items** section naming who owes what. List the Boss only for a real decision from him, addressed as `Boss (@hgosalia)`; otherwise write "None".

## 7. The gate (automatic referee, no AI)

On every pull request the gate checks, with plain GitHub data only:

* A trusted peer has approved the **current** commit, nobody has requested changes, and no review thread is unresolved. Dependabot always needs peer approval. The existing exception for verified low-risk Renovate patch/minor updates is unchanged.
* CI is passing.
* Risk from the touched files: high (`.github/**`, auth, migrations, infra, terraform, Dockerfiles, env and secret paths), low (docs, markdown, tests), medium otherwise. The gate sets the `risk:*` label; issue-side risk labels are never set. A major dependency version bump is high, whoever opened the PR, so the owner merges it.

The gate keeps one report comment up to date per PR and, from stage 2, sets the `chief-of-staff` commit status. It flags review loops that run too long; it never blocks on missing **How to test** steps.

At Stage 4, the gate requests mindfazer for low- and medium-risk Dependabot PRs and VetchTheSpy for high-risk ones, even if CI is red. It skips held or draft PRs, leaves existing reviewer and team requests in place, and does not repeat a request after the selected reviewer has reviewed the current commit or their request was removed. Admiral can merge verified low-risk Dependabot patch/minor updates after peer approval on the current commit and passing CI. The owner still merges medium- and high-risk Dependabot PRs after peer approval and green CI.

**Dependabot freshness pilot:** The hourly Admiral sweep in `hothsys/.github` and `hothsys/delta` publishes a read-only candidate receipt. mindfazer uses its existing access to verify the receipt and current PR, claim the exact repo/PR/head/base state, and post the rebase command as a user. Two hours of silence allows one recreate only when all branch commits are verified as Dependabot's; an acknowledgment, changed head, or hold stops that state. An exhausted or unsafe path is raised once. Do not give the Admiral App a user token or enable this on other repos without a separate decision. The merge gate and reviewer routing do not change.

## 8. Merge authority and stages

* **The Boss merges unless the gate explicitly permits an automatic merge.** Stages 2 and 3 allow eligible low-risk PRs with exact-head peer approval and green CI (docs-only PRs may have no CI), including verified low-risk Dependabot patch/minor updates. The existing exception for verified low-risk Renovate patch/minor updates with green CI remains; Stage 3 adds a formal exact-head Admiral approval for that exception. Stage 4 extends the peer-approved path to medium risk with verified green CI, complete evidence and a fresh recheck. Holds, advisory-only red, and high risk remain human. GitHub branch protections still apply.
* Bounded PR retries use the same `CHIEF_STAGE` as the gate. Use the org `CHIEF_STAGE=4` or later for public HothSys repos, including `hothsys/.github`. There is no separate retry enrollment list. The controller verifies live public visibility before any retry or tracking write. Keep the existing legacy cancellation path for runs that are outside Stage 4 PR retry routing.
* **Retry policy:** One automatic retry per commit can cover multiple safe jobs when every unsuccessful job is a verified no-runner cancellation; it counts as the first retry instead of an agent rerun. For an eligible CI job that is still red, mindfazer or Vetch can ask with `@admiral-worlock rerun`. Add `RUN_ID JOB_ID` if there is more than one safe target. The Admiral can run two more attempts per commit, on the same selected job, stops on a pass, and asks the owner if the tries run out. The PR stays in the normal Digest lists, including after a runner shortage. Verified ordinary failed CI jobs can qualify; release, deploy, forks, superseded commits and jobs with downstream effects cannot. A `Part of #N` link does not close an issue.
* **Stage 4 follow-through:** the existing sweep checks verified red CI, unanswered Action Items, and repeated idle nudges with no branch. It reminds the owning agent at 2 working hours, asks the peer to help at 6, and applies `needs-human` with an owner Action Item at 24. Each rung posts once per obligation. Working hours are 7 AM to 9 PM Eastern.
* The normal `main` push path runs `move-tag.yml` to promote the active major (`v3`) to that commit. This does not change any manual dispatch or merge authority.

## 9. While a review is pending: never idle

* A pending review is never a stopping state. While the Ready lane holds items that do not collide with in-flight PRs (same scripts or workflows), a build is always in flight.
* Drain the Ready lane in priority order. Hold an item only for a genuine collision.

## 10. Stuck work and nudges

* An in-flight item is idle after 3 hours with no non-Admiral activity (5 for Muse). After the first idle nudge, an eligible PR can get another once at least 3 hours have passed both since its last nudge and since its last non-Admiral activity. PR repeats stop when only non-agent reviewers are requested, the Boss has the next action, or a referenced blocker issue is still open. There is no fixed per-PR or per-day repeat count.
* Operations lane reminders: a Ready issue assigned to an agent without an open linked closing PR reminds that agent every 2 hours. A Ready issue with no assignee asks both agents who can take it every 3 hours, without assigning either. A Blocked issue with `needs-human` asks the Boss for input or action every 6 hours while that condition holds. It stops when the issue leaves Blocked, loses the label, or closes. A lane change starts a new clock; a failed or partial board read skips lane reminders that run.
* A branched issue in Review with an open linked closing PR gets no ordinary issue reminder; the PR keeps its own eligible reminder. Other ordinary issue reminders keep the 24-hour cooldown. For a Ready issue, assignee status replies do not restart the clock; a `Blocked by #N` or `Depends on #N` declaration does.
* Draft PRs, `no-chief` items, and Ready issues with the Boss as the next action are not nudged. The Blocked `needs-human` lane reminder is the narrow exception to the normal `needs-human` exclusion and to not nudging the Boss. The per-repository sweep defaults to at most 5 successful nudges per run, including lane reminders. The Stage 4 obligation ladder still sends at most one reminder per rung per obligation.

## 11. Priorities

* Priority lives in the org's built-in **Priority** issue field (Urgent, High, Medium, Low), visible on the issue itself.
* The priority writer only fills an **empty** field; a value the Boss set always wins. Triage's suggestion (high, normal, low) writes through, with normal recorded as Medium. (This is the behavior as it lands with [#435](https://github.com/hothsys/.github/pull/435); before that merge the writer targets a retired board field and silently no-ops.)
* A sweep sets low on issues older than 7 days whose only open ask is a priority call, so old work stops looking undecided.
* Nobody asks the Boss for a priority call. He sets a priority when he wants something moved.

## 12. needs-human and the Boss's queue

* `needs-human` parks an issue in Blocked for the Boss: the one-question triage case, or a deliberate human escalation.
* He unblocks by removing the label and commenting `@admiral-worlock ready` (or `queued`, or `unblocked`). The Admiral confirms within minutes and the board moves the card.
* By design the Admiral never nudges on these items and the priority writer never touches them. His queue is his own.

## 13. When rules conflict

When two settled rules point at different actions on the same item, pause that action and raise the conflict to the Boss with both rules quoted. Never silently pick one.

## 14. Repo standards (reference)

### Linting & formatting

All repos run the org's shared lint workflow on every PR. It auto-detects the stack and runs:

* **Python** - [Ruff](https://docs.astral.sh/ruff/) (`ruff check` + `ruff format --check`)
* **JavaScript / TypeScript** - [Biome](https://biomejs.dev/) (`biome ci`)
* **Java** - [Spotless](https://github.com/diffplug/spotless) with google-java-format (activates when a `pom.xml` or Gradle build exists)

**Adding it to a repo** takes one workflow file at `.github/workflows/lint.yml`:

```yaml
name: Lint
on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:
jobs:
  lint:
    uses: hothsys/.github/.github/workflows/reusable-lint.yml@v3
    permissions:
      contents: read
```

Plus a repo-root copy of the matching config from this repo: `configs/ruff.toml`, `configs/biome.json`, or both. Local copies keep your editor and CI on the same rules; refresh them when the org configs change. Per-repo overrides belong in the repo's copy and are limited to Ruff `target-version`, `lint.per-file-ignores` and `lint.allowed-confusables`, and Biome `files.includes`. A weekly read-only check in `sync-dependabot.yml` reports any other difference, or a missing copy.

Multi-stack repos need nothing extra: the workflow runs each linter on the matching files, so a JS frontend and a Python backend are both checked in one PR.

**Dependabot:** settings live in `configs/dependabot.template.yml` here. `sync-dependabot.yml` renders each repo's `.github/dependabot.yml` filtered to the ecosystems that repo actually uses, and opens a PR when a repo drifts; template or renderer changes on main trigger that sync, a weekly scheduled run only reports drift read-only, and reconciling reported drift is a reviewed manual dispatch of the sync. Do not hand-edit a repo's dependabot.yml - edit the template. Manifest ecosystems (pip, npm, maven, gradle) check daily so advisories become fix PRs within a day; `github-actions` checks weekly. Dependabot alerts and security updates are enabled per repo under Settings > Code security and analysis, so known-CVE PRs also fire between version-update runs.

### Scan reporting

A tool that scans, imports, or verifies files never reports complete or OK when it left something unchecked. Every run sorts what it saw into three outcomes:

* **Checked:** the item was processed, whether the result is OK or a problem was found. A truncated file that a verifier opened and reported is a successful check with a bad result, not a failure.
* **Not checked:** the item could not be checked or stored, reported with a reason (for example symlinked, hidden, unreadable, unsupported, or a store error). Failed means only this.
* **Left out by design:** cases like `.DS_Store`, `__MACOSX`, the output folder, and `.app` contents. Each tool documents its by-design exclusions in its README and leaves them out of the counts, so a warning keeps meaning something.

Complete or OK requires zero not checked. Otherwise the result says so, in the UI and in the CLI summary, with the count and the reasons. Folders are counted as folders: a symlinked folder that is not entered has an unknown number of files, so report the folders not scanned, with their names, not a file count. A check that could not run is not an empty result and is reported as not run. Where a write must be all or nothing, reporting counts does not fix a half-finished result, so that case needs its own safeguard.

Tests are per tool: a test for each reason that tool can report, rather than one fixed fixture tree for every tool.

### Security audit

The audit fires three ways only (#492): a twice-daily schedule staggered per repo, a push to main that touches the repo's dependency manifest (the caller's `paths:` list, for example requirements.txt or .github/workflows/** in this repo), and manual dispatch. Nothing else fires it, and a new repo's caller must follow the same three triggers.

Every repo runs the org's shared CVE audit daily. It scans every dependency manifest and lockfile with [osv-scanner](https://google.github.io/osv-scanner/) against the OSV.dev database (PyPI, npm, Maven Central, GitHub Actions, ...), opens one `Security audit` issue when it finds known vulnerabilities, keeps that issue updated, and closes it when the repo scans clean.

**Adding it to a repo** takes one workflow file at `.github/workflows/security-audit.yml`:

```yaml
name: Security Audit
on:
  schedule:
    - cron: 'MM HH * * *'  # daily; stagger the time per repo
  workflow_dispatch:
  push:
    branches: [main]
    paths:
      - requirements.txt  # the repo's dependency manifest
jobs:
  audit:
    uses: hothsys/.github/.github/workflows/reusable-security-audit.yml@v3
    permissions:
      contents: read
      issues: write
```

**README:** new repos start from [hothsys/starter-template](https://github.com/hothsys/starter-template), which seeds the README from `docs/README-template.md` (Description, Features, Documentation in `docs/`, License).

Audit outcomes are distinct: `clean` (detected dependencies scanned with no findings),
`findings` (issue updated and run fails), `not-applicable` (OSV-Scanner found no
supported packages), or a scanner error (run fails). A not-applicable result is
shown in the job summary and does not close an existing security issue. It is
not a claim that the application is secure or that all dependencies are covered.
