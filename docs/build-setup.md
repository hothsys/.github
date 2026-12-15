# Build and release setup

Standard for building, launching and releasing the hothsys apps. Free tooling only: no Apple Developer Program, no paid services.

## Entry points

| Repo | Entry point | Notes |
| --- | --- | --- |
| delta | `npm run dist` | Desktop app and installers via electron-builder. The web build is separate: `npm run build:web`. |
| fotonervic | `launcher/build-app.sh` | Repo-local by design until a second repo needs the same step. |
| frayme | `Frayme.app` -> `frayme.sh` -> `app.py` (:5901) | Frayme.app is a checked-in binary; rebuild it as part of a release so fresh clones are not stale. |
| matrix | `serve.py` (:8765) | Re-execs itself once with a no-op `-X matrix` process marker (guarded by MATRIX_RENAMED), then starts normally. |
| sweepr | `launchagent/install.sh` + `server.py` (:47836) | No build step; stdlib only. README says Python 3.8+ but the code needs 3.11+ (docs fix). |
| docucloak | No single entry point yet | `server.sh`, `docucloak.command` and `app.py` are three equal options; standardize as a follow-up (port bug tracked in [docucloak #23](https://github.com/hothsys/docucloak/issues/23)). |

Each repo's README labels its entry point. Unsigned or ad-hoc signed macOS apps need right-click > Open on first launch, and notarization is out without a paid Developer account; the docs say both plainly per app.

## Launching web-only apps

sweepr is the template: its install script builds an /Applications shortcut that opens the browser on http://localhost:47836. For a web-only app the entry point is that shortcut plus the documented way to start the local server. Launching never needs brew or npm.

## Reusable build workflow (this repo)

- `workflow_call` only; all triggers live in the per-repo callers.
- Three reusables, one per app type: `reusable-build-electron.yml` (installers), `reusable-build-node-web.yml` (Node-built web bundle) and `reusable-build-python-web.yml` (Python plus static web).
- Inputs: `artifact-name` and `artifact-path` (both required), `runs-on` (default `ubuntu-latest`; a multi-OS build passes `${{ matrix.os }}` from the caller). Electron and node-web add `node-version` (default 24). Python-web adds `python-version` (default 3.12) and the optional `test-command` and `build-command`.
- Job bodies. Electron: checkout, setup-node, `npm ci`, typecheck, tests, `npm run dist -- --publish never`, upload-artifact. Node-web: the same, ending in `npm run build:web`. Python-web: checkout, setup-python, a venv and `pip install -r requirements.txt` when that file exists, the optional test command, the optional build command, upload-artifact. All upload with `retention-days: 14`; installers are reproducible from the tag, so 14 days is plenty.
- First multi-OS workflow in the org: no macOS runner, artifact or retention precedent before it. No secrets needed for this shape.

## Callers (thin, one per repo)

- Triggers in the caller: push to main, tags with a bare pattern (no `v` prefix required), and workflow_dispatch.
- One job calling the reusable workflow with the repo's artifact name.
- Delta's own build.yml is the job-body reference, not the trigger reference: its tags-only trigger predates this standard.

## Releases

Bare tags, cut from main when a meaningful change lands (event-driven, no fixed cadence). No versioned GitHub release with attached installers by default.

## Release smoke test (this repo)

CI tests the source tree, not the published artifact, so a zip missing its launcher ships green. `reusable-release-smoke-test.yml` closes that gap: a thin caller job runs it after the tag-driven release job publishes, and it downloads the published asset (never a rebuild) on a macos runner, verifies the manifest (launcher and expected files present, executable bits set), unzips into a clean directory, launches the app, waits for the health check, and shuts it down. Any step failing fails the caller at publish time, with the launch log uploaded. Per-repo inputs stay small: `artifact-pattern`, `launcher`, and `health-url` (or `health-command`); `expected-files` and `executable-files` take one path per line. The checks live in `.github/scripts/release-smoke-test.sh` and are proven on fixture archives, good and deliberately broken, by `test-release-smoke-test.yml`.

Caller, added to the repo's release workflow next to the release job (pilot: sweepr, whose artifact omitted its launcher):

```yaml
jobs:
  release:
    uses: hothsys/.github/.github/workflows/reusable-release.yml@v2
    with:
      tag: ${{ github.ref_name }}
      # ...the repo's existing release inputs...

  smoke-test:
    needs: release
    permissions:
      contents: read
    uses: hothsys/.github/.github/workflows/reusable-release-smoke-test.yml@<reviewed-merge-sha>
    with:
      tag: ${{ github.ref_name }}
      artifact-pattern: "sweepr-*.zip"
      launcher: server.sh
      expected-files: |
        server.py
        static
      health-url: "http://127.0.0.1:47836/"
```

An app whose entry point is not an executable script passes `launch-command` (run in the extracted directory) and `launcher-must-be-executable: false`; the launcher path is still required in the manifest. With no health input, the check is that the process stays up. Callers pin the reviewed merge commit of the reusable (or a new version tag the owner cuts after it lands), never a moved `v2`: `v2` predates this workflow and its tag ruleset blocks updates, so a caller pinning `@v2` fails at startup. A repo adopts this once that merge commit exists, using the same pin rule in its caller.

## Rollout

1. This doc.
2. The reusable build workflow in this repo.
3. The first caller on delta (the reference), then one repo at a time.
4. Per-repo docs fixes alongside: unsigned-app note, entry-point label, sweepr's Python version, docucloak's single entry point.
