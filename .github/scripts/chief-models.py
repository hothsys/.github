#!/usr/bin/env python3
"""Build the live OpenRouter model list for chief runs, with a shared health record.

Usage:
  chief-models.py list [--all] [--refresh]  write models=<csv> (openrouter/<id> form) to $GITHUB_OUTPUT
  chief-models.py ok MODEL [MODEL...]   note that a model worked
  chief-models.py cool MODEL [MODEL...] note that a model failed (rate limit, 5xx, timeout)
  chief-models.py bench MODEL [MODEL...] note that a model failed (404, no endpoint)
  chief-models.py publish FILE          send the noted results to the shared memory

list: GET $CHIEF_OPENROUTER_BASE/models (default openrouter.ai/api/v1; no key
needed), keep :free models whose supported_parameters include tools, order CHIEF_MODEL_PREFERRED first (env,
csv) then by context length, and leave out models the shared memory says are
failing (--all keeps them). The free list is saved there and reused for 24
hours; --refresh fetches it again. When that would leave nothing, keep them all.
ok, cool and bench only append to CHIEF_MODEL_RESULTS, a local file: the jobs
that run an agent hold a read-only token, and a later job publishes the file
(see chief/model_health.py, CHIEF_STATE_KEY). When the account's remaining free daily requests (GET
$CHIEF_OPENROUTER_BASE/key, OPENROUTER_API_KEY) is zero, the list is empty and the run skips.
"""

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chief import model_health

# Overridable for a mock or proxy; the public API is the default.
OPENROUTER_BASE = os.environ.get("CHIEF_OPENROUTER_BASE", "https://openrouter.ai/api/v1")

# Today's static list: the pre-rotation models, resolved by the caller with its
# old defaults. Used as the preferred list when CHIEF_MODEL_PREFERRED is unset,
# and as the whole list when the models call fails, so a blip never offers
# fewer models than before rotation.
STATIC_DEFAULT = [
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
]


def static_models():
    raw = os.environ.get("CHIEF_MODEL_STATIC", "")
    models = [m.strip().removeprefix("openrouter/") for m in raw.split(",") if m.strip()]
    return models or list(STATIC_DEFAULT)


def fetch_free_models():
    req = urllib.request.Request(
        OPENROUTER_BASE + "/models",
        headers={"User-Agent": "hothsys-chief"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)["data"]
    keep = []
    for m in data:
        mid = m.get("id", "")
        if not mid.endswith(":free"):
            continue
        if "tools" not in (m.get("supported_parameters") or []):
            continue
        keep.append((mid, m.get("context_length") or 0))
    return keep


def order_models(models, preferred):
    by_id = dict(models)
    ordered = [m for m in preferred if m in by_id]
    ordered += [
        m
        for m, _ in sorted(
            ((m, c) for m, c in models if m not in preferred), key=lambda t: t[1], reverse=True
        )
    ]
    return ordered


def remaining_free_requests():
    """Live free-model daily counter, or None when it cannot be read."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return None
    req = urllib.request.Request(
        OPENROUTER_BASE + "/key",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "hothsys-chief"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)["data"]
    except Exception:
        return None

    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    usage = num(d.get("usage_daily")) or num(d.get("usage")) or 0
    limit = num(d.get("free_model_daily_requests")) or num(d.get("limit"))
    if limit is None:
        # #463: the live /key payload can carry non-numeric fields (a dict on limit);
        # degrade to "cannot read" instead of crashing the caller's job.
        print(
            "::warning::OpenRouter /key payload had no numeric free-request limit (keys: {}); quota check skipped".format(
                ", ".join(sorted(d.keys()))
            )
        )
        return None
    return max(0, limit - usage)


def results_file():
    return os.environ.get("CHIEF_MODEL_RESULTS") or os.path.join(
        os.environ.get("RUNNER_TEMP", "/tmp"), "chief-model-results.jsonl"
    )


def note(models, ok):
    os.makedirs(os.path.dirname(results_file()) or ".", exist_ok=True)
    with open(results_file(), "a") as f:
        for model in models:
            f.write(json.dumps(model_health.result(model, ok)) + "\n")


def read_results(path):
    rows = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd in ("ok", "cool", "bench", "publish"):
        args = sys.argv[2:]
        if not args:
            print(
                f"usage: chief-models.py {cmd} {'FILE' if cmd == 'publish' else 'MODEL [MODEL...]'}"
            )
            return 2
        if cmd == "publish":
            saved = model_health.report(read_results(args[0]))
            print("model results saved" if saved else "model results: nothing saved")
            return 0
        note(args, cmd == "ok")
        for model in args:
            print(f"{cmd}: {model.removeprefix('openrouter/')}")
        return 0
    if cmd != "list":
        print(__doc__)
        return 2
    remaining = remaining_free_requests()
    if remaining == 0:
        print("No free OpenRouter requests left today; skipping the model run.")
        write_output("models", "")
        return 0
    if remaining is not None:
        print(f"Free requests remaining today: {remaining}")
    # CHIEF_MODEL_PREFERRED wins; unset, today's static list is the preference,
    # so the proven models lead until someone pins a list.
    preferred = [
        m.strip().removeprefix("openrouter/")
        for m in os.environ.get("CHIEF_MODEL_PREFERRED", "").split(",")
        if m.strip()
    ]
    if not preferred:
        preferred = static_models()
    saved, failures = model_health.read()
    if saved and "--refresh" not in sys.argv:
        # Saved longest context first, so the sort below keeps that order.
        fetched = [(m, 0) for m in saved]
    else:
        try:
            fetched = sorted(fetch_free_models(), key=lambda t: t[1], reverse=True)
            model_health.report(models=[m for m, _ in fetched])
        except Exception as e:
            # A failed fetch falls back to the static list, so a blip never offers
            # fewer models than before rotation. Dropped models still disappear on
            # their own whenever the call succeeds.
            print(f"::warning::models call failed ({e}); falling back to today's static list")
            fetched = [(m, 0) for m in static_models()]
    models = order_models(fetched, preferred)
    bad = set() if "--all" in sys.argv else model_health.skipped(failures)
    fresh = [m for m in models if m not in bad]
    skipped = [m for m in models if m in bad]
    if not fresh:
        print("Every free model is marked as failing; trying them all.")
        fresh, skipped = models, []
    for m in skipped:
        print(f"Skipping {m}: failing recently")
    if not fresh:
        print("No free models to try.")
    # opencode wants provider-prefixed ids (openrouter/<id>); chief-digest.py
    # strips the prefix again for direct OpenRouter calls.
    write_output("models", ",".join("openrouter/" + m for m in fresh))
    print(f"Candidate models: {len(fresh)} ({len(skipped)} skipped as failing)")
    return 0


def write_output(name, value):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"{name}={value}\n")
    else:
        print(f"{name}={value}")


if __name__ == "__main__":
    sys.exit(main())
