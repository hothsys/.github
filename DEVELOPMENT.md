## 🚦 Development Workflow & Standards

To maintain clean repository histories and automate issue tracking, all work across this organization should adhere to the following development lifecycle.

### 🚀 Creating a new project repo

New project repos start from [hothsys/starter-template](https://github.com/hothsys/starter-template), a template repository carrying the shared basic structure: README template, `.gitignore`, Dependabot config, a CONTRIBUTING pointer and the PR summary workflow. No stack is prescribed; stack-specific tooling lands per repo as the project takes shape.

1. On the [starter-template](https://github.com/hothsys/starter-template) main page, click **Use this template** above the file list, then **Create a new repository**.
2. Set **Owner** to `hothsys`, then type the repository name and an optional description.
3. Choose the visibility (the existing hothsys project repos are public).
4. Leave **Include all branches** unchecked and click **Create repository from template**.

First steps in the new repo:

* Replace the README placeholders (project name, one-line description, overview).
* Dependabot starts with `github-actions` only. Package ecosystems follow the org template once the repo has manifests; the rollout automation's org-level setup is tracked in [#37](https://github.com/hothsys/.github/issues/37).
* Add the lint and security-audit callers (sections 5 and 6) when the repo has code.

### 1. 🎫 Issue Creation
Usually each task (feature, bug, or refactor) should begin with an Issue.
* Use the corresponding issue template (`bug.md`, `enhancement.md`, `refactor.md`).
* Ensure every issue defines a clear **Problem** and a **Proposal/Expected Behavior**.

#### Epics and sub-issues
An **epic** is a plain parent issue. The work itself stays in ordinary issues, attached to the epic as **sub-issues** (on the epic, use **Add existing issue**). All epics live in `hothsys/.github` and are tracked on the HothSys Operations board. Epics are containers, not tasks: their bodies imply no work, and triage and the sweep give them no spec and no agent or status label.

**Per-repo epics.** Each project repo (not the sandbox repos `demo-repository` and `starter-template`, which have none) has one `Epic: <repo>` with nine themed sub-epics named `<repo>: <theme>`:
* Core, Performance, CI / Tests, Security, Docs, Maintenance, UX / UI, Build / Release, and Triage / Other (the catch-all for issues that fit no other theme).
* Attach each open issue to the one sub-epic that fits best. Closed issues are not attached.
* **80 is a ceiling, not a target.** A sub-epic holds at most 80 children. When one reaches 80, add a successor with a number in its name (`<repo>: Performance 2`), and not before.

**Factory epic.** `Epic: Factory` covers the org tooling in `hothsys/.github`. Its digests are grouped under monthly sub-epics (`Factory: Digest <YYYY-MM>`). Digest issues carry no labels and no assignee.

**Rules**
* **Check the epic tree first.** Before filing, attach the new issue to the sub-epic that fits.
* **Standalone work stays unlinked** only when it is genuinely cross-cutting; otherwise it goes under a sub-epic, in Triage / Other if nothing fits.
* **One issue, one branch, one PR.** A PR closes its sub-issue only (`Closes #<sub-issue-number>`), never an epic.
* **Closing an epic.** Close an epic only after verifying that all of its sub-issues are complete.

### 2. 🌿 Branch Naming Convention
Branches must be lowercase, use hyphens, and include the issue number (if applicable).
* **Format:** `<type>/issue-<issue-number>-<short-description>`
* **Examples:** 
  * `feat/issue-12-add-billing`
  * `fix/issue-45-resolve-session-timeout`
  * `refactor/issue-19-clean-auth-service`

### 🏗️ 3. Commit Messages & PR Titles
Follow the **Conventional Commits** specification. Use the imperative, lowercase mood.
* **Format:** `<type>(<optional-scope>): <description>`
* **Types:**
  * `feat`: A new user-facing feature.
  * `fix`: A bug fix or patch.
  * `refactor`: Structural code changes without changing external behavior.
  * `docs`: Documentation edits only (e.g., README updates).
  * `chore`: Build steps, package updates, or project configuration changes.

### 🔗 4. Pull Requests & Automated Closing
To close an issue automatically upon merging a pull request, you **must** include a closing keyword inside the **PR description/body** (not the title).
* **Format:** `Closes #<issue-number>`
* For multiple issues inside one PR, list them cleanly on separate lines:
  ```text
  Closes #14
  Closes #15
  ```

### 🧹 5. Linting & Formatting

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
    uses: hothsys/.github/.github/workflows/reusable-lint.yml@v2
    permissions:
      contents: read
```

Plus a repo-root copy of the matching config from this repo: `configs/ruff.toml`, `configs/biome.json`, or both. Local copies keep your editor and CI on the same rules; refresh them when the org configs change. Per-repo overrides (e.g. an older Ruff `target-version`) belong in the repo's copy.

Multi-stack repos need nothing extra: the workflow runs each linter on the matching files, so a JS frontend and a Python backend are both checked in one PR.

**Dependabot:** settings live in `configs/dependabot.template.yml` here. `sync-dependabot.yml` renders each repo's `.github/dependabot.yml` filtered to the ecosystems that repo actually uses, and opens a PR when a repo drifts. Do not hand-edit a repo's dependabot.yml - edit the template. Manifest ecosystems (pip, npm, maven, gradle) check daily so advisories become fix PRs within a day; `github-actions` checks weekly. Dependabot alerts and security updates are enabled per repo under Settings > Code security and analysis, so known-CVE PRs also fire between version-update runs.
### 🛡️ 6. Security audit

Every repo runs the org's shared CVE audit daily. It scans every dependency manifest and lockfile with [osv-scanner](https://google.github.io/osv-scanner/) against the OSV.dev database (PyPI, npm, Maven Central, GitHub Actions, ...), opens one `Security audit` issue when it finds known vulnerabilities, keeps that issue updated, and closes it when the repo scans clean.

**Adding it to a repo** takes one workflow file at `.github/workflows/security-audit.yml`:

```yaml
name: Security Audit
on:
  schedule:
    - cron: 'MM HH * * *'  # daily; stagger the time per repo
  workflow_dispatch:
jobs:
  audit:
    uses: hothsys/.github/.github/workflows/reusable-security-audit.yml@v2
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
