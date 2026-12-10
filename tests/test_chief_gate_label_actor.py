"""Tests for the gate's label-actor enforcement (#126): chief-only labels applied
by a non-chief actor are removed and the comment names the actor. No network."""
import importlib.util
import json
import os
import pathlib
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gate", root / ".github/scripts/chief/gate.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = 0


def check(name, a, b):
    global fails
    if a == b:
        print("ok  ", name)
    else:
        print("FAIL", name, a, b)
        fails += 1


CHIEF = {"admiral-worlock[bot]", "hgosalia"}
ONLY = ["risk:*", "needs-human"]


def ev(label, actor):
    return {"event": "labeled", "label": {"name": label}, "actor": {"login": actor}}


# pure finder
check("chief-applied label stays", g.label_violations(["risk:high"], [ev("risk:high", "admiral-worlock[bot]")], ONLY, CHIEF), [])
check("owner-applied label stays", g.label_violations(["needs-human"], [ev("needs-human", "hgosalia")], ONLY, CHIEF), [])
check(
    "non-chief risk label is a violation",
    g.label_violations(["risk:low"], [ev("risk:low", "mindfazer")], ONLY, CHIEF),
    [("risk:low", "mindfazer")],
)
check(
    "non-chief needs-human is a violation",
    g.label_violations(["needs-human"], [ev("needs-human", "VetchTheSpy")], ONLY, CHIEF),
    [("needs-human", "VetchTheSpy")],
)
check("plain labels are not policed", g.label_violations(["bug"], [ev("bug", "mindfazer")], ONLY, CHIEF), [])
check("no event, no removal", g.label_violations(["risk:low"], [], ONLY, CHIEF), [])
check(
    "latest labeler wins",
    g.label_violations(["risk:low"], [ev("risk:low", "mindfazer"), ev("risk:low", "hgosalia")], ONLY, CHIEF),
    [],
)
check(
    "glob covers every risk level",
    g.label_violations(["risk:medium"], [ev("risk:medium", "mindfazer")], ONLY, CHIEF),
    [("risk:medium", "mindfazer")],
)

# policy loader: defaults when the file is absent, loud failure on unknown version
old = os.environ.get("POLICY")
try:
    os.environ["POLICY"] = "/tmp/definitely-no-such-policy.json"
    labels, actors = g.load_label_policy()
    check("missing policy file falls back to defaults", (labels, actors), (["risk:*", "needs-human"], CHIEF))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"version": 99, "labels": {}}, fh)
        path = fh.name
    os.environ["POLICY"] = path
    try:
        g.load_label_policy()
        check("unknown version fails loudly", "no error", "RuntimeError")
    except RuntimeError:
        check("unknown version fails loudly", "RuntimeError", "RuntimeError")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"version": 1, "labels": {"chief_only": ["risk:*"], "chief_actors": ["hgosalia"]}}, fh)
        path = fh.name
    os.environ["POLICY"] = path
    check("policy file drives the rule", g.load_label_policy(), (["risk:*"], {"hgosalia"}))
finally:
    if old is None:
        os.environ.pop("POLICY", None)
    else:
        os.environ["POLICY"] = old

print("FAILURES:", fails) if fails else print("all ok")
sys.exit(1 if fails else 0)
