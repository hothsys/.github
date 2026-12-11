# Chief scheduler worker

A Cloudflare Worker that runs the chief sweep on a real clock. GitHub's `schedule:` trigger is best-effort and often fires late or not at all, so this worker posts to each repo's `chief-sweep.yml` `workflow_dispatch` endpoint instead. Design and history: https://github.com/hothsys/.github/issues/80

## What it does

- Wakes every 5 minutes (`2-57/5 * * * *`). Each repo has a minute slot, so each repo sweeps once an hour.
- On the :02/:17/:32/:47 wake-ups it also dispatches `chief-board.yml` on this repo, so the Operations board syncs every 15 minutes. GitHub's `schedule:` on that workflow stays as a fallback.
- On the :07/:22/:37/:52 wake-ups it dispatches each repo's `chief-gate.yml`, the gate's 15-minute pass. The callers carry no `schedule:` trigger; this worker is the only timer (hothsys/.github#369).
- At 12:00 UTC (`0 12 * * *`) it dispatches each repo's `chief-digest.yml`, 30 seconds apart. A repo without it falls back to `chief-sweep.yml` with `mode: digest`.
- Repos come from the Admiral Worlock App installation (public, not archived), sorted, one slot each. A new repo needs no code change if the App is installed on All repositories. Twelve slots fit; the worker logs a warning beyond that.
- A repo without the workflow it needs returns 404 and is logged as skipped.
- A 204 means GitHub accepted the dispatch, not that the run passed. The worker does not poll run status.

## Secrets

Set with `wrangler secret put`, never in the code or this repo:

- `APP_CLIENT_ID`
- `APP_PRIVATE_KEY` (the App's `.pem` as downloaded; PKCS#1 is handled)

The App needs Actions: Read and write on the hothsys installation. Permission set: https://github.com/hothsys/.github/issues/123

## Deploy

```
cd worker
npm i -g wrangler && wrangler login
wrangler secret put APP_CLIENT_ID
wrangler secret put APP_PRIVATE_KEY
wrangler deploy
wrangler tail
```
`wrangler tail` shows one log line per dispatch (`repo: 204`) at the next boundary.

## Fallback

If the worker proves unreliable, keep the callers' `schedule:` triggers and add a guard job that skips a scheduled run when today's `workflow_dispatch` run already succeeded (needs `actions: read`). For the gate, the fallback is to re-add the removed `schedule:` block to each caller. Documented only, not live.
