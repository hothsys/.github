"""Instruction files steer the automation itself, so they classify risk:high like .github/**,
while routine docs and application code keep their current classification (#587). No network."""
import importlib.util, pathlib

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gate", root / ".github/scripts/chief/gate.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "got", repr(a), "want", repr(b))

check("root AGENTS.md is high", g.risk_of(["AGENTS.md"], 5, [], [])[0], "high")
check("nested AGENTS.md is high", g.risk_of(["docs/AGENTS.md"], 5, [], [])[0], "high")
check(".github AGENTS.md stays high", g.risk_of([".github/AGENTS.md"], 5, [], [])[0], "high")
for path in ["CLAUDE.md","docs/CLAUDE.md","GEMINI.md",".github/muse-instructions.md","muse-instructions.md",".cursorrules"]:
    check(path+" is high", g.risk_of([path], 5, [], [])[0], "high")
check("README stays low", g.risk_of(["README.md"], 5, [], [])[0], "low")
check("docs stay low", g.risk_of(["docs/usage.md"], 5, [], [])[0], "low")
check("application code stays medium", g.risk_of(["app/main.py"], 50, [], [])[0], "medium")
print("FAILURES:", fails) if fails else print("all instruction-path checks passed")
raise SystemExit(1 if fails else 0)
