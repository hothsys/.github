# Chief scheduler worker

A Cloudflare Worker that runs the chief sweep on a real clock. GitHub's `schedule:` trigger is best-effort and often fires late or not at all, so this worker posts to each repo's `chief-sweep.yml` `workflow_dispatch` endpoint instead. Design and history: https://github.com/hothsys/.github/issues/80

## What it does

- Wakes every 5 minutes (`2-57/5 * * * *`). Each repo has a minute slot, so each repo sweeps once an hour.
- On the :02/:17/:32/:47 wake-ups it also dispatches `chief-board.yml` on this repo, so the Operations board syncs every 15 minutes. That workflow carries no `schedule:` trigger; this worker is the only timer, since keeping both ran the sync twice each quarter hour (hothsys/.github#713).
- On the :07/:22/:37/:52 wake-ups it dispatches each repo's `chief-gate.yml`, the gate's 15-minute pass. The callers carry no `schedule:` trigger; this worker is the only timer (hothsys/.github#369).
- At 12:00 UTC (`0 12 * * *`) it dispatches `chief-digest.yml` on `hothsys/.github` only. That one job does every public repo in turn (hothsys/.github#771).
- `GET` and `POST /model-health` hold which free models work, for every chief job. Both need `Authorization: Bearer <CHIEF_STATE_KEY>`; everything else returns 404.
- Repos come from the Admiral Worlock App installation (public, not archived), read across every page, sorted, and given a slot by position. A new repo needs no code change if the App is installed on All repositories. Past 12 repos, slots are shared, so every repo still sweeps once an hour.
- A repo without the workflow it needs returns 404 and is logged as skipped.
- A 204 means GitHub accepted the dispatch, not that the run passed. The worker does not poll run status.

## Board activity sweep

The existing scheduler checks the `:12` UTC tick each hour and can dispatch `board-sweep.yml` on `main`. It does not depend on the ordinary repo sweep. Cloudflare only starts the job; GitHub Actions makes the authenticated public-only reads.

- Leave `BOARD_SWEEP_MODE` unset to keep this dispatch off.
- Set `BOARD_SWEEP_MODE=canary` with `BOARD_SWEEP_CANARY_SLOT=YYYY-MM-DDTHH` for one future UTC hour. The canary uses that hour's `:12` tick and skips deliveries five or more minutes late.
- Set `BOARD_SWEEP_MODE=hourly` only after reviewing the canary. Unset the mode to stop new dispatches.

The `BOARD_SWEEP_CLAIM` binding uses the SQLite-backed `BoardSweepClaim` Durable Object. Its migration creates the class. The claim is recorded before dispatch, so duplicate or older slots cannot dispatch again. An uncertain response is not retried.

Deployment and activation are separate. Review and approve the protected deploy with the mode unset, then verify the migration and existing scheduler. Separately approve and set one canary slot, check that exactly one matching Actions run on `main` produced its expected summary, then clear the canary settings. Enable hourly mode only after a separate approval.

## Secrets

Set with `wrangler secret put`, never in the code or this repo:

- `APP_CLIENT_ID`
- `APP_PRIVATE_KEY` (the App's `.pem` as downloaded; PKCS#1 is handled)

The App needs Actions: Read and write on the hothsys installation. Permission set: https://github.com/hothsys/.github/issues/123

## Deploy

Deploys run from CI, not a local clone: a push to `main` that touches `worker/` fires the deploy workflow, which waits for green checks on the merge commit and for approval in the protected `cloudflare` environment before deploying. A manual dispatch from `main` in the Actions tab is the explicit go and skips the green-check wait; a dispatch from any other branch does not deploy. Secrets are still set by hand once:

```
cd worker
npm i -g wrangler && wrangler login
wrangler secret put APP_CLIENT_ID
wrangler secret put APP_PRIVATE_KEY
wrangler secret put CHIEF_STATE_KEY   # same value as the org Actions secret
wrangler tail
```
`wrangler tail` shows one log line per dispatch (`repo: 204`) at the next boundary. A dispatch GitHub rejects for any reason other than a missing workflow (404) logs at error level, and a failed wake-up logs one `scheduled run failed:` line with the call and status that failed.

## Fallback

If the worker proves unreliable, keep the callers' `schedule:` triggers and add a guard job that skips a scheduled run when today's `workflow_dispatch` run already succeeded (needs `actions: read`). For the gate and the board sync, the fallback is to re-add the removed `schedule:` block to each caller and to `chief-board.yml`. Documented only, not live.
