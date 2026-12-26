"""Shared memory of which free models work, used by every chief job (#771).

It lives privately in the scheduler worker (worker/worker.js). A model that
failed twice or more since it last worked, within 24 hours, is skipped. The
memory is optional: without the key, or when the worker cannot be reached,
every job runs without it.
"""

import json
import os
import re
import urllib.request

URL = "https://hothsys-chief-scheduler.hothsys.workers.dev/model-health"
FAILURES_TO_SKIP = 2
MAX_ITEMS = 200
MODEL_ID = re.compile(r"[A-Za-z0-9~._/-]{1,120}:free")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never send the key anywhere else


opener = urllib.request.build_opener(NoRedirect())


def result(model, ok):
    return {"model": model.removeprefix("openrouter/"), "ok": bool(ok)}


def valid(model):
    return isinstance(model, str) and bool(MODEL_ID.fullmatch(model))


def clean(rows):
    """Only well-formed results for free models; anything else is dropped."""
    return [
        {"model": r["model"], "ok": r["ok"]}
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict) and valid(r.get("model")) and isinstance(r.get("ok"), bool)
    ][-MAX_ITEMS:]


def call(body=None):
    """GET, or POST a body. None when the memory is not available."""
    key = os.environ.get("CHIEF_STATE_KEY")
    if not key:
        return None
    req = urllib.request.Request(
        URL,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "hothsys-chief",
        },
        method="GET" if body is None else "POST",
    )
    try:
        with opener.open(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")
    except Exception as e:
        print(f"::warning::model memory not reachable ({type(e).__name__})")
        return None


def read():
    """(saved free-model list or None, recent failures per model)."""
    data = call()
    if not isinstance(data, dict):
        return None, {}
    models = data.get("models")
    if isinstance(models, list):
        models = [m for m in models if valid(m)][:MAX_ITEMS] or None
    else:
        models = None
    failures = data.get("failures")
    failures = failures if isinstance(failures, dict) else {}
    return models, {m: n for m, n in failures.items() if valid(m) and isinstance(n, int)}


def report(results=(), models=None):
    """Send what this job saw. True when the memory took it."""
    body = {"results": clean(list(results))}
    if models:
        body["models"] = [m for m in models if valid(m)][:MAX_ITEMS]
    if not body["results"] and not body.get("models"):
        return False
    return call(body) is not None


def skipped(failures, results=()):
    """Models to leave out: saved failures, plus this run's results in order."""
    counts = dict(failures)
    for r in results:
        counts[r["model"]] = 0 if r["ok"] else counts.get(r["model"], 0) + 1
    return {m for m, n in counts.items() if n >= FAILURES_TO_SKIP}
