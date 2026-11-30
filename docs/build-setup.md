# Build and release setup

Standard for building, launching and releasing the hothsys apps. Free tooling only: no Apple Developer Program, no paid services. Settled in [#24](https://github.com/hothsys/.github/issues/24) (November 2026).

## Entry points

Verified from clean checkouts on Nov 29, 2026:

| Repo | Entry point | Notes |
| --- | --- | --- |
| delta | `npm run dist` | Desktop app and installers via electron-builder. The web build is separate: `npm run build:web`. |
| fotonervic | `launcher/build-app.sh` | Repo-local by design until a second repo needs the same step. |
| frayme | `Frayme.app` -> `frayme.sh` -> `app.py` (:5901) | Frayme.app is a checked-in binary; rebuild it as part of a release so fresh clones are not stale. |
| matrix | `serve.py` (:8765) | Re-execs itself once with a no-op `-X matrix` process marker (guarded by MATRIX_RENAMED), then starts normally. First live CI validation is still pending. |
| sweepr | `launchagent/install.sh` + `server.py` (:47836) | No build step; stdlib only. README says Python 3.8+ but the code needs 3.11+ (docs fix). |
| docucloak | No single entry point yet | `server.sh`, `docucloak.command` and `app.py` are three equal options; standardize as a follow-up (port bug tracked in [docucloak #23](https://github.com/hothsys/docucloak/issues/23)). |

Each repo's README labels its entry point. Unsigned or ad-hoc signed macOS apps need right-click > Open on first launch, and notarization is out without a paid Developer account; the docs say both plainly per app.

## Launching web-only apps

sweepr is the template: its install script builds an /Applications shortcut that opens the browser on http://localhost:47836. For a web-only app the entry point is that shortcut plus the documented way to start the local server. Launching never needs brew or npm.

## Reusable build workflow (this repo)

- `workflow_call` only; all triggers live in the per-repo callers.
- Inputs: `artifact-name` (required, names the uploaded artifact) and the OS matrix where a repo needs it.
- Job body follows delta's build.yml: checkout, setup-node 24 with npm cache, `npm ci`, typecheck, unit tests, build with `--publish never`, then upload-artifact with `retention-days: 14`. Installers are reproducible from the tag, so 14 days is plenty.
- First multi-OS workflow in the org: no macOS runner, artifact or retention precedent before it. No secrets needed for this shape.

## Callers (thin, one per repo)

- Triggers in the caller: push to main, tags with a bare pattern (no `v` prefix required), and workflow_dispatch.
- One job calling the reusable workflow with the repo's artifact name.
- Delta's own build.yml is the job-body reference, not the trigger reference: its tags-only trigger predates this standard.

## Releases

Bare tags, cut from main when a meaningful change lands (event-driven, no fixed cadence). No versioned GitHub release with attached installers by default.

## Rollout

1. This doc.
2. The reusable build workflow in this repo.
3. The first caller on delta (the reference), then one repo at a time.
4. Per-repo docs fixes alongside: unsigned-app note, entry-point label, sweepr's Python version, docucloak's single entry point.
