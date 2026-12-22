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

Build and release are separate. The normal Build workflow runs on main and uploads a tested artifact. A release caller triggers on `v*.*.*` tags and publishes downloadable assets through `reusable-release.yml` at the shared active major (`v3`). The release stops unless the tagged commit is part of `main`, and it only reuses artifacts from push-to-main builds, never pull request, tag-push, or other branch builds. Checkout does not persist credentials in the release job, so a rebuild that installs outside packages runs with no saved write token on disk. The shared tag itself only moves to a main commit once that commit's push checks pass, including the script tests that run after each merge. Delta attaches its macOS installers; web and Python apps attach a ZIP of the runtime files and launchers.

1. Choose the reviewed main revision to ship. Check that its successful Build artifact is still available and has the caller's expected name and files.
2. Inspect the exact archive and have someone other than the builder launch the candidate on a clean Mac without a source checkout or cached environment. Check first-run setup and any essential downloads. This is a pre-release check, not a new build. If the exact candidate cannot be verified, stop.
3. Obtain explicit approval for the app release before pushing its version tag. A matching tag push can publish immediately; it is not a dry run. Shared workflow tag updates are separate from app releases.
4. Check the published download and the release smoke-test result where wired. The smoke test checks the published asset after release and does not replace the clean-Mac check before the tag.

Release callers should use the same artifact inputs as Build and leave `build-command` empty so a missing artifact stops publication. A caller that explicitly sets a fallback can rebuild the tag; the result is not the previously tested artifact and must not be counted as one.

## Release smoke test (this repo)

CI tests the source tree, not the published artifact, so a zip missing its launcher ships green. `reusable-release-smoke-test.yml` closes that gap: a thin caller job runs it after the tag-driven release job publishes, and it downloads the published asset (never a rebuild) on a macos runner, verifies the manifest (launcher and expected files present, executable bits set), unzips into a clean directory, launches the app, waits for the health check, and shuts it down. Any step failing fails the caller at publish time, with the launch log uploaded. Per-repo inputs stay small: `artifact-pattern`, `launcher`, and `health-url` (or `health-command`); `expected-files` and `executable-files` take one path per line. The checks live in `.github/scripts/release-smoke-test.sh` and are proven on fixture archives, good and deliberately broken, by `test-release-smoke-test.yml`.

Caller, added to the repo's release workflow next to the release job (pilot: sweepr, whose artifact omitted its launcher):

```yaml
jobs:
  release:
    uses: hothsys/.github/.github/workflows/reusable-release.yml@v3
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

An app whose entry point is not an executable script passes `launch-command` (run in the extracted directory) and `launcher-must-be-executable: false`; the launcher path is still required in the manifest. With no health input, the check is that the process stays up. Use the active shared major only after verifying it includes this workflow. For a pilot that needs an exact reviewed version, pin that merge commit instead. Do not point new callers at the retired `v2`.

## Rollout

1. This doc.
2. The reusable build workflow in this repo.
3. The first caller on delta (the reference), then one repo at a time.
4. Per-repo docs fixes alongside: unsigned-app note, entry-point label, sweepr's Python version, docucloak's single entry point.
