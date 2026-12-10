"""Tests for the chief policy check (#126): version gate, trigger/schedule rule,
policy-edit owner review, caller removal, and the App-permission audit. No network."""
import importlib.util
import json
import pathlib
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_policy", root / ".github/scripts/chief/policy.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
fails = 0


def check(name, a, b):
    global fails
    if a == b:
        print("ok  ", name)
    else:
        print("FAIL", name, a, b)
        fails += 1


POLICY = {
    "version": 1,
    "labels": {"chief_only": ["risk:*", "needs-human"], "chief_actors": ["admiral-worlock[bot]", "hgosalia"]},
    "tags": {"movable": ["v2"], "mover": "move-tag.yml"},
    "triggers": {"rule": "no schedule:", "allowed": ["workflow_dispatch"]},
    "app_permissions": {"actions": "write", "contents": "write", "statuses": "write"},
    "merge": {"merger": "hgosalia"},
}


def policy_file(doc):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(doc, fh)
        return fh.name


# load_policy
check("good policy loads", p.load_policy(policy_file(POLICY))["version"], 1)
for name, doc in [
    ("newer version fails loudly", dict(POLICY, version=2)),
    ("missing knob fails loudly", {k: v for k, v in POLICY.items() if k != "tags"}),
]:
    try:
        p.load_policy(policy_file(doc))
        check(name, "no error", "RuntimeError")
    except RuntimeError:
        check(name, "RuntimeError", "RuntimeError")

# carries_schedule
check("schedule trigger seen", p.carries_schedule("on:\n  schedule:\n    - cron: '0 6 * * *'\n"), True)
check("dispatch only is fine", p.carries_schedule("on:\n  workflow_dispatch:\n"), False)
check("commented schedule is fine", p.carries_schedule("on:\n  # schedule:\n"), False)
check("workflow_dispatch only", p.uses_chief_reusables("uses: hothsys/.github/.github/workflows/reusable-x.yml@v2"), True)
check("other reusable not chief", p.uses_chief_reusables("uses: octo/repo/.github/workflows/x.yml@v1"), False)

CALLER = "on:\n  pull_request:\njobs:\n  p:\n    uses: hothsys/.github/.github/workflows/reusable-chief-sweep.yml@v2\n"
CALLER_SCHED = "on:\n  schedule:\n    - cron: '0 6 * * *'\n  pull_request:\njobs:\n  p:\n    uses: hothsys/.github/.github/workflows/reusable-chief-sweep.yml@v2\n"


def fake_api(files, reviews=(), installation=None, issues=()):
    def get(path, method="GET", fields=None, paginate=False):
        if "/pulls/" in path and path.endswith("/files?per_page=100"):
            return files
        if "/pulls/" in path and "/reviews" in path:
            return [{"user": {"login": login}, "state": state} for login, state in reviews]
        if path.endswith("/installation"):
            return {"permissions": installation or {}}
        if "/issues" in path:
            return issues
        raise AssertionError("unexpected api call " + path)

    return get


def fake_files(mapping):
    def get(repo, path, ref):
        return mapping.get((path, ref))

    return get


R, BASE, HEAD = "hothsys/frayme", "bbb", "hhh"
W = ".github/workflows/chief-sweep.yml"

orig_api, orig_ft = p.api, p.file_text
try:
    # triggers: new schedule in a chief caller fails
    p.api = fake_api([{"filename": W, "status": "modified"}])
    p.file_text = fake_files({(W, HEAD): CALLER_SCHED, (W, BASE): CALLER})
    check("new schedule in caller fails", len(p.check_triggers(R, 7, BASE, HEAD)), 1)

    # pre-existing schedule is not re-failed
    p.file_text = fake_files({(W, HEAD): CALLER_SCHED, (W, BASE): CALLER_SCHED})
    check("pre-existing schedule passes", p.check_triggers(R, 7, BASE, HEAD), [])

    # no schedule at all passes
    p.file_text = fake_files({(W, HEAD): CALLER, (W, BASE): CALLER})
    check("no schedule passes", p.check_triggers(R, 7, BASE, HEAD), [])

    # a workflow not using chief reusables may carry a schedule
    OTHER = "on:\n  schedule:\n    - cron: '0 6 * * *'\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
    p.api = fake_api([{"filename": ".github/workflows/nightly.yml", "status": "added"}])
    p.file_text = fake_files({(".github/workflows/nightly.yml", HEAD): OTHER})
    check("non-chief workflow may schedule", p.check_triggers(R, 7, BASE, HEAD), [])

    # policy edit needs the owner's approval
    POL = ".github/chief-policy.json"
    p.api = fake_api([{"filename": POL, "status": "modified"}], reviews=())
    check("policy edit without owner review fails", len(p.check_policy_edit(R, 7, BASE, HEAD, "hgosalia")), 1)
    p.api = fake_api([{"filename": POL, "status": "modified"}], reviews=(("hgosalia", "APPROVED"),))
    check("policy edit with owner approval passes", p.check_policy_edit(R, 7, BASE, HEAD, "hgosalia"), [])
    p.api = fake_api([{"filename": POL, "status": "modified"}], reviews=(("VetchTheSpy", "APPROVED"),))
    check("peer approval alone does not clear a policy edit", len(p.check_policy_edit(R, 7, BASE, HEAD, "hgosalia")), 1)
    p.api = fake_api([{"filename": W, "status": "modified"}])
    check("untouched policy file passes", p.check_policy_edit(R, 7, BASE, HEAD, "hgosalia"), [])

    # caller removal
    CALLER_YML = ".github/workflows/chief-policy.yml"
    p.api = fake_api([{"filename": CALLER_YML, "status": "removed"}])
    check("deleted caller fails", len(p.check_caller_present(R, 7, HEAD)), 1)
    p.api = fake_api([])
    p.file_text = fake_files({})
    check("missing caller fails in hothsys/.github", len(p.check_caller_present("hothsys/.github", 7, HEAD)), 1)
    check("caller not yet adopted elsewhere passes", p.check_caller_present(R, 7, HEAD), [])

    # audit: missing or lower permission is drift, exact or higher matches
    p.api = fake_api([], installation={"actions": "read", "contents": "write", "statuses": "write"})
    check("weaker actions permission is drift", p.audit(R, POLICY, dry=True), 1)
    p.api = fake_api([], installation={"actions": "write", "contents": "write", "statuses": "write"})
    check("matching permissions pass", p.audit(R, POLICY, dry=True), 0)
    p.api = fake_api([], installation={"actions": "admin", "contents": "admin", "statuses": "admin"})
    check("higher permissions pass", p.audit(R, POLICY, dry=True), 0)
finally:
    p.api, p.file_text = orig_api, orig_ft

print("FAILURES:", fails) if fails else print("all ok")
raise SystemExit(1 if fails else 0)
