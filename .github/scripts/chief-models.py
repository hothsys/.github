#!/usr/bin/env python3
"""Build the live OpenRouter model list for chief runs, with shared cooldowns.

Usage:
  chief-models.py list                  write models=<csv> (openrouter/<id> form) to $GITHUB_OUTPUT
  chief-models.py cool MODEL [MODEL...] bench models for 15 minutes
  chief-models.py bench MODEL [MODEL...] bench models for 24 hours

list: GET $CHIEF_OPENROUTER_BASE/models (default openrouter.ai/api/v1; no key
needed), keep :free models whose supported_parameters include tools, order CHIEF_MODEL_PREFERRED first (env,
csv) then by context length, and drop models on cooldown. Cooldown state lives
in the repo's Actions cache as key names: chief-cool-<bucket>-<model> for a
15-minute bench after a 429/5xx/timeout, chief-bench-<day>-<model> for 24
hours after a 404 or "no endpoint". A repeat save of the same key fails
harmlessly. When the account's remaining free daily requests (GET
$CHIEF_OPENROUTER_BASE/key, OPENROUTER_API_KEY) is zero, the list is empty and the run skips.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

COOL_SECONDS = 900
BENCH_SECONDS = 86400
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


def safe(model):
    return re.sub(r"[^A-Za-z0-9_.-]", "-", model)


def cool_key(model, now):
    return f"chief-cool-{int(now // COOL_SECONDS)}-{safe(model)}"


def bench_key(model, now):
    return f"chief-bench-{int(now // BENCH_SECONDS)}-{safe(model)}"


def parse_cooled(keys, now):
    """Model names still inside their cooldown or bench window."""
    cooled = set()
    for key in keys:
        m = re.match(r"chief-cool-(\d+)-(.+)$", key)
        if m and (int(m.group(1)) + 1) * COOL_SECONDS > now:
            cooled.add(m.group(2))
            continue
        m = re.match(r"chief-bench-(\d+)-(.+)$", key)
        if m and (int(m.group(1)) + 1) * BENCH_SECONDS > now:
            cooled.add(m.group(2))
    return cooled


def list_cache_keys(repo):
    """Every chief cooldown/bench key in the repo cache, paginated.

    The job token can lack actions:read (caller permissions win over the
    reusable's); then the listing 403s and the run goes on with no cooldown
    state instead of failing.
    """
    keys, page = [], 1
    while True:
        try:
            out = subprocess.run(
                ["gh", "api", f"repos/{repo}/actions/caches?per_page=100&page={page}"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        except subprocess.CalledProcessError:
            print(
                "::warning::could not list the Actions cache (token lacks actions:read?); cooldowns not consulted"
            )
            return keys
        payload = json.loads(out)
        rows = payload.get("actions_caches", [])
        keys.extend(r["key"] for r in rows)
        if len(rows) < 100:
            return keys
        page += 1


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


def cache_call(results_url, token, method, body):
    """One call to the Actions cache service (v2, Twirp over JSON)."""
    path = "/twirp/github.actions.results.api.v1.CacheService/" + method
    req = urllib.request.Request(
        urllib.parse.urljoin(results_url, path),
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "hothsys-chief",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def save_cache(key):
    """Write a one-byte cache entry under key; a duplicate key fails harmless.

    Only the key name matters: list_cache_keys reads it back. A run step does
    not get the two ACTIONS_* values by itself; the workflow has to pass them.
    """
    results_url = os.environ.get("ACTIONS_RESULTS_URL")
    token = os.environ.get("ACTIONS_RUNTIME_TOKEN")
    if not results_url or not token:
        print(f"::warning::no cache service in this environment; cooldown for {key} not recorded")
        return False
    version = hashlib.sha256((key + "chief-models-v1").encode()).hexdigest()
    entry = {"key": key, "version": version}
    body = b"\n"
    try:
        created = cache_call(results_url, token, "CreateCacheEntry", entry)
        if not created.get("ok"):
            print(f"::warning::cache entry for {key} not created: {created.get('message', '')}")
            return False
        # The signed URL carries its own credential; the token is not sent to it.
        req = urllib.request.Request(
            created["signed_upload_url"],
            data=body,
            headers={"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream"},
            method="PUT",
        )
        urllib.request.urlopen(req, timeout=10).read()
        done = cache_call(
            results_url, token, "FinalizeCacheEntryUpload", {**entry, "size_bytes": str(len(body))}
        )
        if not done.get("ok"):
            print(f"::warning::cache entry for {key} not finalized: {done.get('message', '')}")
            return False
        return True
    except urllib.error.HTTPError as e:
        # 409 (already_exists) is the expected harmless repeat save.
        if e.code == 409:
            return True
        print(f"::warning::cache save for {key} failed: HTTP {e.code}")
        return False
    except Exception as e:
        print(f"::warning::cache save for {key} failed: {type(e).__name__}")
        return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    now = time.time()
    if cmd in ("cool", "bench"):
        models = sys.argv[2:]
        if not models:
            print(f"usage: chief-models.py {cmd} MODEL [MODEL...]")
            return 2
        keyfn = cool_key if cmd == "cool" else bench_key
        for model in models:
            model = model.removeprefix("openrouter/")
            save_cache(keyfn(model, now))
            print(f"{cmd}: {model}")
        return 0
    if cmd != "list":
        print(__doc__)
        return 2
    repo = os.environ.get("GITHUB_REPOSITORY")
    remaining = remaining_free_requests()
    if remaining == 0:
        print("No free OpenRouter requests left today; skipping the model run.")
        write_output("models", "")
        return 0
    if remaining is not None:
        print(f"Free requests remaining today: {remaining}")
    cooled = parse_cooled(list_cache_keys(repo), now) if repo else set()
    # CHIEF_MODEL_PREFERRED wins; unset, today's static list is the preference,
    # so the proven models lead until someone pins a list.
    preferred = [
        m.strip().removeprefix("openrouter/")
        for m in os.environ.get("CHIEF_MODEL_PREFERRED", "").split(",")
        if m.strip()
    ]
    if not preferred:
        preferred = static_models()
    try:
        fetched = fetch_free_models()
    except Exception as e:
        # A failed fetch falls back to the static list, so a blip never offers
        # fewer models than before rotation. Dropped models still disappear on
        # their own whenever the call succeeds.
        print(f"::warning::models call failed ({e}); falling back to today's static list")
        fetched = [(m, 0) for m in static_models()]
    models = order_models(fetched, preferred)
    fresh = [m for m in models if safe(m) not in cooled]
    skipped = [m for m in models if safe(m) in cooled]
    for m in skipped:
        print(f"Skipping {m}: on cooldown")
    if not fresh:
        print("Every free model is on cooldown.")
    # opencode wants provider-prefixed ids (openrouter/<id>); chief-digest.py
    # strips the prefix again for direct OpenRouter calls.
    write_output("models", ",".join("openrouter/" + m for m in fresh))
    print(f"Candidate models: {len(fresh)} ({len(skipped)} on cooldown)")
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
