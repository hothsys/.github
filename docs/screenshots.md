# Screenshot convention

Shared rules for the README screenshots in every hothsys app. Each repo keeps its own capture script or test setup. This file is the convention those follow.

Agreed in [hothsys/.github#25](https://github.com/hothsys/.github/issues/25).

## Content

- Synthetic data only. Nothing personal: no real names, paths, files, accounts or settings.
- Capture against throwaway settings and logs, never the developer's own.
- Use a short temporary path for demo folders, since paths show in headers and recent lists.

## Fixtures

Each repo commits its own fixtures: made-up data that the capture runs against. delta's is `docs/screenshots/demo`. Fixture files get a fixed modified date, so lists show the same times on every run.

## Determinism rules

A capture must look the same on every run:

- Fixed viewport size and device scale factor.
- Animations disabled.
- Mocked clock.
- Locale `en-US` and timezone `UTC`, so date and number formatting cannot leak into the image.

## Where images go

Images go in `docs/images/` and are used in the README Screenshots section: one to three images, with alt text.

## How each repo captures

| Repo | Capture |
| --- | --- |
| delta | Its own `npm run screenshots` (`docs/screenshots/capture.mjs`), which drives Electron's hidden window. No extra dependency. It keeps its own noise tolerance. |
| sweepr | Playwright e2e tests for `server.py` and the static UI, with the README screenshots as scenes. The capture runs on the shared capture core in hothsys/.github; the repo keeps only a thin driver with its scenes. |
| frayme, fotonervic | A small per-repo capture script. No web UI, so no Playwright. |
| matrix | Its keystroke GIF stays per-repo. Animation capture is not part of this convention. |

A repo does not take on Playwright for screenshots alone. It earns its place by running tests as well.

## Checking in CI

This applies to repos with a CI screenshot check, starting with the sweepr pilot.

- CI hash-checks the committed images. It never regenerates them, since a run that regenerates would approve its own output.
- Regenerate on purpose: run the capture, and commit the new images in a pull request, where the image diff gets a human review.
- The check runs on a single runner (`ubuntu-latest`) with a fixed Playwright browser build, because PNG bytes differ across platforms and font versions.
- Start with strict tolerances. Relax them (`maxDiffPixels` or `maxDiffPixelRatio`) only if flaky runs show up.
- Generate on the same platform the check runs on. A capture from a local Mac is a preview and is not committed.

**Adding the check to a repo** takes one workflow file at `.github/workflows/e2e.yml`:

```yaml
name: e2e
on:
  pull_request:
  push:
    branches: [main]
jobs:
  test:
    uses: hothsys/.github/.github/workflows/reusable-e2e-screenshots.yml@v2
    permissions:
      contents: read
```

Repos whose app needs installing first pass `app-install-command`, e.g. `pip install -r requirements.txt` for cinefetch. The reusable runs the repo's own `tests/capture.js` (`--write`, then `--check`).

**The capture core is shared.** The browser context, the PNG compare and the `--write`/`--check` command line live once in hothsys/.github at `.github/scripts/screenshots/capture-core.js`, versioned with the reusables. The reusable checks the core out at its `core-ref` input (default `v2`, matching the ref the caller pins the workflow at) and sets `HOTHSYS_CAPTURE_CORE` for the capture steps. A repo's `tests/capture.js` is a thin driver: it requires the core from `HOTHSYS_CAPTURE_CORE`, supplies its scenes and app hooks (server start/stop, font routing, the per-scene settle check), and calls `runCli`. Locally the driver falls back to a sibling checkout of hothsys/.github.

A repo without a JS toolchain still runs node in CI for the capture: the runners ship node and the job installs only the pinned Chromium build, so adopting the check does not put a JavaScript dependency in the app itself.
