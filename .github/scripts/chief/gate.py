#!/usr/bin/env python3
"""Admiral Worlock gate: the referee that uses NO AI.

For each open pull request it checks, with plain GitHub data:
  - has another trusted reviewer approved the CURRENT commit?
  - did anyone request changes? are there unresolved review threads?
  - is CI passing, still running, failing, or missing?
  - how risky are the changed files (low / medium / high)?
  - are the reviewers going back and forth too long?
Then it (a) keeps ONE report comment up to date, (b) sets risk labels, and in stage 2
(c) sets the commit status "chief-of-staff" and (d) merges risk:low PRs that are fully green.
Verified low-risk Dependabot patch/minor PRs require current-head peer approval and
passing CI before auto-merge. The existing exception remains for other dependency bots.
The bump comes from the verified manifest diff; unclear changes use normal review.

Environment: GH_TOKEN, REPO (owner/name), STAGE ("1", "2", "3", or "4"; 3 adds the risk:low dependency-bot auto-approve, #440), APPROVERS (JSON list of logins),
BOT_LOGIN, ADVISORY (comma-separated exact check names treated as advisory, #459; unset means every check is required).
Optional flag: --dry-run (print decisions, change nothing).
"""

import fnmatch
import json
import os
import re
import subprocess
import sys
import time

MARK_REPORT = "<!-- admiral-worlock-gate -->"
MARK_CI_RED = "<!-- admiral-worlock-ci-red sha="
POLICY_CHECK_NAMES = {"policy / chief-policy", "chief-policy"}
POLICY_OWNER_FINDING = "FAIL .github/chief-policy.json changed without an approving review from @hgosalia (policy file edits need owner review)"
PR_POLICY_REPO = "hothsys/.github"
PR_POLICY_ADVISORY_CONTEXT = "chief-policy (advisory)"
OWN_STATUS = "chief-of-staff"
OWN_CHECK_PREFIX = "admiral-worlock"
STAGE4_HOLDS = {"hold", "on-hold", "do-not-merge", "no-chief"}
TRUSTED_ASSOC = {"OWNER", "MEMBER", "COLLABORATOR"}
DEPENDENCY_BOTS = {"dependabot[bot]", "renovate[bot]"}
DEPENDABOT_REVIEWERS = {"low": "mindfazer", "medium": "mindfazer", "high": "VetchTheSpy"}
MANUAL_TEST_NOTE_AUTHORS = frozenset({"hgosalia", "mindfazer", "vetchthespy"})
WORKFLOW_ONLY_GLOBS = [".github/workflows/**", ".github/actions/**"]

HIGH_GLOBS = [
    ".github/**",
    # Instruction files steer the automation itself; they never take the low-risk path.
    "**/AGENTS.md",
    "**/CLAUDE.md",
    "**/GEMINI.md",
    "**/.github/muse-instructions.md",
    "**/muse-instructions.md",
    "**/.cursorrules",
    "**/auth/**",
    "**/migrations/**",
    "infra/**",
    "**/infra/**",
    "terraform/**",
    "**/terraform/**",
    "**/Dockerfile",
    "**/docker-compose*",
    "**/.env*",
    "**/*secret*",
]
LOW_GLOBS = [
    "docs/**",
    "**/*.md",
    "tests/**",
    "**/tests/**",
    "test/**",
    "**/test/**",
    "**/*_test.*",
    "**/test_*.*",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*.png",
    "**/*.jpg",
    "**/*.jpeg",
    "**/*.gif",
    "**/*.webp",
    "**/*.ico",
    "**/.gitignore",
]
# Dependency manifests and lockfiles for the bot-low rule. A new
# ecosystem needs adding here or its bumps never classify low.
DEP_MANIFEST_GLOBS = [
    "**/package.json",
    "**/package-lock.json",
    "**/yarn.lock",
    "**/pnpm-lock.yaml",
    "**/requirements*.txt",
    "**/pyproject.toml",
    "**/Cargo.toml",
    "**/Cargo.lock",
    "**/go.mod",
    "**/go.sum",
    "**/Gemfile",
    "**/Gemfile.lock",
]
LOW_MAX_LINES, LOW_MAX_FILES, TOO_BIG = 100, 10, 1500
MAX_REVIEWS = 8


# ---------- small helpers ----------
def action_item_owners(body):
    """Logins named first on an open checkbox under an Action Items heading, lowercased, in order."""
    owners, inside = [], False
    for line in (body or "").splitlines():
        t = line.strip()
        if re.match(r"^(#{1,6}\s*|\*\*)action items\b", t, re.I):
            inside = True
            continue
        if inside and re.match(r"^#{1,6}\s", t):
            inside = False
        if inside:
            m = re.match(r"^[-*]\s*\[ \]\s.*?@([A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?)", t)
            if m and m.group(1).lower() not in owners:
                owners.append(m.group(1).lower())
    return owners


def owner_mismatch(body, assignees, routine):
    """Owners of open Action Items who are not an assignee and not a routine name (maintainers, the bot, reviewers).
    Nothing to compare when nobody is assigned."""
    have = {a.lower() for a in assignees}
    skip = have | {r.lower() for r in routine}
    return [] if not have else [o for o in action_item_owners(body) if o not in skip]


def _rx(pat):
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pat.startswith("**", i):
            out += ".*"
            i += 2
        elif pat[i] == "*":
            out += "[^/]*"
            i += 1
        elif pat[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pat[i])
            i += 1
    return re.compile("^" + out + "$")


def matches(path, globs):
    return any(_rx(g).match(path) for g in globs)


def codeowners_globs(text):
    """Approximate CODEOWNERS parsing. A lone '*' line (everything) is ignored on purpose."""
    globs = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pat = line.split()[0]
        if pat in ("*", "/*", "**"):
            continue
        anchored = pat.startswith("/")
        pat = pat.lstrip("/")
        base = pat if anchored else "**/" + pat
        if pat.endswith("/"):
            globs.append(base + "**")
        else:
            globs += [base, base.rstrip("/") + "/**"]
    return globs


def parse_json_stream(text):
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        obj, j = dec.raw_decode(text, i)
        out.append(obj)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def gh(args, check=True, stdin=None):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, input=stdin)
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


def api(path, paginate=False, method=None, fields=None):
    args = ["api", path]
    if paginate:
        args.append("--paginate")
    if method:
        args += ["-X", method]
    for k, v in (fields or {}).items():
        args += ["-f", f"{k}={v}"]
    out = gh(args)
    if not out.strip():
        return None
    objs = parse_json_stream(out)
    if paginate:
        merged = []
        for o in objs:
            if isinstance(o, list):
                merged += o
            elif isinstance(o, dict):
                for key in ("check_runs", "statuses"):
                    if key in o:
                        merged += o[key]
                if not any(k in o for k in ("check_runs", "statuses")):
                    merged.append(o)
        return merged
    return objs[0]


# ---------- the decision (pure function, easy to test) ----------
def uses_verified_gate_policy(stage):
    return bool(re.fullmatch(r"[1-9][0-9]{0,2}", stage)) and int(stage) >= 4


def latest_reviews(reviews, author, bot, approvers):
    latest = {}
    for r in sorted(reviews, key=lambda r: r.get("submitted_at") or ""):
        login = (r.get("user") or {}).get("login")
        if not login or login in (author, bot):
            continue
        trusted = login in approvers or r.get("author_association") in TRUSTED_ASSOC
        if not trusted:
            continue
        st = r.get("state")
        if st == "PENDING":
            continue
        if st == "COMMENTED" and login in latest:
            continue
        latest[login] = r
    return latest


def is_own_check(check):
    name = (check.get("name") or "").lower()
    return name in {OWN_CHECK_PREFIX, "admiral-worlock-gate"} or name.endswith(
        " / admiral-worlock-gate"
    )


def ci_state(check_runs, statuses):
    bad, wait, total = 0, 0, 0
    for c in check_runs or []:
        if OWN_CHECK_PREFIX in (c.get("name") or "").lower():
            continue
        total += 1
        if c.get("status") != "completed":
            wait += 1
        elif c.get("conclusion") not in ("success", "neutral", "skipped"):
            bad += 1
    for s in statuses or []:
        if s.get("context") == OWN_STATUS:
            continue
        total += 1
        if s.get("state") in ("failure", "error"):
            bad += 1
        elif s.get("state") == "pending":
            wait += 1
    if bad:
        return "failing"
    if wait:
        return "pending"
    return "passing" if total else "none"


def risk_of(files, lines, labels, owner_globs, high_globs=None):
    reasons = []
    if lines > TOO_BIG:
        return "high", [f"too big ({lines:d} changed lines)"]
    high = [f for f in files if matches(f, high_globs or HIGH_GLOBS) or matches(f, owner_globs)]
    if high:
        risk = "high"
        reasons.append("sensitive path: " + high[0])
    elif (
        files
        and all(matches(f, LOW_GLOBS) for f in files)
        and lines <= LOW_MAX_LINES
        and len(files) <= LOW_MAX_FILES
    ):
        risk = "low"
    else:
        risk = "medium"
    order = {"low": 0, "medium": 1, "high": 2}
    for lab in labels:
        if lab == "risk:high":
            risk = "high"
            reasons.append("labeled risk:high")
        elif lab == "risk:medium" and order[risk] < 1:
            risk = "medium"
            reasons.append("labeled risk:medium")
    return risk, reasons


def _ver(v):
    nums = re.findall(r"\d+", v)
    return tuple(int(x) for x in ([*nums, "0", "0", "0"])[:3]) if nums else None


def _classify(a, b, strict=False):
    """Semver delta between two version strings: major, minor, patch, or None when it cannot be read
    (unparseable or equal; with strict, also a downgrade)."""
    a, b = _ver(a), _ver(b)
    if a is None or b is None or a == b or (strict and b < a):
        return None
    if a[0] != b[0]:
        return "major"
    if a[1] != b[1]:
        return "minor"
    return "patch"


LOCKFILES = {
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
}
NPM_LINE = re.compile(r'^\s*"([^"]+)"\s*:\s*"[\^~>=<\s]*([0-9][0-9A-Za-z.\-+]*)"\s*,?\s*$')
PIP_LINE = re.compile(
    r"^\s*([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*(?:===|==|~=|>=|<=|>|<)\s*([0-9][0-9A-Za-z.\-+]*)\s*(?:;[^#]*)?(?:#.*)?$"
)


def bump_from_patches(entries):
    """Bump type read from the manifest diffs (package.json, requirements*.txt) of a dependency PR, for
    verified dependency changes. The largest delta wins. Returns None, so a
    human merges, when anything is unclear: a file that is not a manifest or lockfile, a missing patch,
    a changed line that is not a plain dependency version, a dependency added or removed, or a downgrade."""
    rank = {"patch": 1, "minor": 2, "major": 3}
    best, seen = None, False
    for f in entries or []:
        name = f.get("filename") or ""
        base = name.rsplit("/", 1)[-1]
        if base in LOCKFILES:
            continue
        if base == "package.json":
            rx = NPM_LINE
        elif re.fullmatch(r"requirements[\w.\-]*\.txt", base):
            rx = PIP_LINE
        else:
            return None
        patch = f.get("patch")
        if not patch:
            return None
        old, new = {}, {}
        for line in patch.split("\n"):
            if line[:1] not in ("-", "+") or line[:3] in ("---", "+++"):
                continue
            m = rx.match(line[1:])
            if not m:
                return None
            versions = old if line[0] == "-" else new
            if m.group(1) in versions:
                return None
            versions[m.group(1)] = m.group(2)
        if not old or set(old) != set(new):
            return None
        for dep in old:
            d = _classify(old[dep], new[dep], strict=True)
            if d is None:
                return None
            if best is None or rank[d] > rank[best]:
                best = d
        seen = True
    return best if seen else None


TITLE_BUMP = re.compile(r"\bfrom v?(\d+(?:\.\d+)*[\w.\-+]*) to v?(\d+(?:\.\d+)*[\w.\-+]*)")
BODY_BUMP = re.compile(r"^Updates `[^`]+` from v?(\d[\w.\-+]*) to v?(\d[\w.\-+]*)", re.M)


def has_major_bump(pr, dep_bot):
    """True when any dependency in the PR moves to another major version, for any author.

    This only raises risk to high, so unlike bump_from_patches it does not need a
    verified head or a clean diff: one readable major change is enough. Dependency bots also state
    versions in the title and body, which covers manifests whose diffs are not parsed here."""
    for f in pr.get("_patches") or []:
        base = (f.get("filename") or "").rsplit("/", 1)[-1]
        if base == "package.json":
            rx = NPM_LINE
        elif re.fullmatch(r"requirements[\w.\-]*\.txt", base):
            rx = PIP_LINE
        else:
            continue
        old, new = {}, {}
        for line in (f.get("patch") or "").split("\n"):
            m = rx.match(line[1:]) if line[:1] in ("-", "+") else None
            # "version" is the project's own version, not a dependency.
            if m and m.group(1) != "version":
                (old if line[0] == "-" else new)[m.group(1)] = m.group(2)
        if any(_classify(old[name], new[name]) == "major" for name in old.keys() & new.keys()):
            return True
    if not dep_bot:
        return False
    stated = TITLE_BUMP.findall(pr.get("title") or "") + BODY_BUMP.findall(pr.get("body") or "")
    return any(_classify(a, b) == "major" for a, b in stated)


# ---------- Dependabot PR to security audit issue link (#812) ----------
AUDIT_MARKER = "<!-- osv-scanner-audit -->"


def _version_key(v):
    """Comparable key for a version string, or None when it cannot be read.
    Numeric components compare numerically; a release outranks its prereleases."""
    m = re.fullmatch(
        r"v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?", (v or "").strip()
    )
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums += (0,) * max(0, 4 - len(nums))
    pre = m.group(2)
    if pre is None:
        return (nums, (1,))
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (nums, (0, parts))


def _norm_pkg(name):
    return re.sub(r"[-_.]+", "-", (name or "").strip().strip("`").lower())


def parse_audit_packages(body):
    """(package, fixed version, source file) rows from an audit issue table, or None
    when the table cannot be read. A row whose fixed version cannot be read (for
    example "--", no fix released yet) keeps fixed=None: that finding is not fixed,
    so the verdict is False and any closing line comes off, not None."""
    rows, cols = [], None
    for line in (body or "").splitlines():
        t = line.strip()
        if not t.startswith("|"):
            continue
        cells = [c.strip() for c in t.strip("|").split("|")]
        lowered = [c.lower() for c in cells]
        if "package" in lowered and "fixed version" in lowered:
            cols = (
                lowered.index("package"),
                lowered.index("fixed version"),
                lowered.index("source") if "source" in lowered else None,
            )
            continue
        if cols is None or all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
            continue
        if len(cells) <= max(c for c in cols if c is not None):
            return None
        package = re.sub(r"\s*\((?:dev|prod)\)\s*$", "", cells[cols[0]].strip("` ")).strip()
        fixed = cells[cols[1]].strip("` ")
        source = cells[cols[2]].strip("` ") if cols[2] is not None else ""
        if not package or not source:
            return None
        rows.append((package, fixed if _version_key(fixed) is not None else None, source))
    return rows or None


def _add_version(out, name, version):
    if name and _version_key(version) is not None:
        out.setdefault(_norm_pkg(name), []).append(version.strip())


def head_package_versions(source, text):
    """{normalized package: [versions]} read from one manifest or lockfile at the PR
    head, or None when the format is not one the gate can read."""
    base = (source or "").rsplit("/", 1)[-1]
    out = {}
    try:
        if base in ("package-lock.json", "npm-shrinkwrap.json", "Pipfile.lock", "composer.lock"):
            data = json.loads(text)
            if base == "composer.lock":
                for pkg in data.get("packages", []) + data.get("packages-dev", []):
                    _add_version(out, pkg.get("name"), pkg.get("version") or "")
            elif base == "Pipfile.lock":
                for section in ("default", "develop"):
                    for name, spec in (data.get(section) or {}).items():
                        _add_version(out, name, (spec.get("version") or "").lstrip("="))
            else:
                for path, spec in (data.get("packages") or {}).items():
                    if "node_modules/" in path and isinstance(spec, dict):
                        _add_version(
                            out, path.rsplit("node_modules/", 1)[1], spec.get("version") or ""
                        )

                def walk(deps):
                    for name, spec in (deps or {}).items():
                        if isinstance(spec, dict):
                            _add_version(out, name, spec.get("version") or "")
                            walk(spec.get("dependencies"))

                walk(data.get("dependencies"))
        elif base == "package.json":
            data = json.loads(text)
            for section in (
                "dependencies",
                "devDependencies",
                "peerDependencies",
                "optionalDependencies",
            ):
                for name, spec in (data.get(section) or {}).items():
                    m = re.fullmatch(r"[\^~>=<\s]*v?(\d[0-9A-Za-z.\-+]*)", str(spec).strip())
                    if m:
                        _add_version(out, name, m.group(1))
        elif base == "yarn.lock":
            names = []
            for line in text.splitlines():
                if line and not line[0].isspace() and line.rstrip().endswith(":"):
                    names = []
                    for entry in line.rstrip()[:-1].split(","):
                        entry = entry.strip().strip('"')
                        m = re.match(r"((?:@[^/]+/)?[^@]+)@", entry)
                        if m:
                            names.append(m.group(1))
                else:
                    m = re.match(r'\s+version[: ]\s*"?([^"\s]+)"?', line)
                    if m:
                        for name in names:
                            _add_version(out, name, m.group(1))
        elif base == "pnpm-lock.yaml":
            for m in re.finditer(
                r"(?m)^\s+'?/?((?:@[^/@'\s]+/)?[^/@'\s:]+)@(\d[^'\s:(]*)'?\s*:", text
            ):
                _add_version(out, m.group(1), m.group(2))
        elif re.fullmatch(r"requirements[\w.\-]*\.txt", base):
            for line in text.splitlines():
                m = PIP_LINE.match(line)
                if m and "==" in line:
                    _add_version(out, m.group(1), m.group(2))
        elif base in ("uv.lock", "poetry.lock", "Cargo.lock"):
            for block in re.split(r"\[\[package\]\]", text)[1:]:
                name = re.search(r'(?m)^name\s*=\s*"([^"]+)"', block)
                version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', block)
                if name and version:
                    _add_version(out, name.group(1), version.group(1))
        elif base == "pyproject.toml":
            for m in re.finditer(
                r'"([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*(?:===|==)\s*([0-9][0-9A-Za-z.\-+!]*)"', text
            ):
                _add_version(out, m.group(1), m.group(2))
        elif base == "go.mod":
            for m in re.finditer(
                r"(?m)^\s*(?:require\s+)?([\w.\-/]+)\s+(v\d[0-9A-Za-z.\-+]*)\s*(?://.*)?$", text
            ):
                _add_version(out, m.group(1), m.group(2))
        elif base == "Gemfile.lock":
            for m in re.finditer(r"(?m)^    ([A-Za-z0-9_.\-]+) \(([0-9][0-9A-Za-z.\-]*)\)$", text):
                _add_version(out, m.group(1), m.group(2))
        else:
            return None
    except (ValueError, AttributeError, TypeError):
        return None
    return out or None


def audit_fix_verdict(issue, read_source, read_base_source=None):
    """True when every package in the audit issue is at its fixed version or later at
    the PR head and this PR is what fixed at least one of them (below its fixed
    version at the base, at or above it at the head), False when the head is readable
    and some package is not fixed, a finding has no fixed version yet, or every
    package was already fixed at the base (an unrelated PR gets no closing line),
    None when the versions at head or base cannot be read (then nothing is added or
    removed). read_source(path) returns the file text at head, or None;
    read_base_source(path) does the same at the PR base."""
    rows = parse_audit_packages(issue.get("body"))
    if rows is None:
        return None
    if any(fixed is None for _, fixed, _ in rows):
        return False
    caches = [{}, {}]

    def versions(reader, cache, package, source):
        if reader is None:
            return None
        if source not in cache:
            text = reader(source)
            cache[source] = head_package_versions(source, text) if text is not None else None
        return (cache[source] or {}).get(_norm_pkg(package))

    crossed, base_unreadable = False, False
    for package, fixed, source in rows:
        head_versions = versions(read_source, caches[0], package, source)
        if not head_versions:
            return None
        if any(_version_key(v) < _version_key(fixed) for v in head_versions):
            return False
        base_versions = versions(read_base_source, caches[1], package, source)
        if not base_versions:
            base_unreadable = True
        elif any(_version_key(v) < _version_key(fixed) for v in base_versions):
            crossed = True
    if crossed:
        return True
    return None if base_unreadable else False


def audit_link_body(body, number, verdict):
    """PR body with the standalone Closes line for the audit issue added (verdict
    True, exactly once) or removed (False). None leaves the body unchanged.
    Everything else in the body is preserved."""
    body = body or ""
    if verdict is None:
        return body
    line = re.compile(rf"(?m)^[ \t]*Closes #{number:d}[ \t]*\r?\n?")
    if verdict:
        found = line.findall(body)
        if len(found) == 1:
            return body
        if found:
            seen = [False]

            def keep(m):
                if seen[0]:
                    return ""
                seen[0] = True
                return m.group(0)

            return line.sub(keep, body)
        return (
            (body.rstrip() + f"\n\nCloses #{number:d}\n")
            if body.strip()
            else f"Closes #{number:d}\n"
        )
    return line.sub("", body)


def is_audit_issue(issue):
    return (
        issue.get("state") == "open"
        and "pull_request" not in issue
        and (issue.get("user") or {}).get("login") == "github-actions[bot]"
        and AUDIT_MARKER in (issue.get("body") or "")
    )


def sync_dependabot_audit_link(repo, d):
    """On each gate pass over a Dependabot PR, keep its Closes line for the repo's
    open security audit issue in step with the PR head (#812). A refusal or an
    unreadable head changes nothing and never blocks the rest of the gate."""
    if d.get("author") != "dependabot[bot]":
        return
    number, head = d["number"], d["head"]
    try:
        issues = [
            i
            for i in api(f"repos/{repo}/issues?state=open&per_page=100", paginate=True) or []
            if is_audit_issue(i)
        ]
        if not issues:
            return
        pr = api(f"repos/{repo}/pulls/{number:d}")
        if (pr.get("head") or {}).get("sha") != head or pr.get("state") != "open":
            return

        def reader(ref):
            def read_source(path):
                if not ref:
                    return None
                try:
                    from urllib.parse import quote

                    return gh(
                        [
                            "api",
                            "-H",
                            "Accept: application/vnd.github.raw+json",
                            f"repos/{repo}/contents/{quote(path)}?ref={ref}",
                        ]
                    )
                except RuntimeError:
                    return None

            return read_source

        read_head = reader(head)
        read_base = reader((pr.get("base") or {}).get("sha"))
        body = pr.get("body") or ""
        for issue in issues:
            verdict = audit_fix_verdict(issue, read_head, read_base)
            body = audit_link_body(body, issue["number"], verdict)
        if body != (pr.get("body") or ""):
            api(f"repos/{repo}/pulls/{number:d}", method="PATCH", fields={"body": body})
            print(f"PR #{number:d}: audit issue link synced")
    except RuntimeError as exc:
        print(f"PR #{number:d}: audit issue link not confirmed: {exc}")


def decide(pr, files, reviews, unresolved, check_runs, statuses, owner_globs, cfg):
    author = pr["user"]["login"]
    dep_bot = author in DEPENDENCY_BOTS
    head = pr["head"]["sha"]
    verified = dep_bot and pr.get("_verified_dependency_head") == head
    bump = bump_from_patches(pr.get("_patches")) if verified else None
    bump_src = "diff" if bump else None
    major = bump == "major" or has_major_bump(pr, dep_bot)
    labels = [label["name"] for label in pr.get("labels", [])]
    lines = pr.get("additions", 0) + pr.get("deletions", 0)
    risk, risk_reasons = risk_of(files, lines, labels, owner_globs)
    size = lines
    if lines > LOW_MAX_LINES and author == "dependabot[bot]" and bump in ("patch", "minor"):
        rows = pr["_patches"]
        counts = {f["filename"]: f.get("changes") for f in rows if f.get("status") == "modified"}
        if (
            "risk:medium" not in labels
            and len(counts) == len(files) == len(rows)
            and counts.keys() == set(files)
            and all(type(n) is int and n >= 0 for n in counts.values())
            and sum(counts.values()) == lines
        ):
            size = sum(n for f, n in counts.items() if not matches(f, ["**/package-lock.json"]))
    if pr.get("_codeowners_unreadable"):
        # An owner file we could not verify is not an empty one: fail closed.
        risk = "high"
        risk_reasons.append("CODEOWNERS could not be verified")
    if (
        dep_bot
        and risk == "medium"
        and "labeled risk:medium" not in risk_reasons
        and files
        and len(files) <= LOW_MAX_FILES
        and size <= LOW_MAX_LINES
        and all(matches(f, DEP_MANIFEST_GLOBS) for f in files)
    ):
        risk, risk_reasons = "low", ["bounded dependency manifest/lockfile changes only"]
    if major:
        risk = "high"
        risk_reasons.append("major dependency version bump")
    dependency_auto_merge = (
        dep_bot
        and verified
        and bool(files)
        and all(matches(f, DEP_MANIFEST_GLOBS) for f in files)
        and (cfg["stage"] in ("2", "3") or uses_verified_gate_policy(cfg["stage"]))
        and risk == "low"
        and bump in ("patch", "minor")
    )
    dependency_exception = dependency_auto_merge and author != "dependabot[bot]"
    latest = latest_reviews(reviews, author, cfg["bot"], cfg["approvers"])
    approved_now = [
        login
        for login, r in latest.items()
        if r["state"] == "APPROVED" and r.get("commit_id") == head
    ]
    approved_old = [
        login
        for login, r in latest.items()
        if r["state"] == "APPROVED" and r.get("commit_id") != head
    ]
    changes = [login for login, r in latest.items() if r["state"] == "CHANGES_REQUESTED"]
    counted = [
        r
        for r in reviews
        if (r.get("user") or {}).get("login") not in (author, cfg["bot"], None)
        and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED")
        and (
            (r["user"]["login"] in cfg["approvers"]) or r.get("author_association") in TRUSTED_ASSOC
        )
    ]
    n_reviews = len(counted)
    n_changes = len([r for r in counted if r["state"] == "CHANGES_REQUESTED"])
    ci = ci_state(check_runs, statuses)
    held = "needs-human" in labels or (
        uses_verified_gate_policy(cfg["stage"])
        and bool({name.casefold() for name in labels} & STAGE4_HOLDS)
    )
    # #459: a configured list of advisory check names (CHIEF_GATE_ADVISORY, exact check names,
    # not job ids). Unset means every check is required. An approved PR whose only red checks
    # are advisory is awaiting a human merge, not "waiting", and gets no red-CI nudge.
    failing_all = _failing_names(check_runs, statuses)
    advisory = (cfg.get("advisory") or set()) - NEVER_ADVISORY
    advisory_failures = sorted({n for n in failing_all if n in advisory})
    required_failures = [n for n in failing_all if n not in advisory]
    advisory_only = ci == "failing" and bool(failing_all) and not required_failures

    if pr.get("mergeable_state") == "dirty":
        state, why = "failure", "merge conflicts: the author rebases on main"
    elif changes:
        state, why = "failure", "changes requested by " + ", ".join(sorted(changes))
    elif ci == "failing" and not advisory_only:
        state, why = "failure", "CI is failing"
    elif not approved_now and not dependency_exception:
        state = "pending"
        why = "waiting for a peer approval on the latest commit" + (
            " (the approval is for an older commit)" if approved_old else ""
        )
    elif unresolved > 0:
        state, why = "pending", f"{unresolved:d} unresolved review thread(s)"
    elif ci == "pending":
        state, why = "pending", "CI is still running"
    elif dependency_exception:
        state = "success"
        why = (
            (
                "dependency bump ({}{}), no peer approval needed".format(
                    bump, ", read from the diff" if bump_src == "diff" else ""
                )
            )
            if bump
            else "dependency bump, but the version delta could not be parsed"
        )
    else:
        why = "peer-approved on the latest commit, no open threads"
        if advisory_only:
            why += ", only advisory checks failing: " + ", ".join(advisory_failures)
        elif ci == "passing":
            why += ", CI passing"
        else:
            why += ", but no CI checks found"
        state = "success"

    # A real stalemate: one reviewer approved the latest commit while another asked for changes
    # on that same commit, or the review count is very high. Each fixed round of change requests is normal.
    changes_now = [
        login
        for login, r in latest.items()
        if r["state"] == "CHANGES_REQUESTED" and r.get("commit_id") == head
    ]
    split = bool(approved_now) and bool(changes_now)
    escalate = not dep_bot and (split or (not approved_now and n_reviews >= MAX_REVIEWS))
    action = "wait"
    auto3 = False
    if escalate:
        action = "escalate"
    elif state == "success" and dep_bot:
        action = (
            "merge"
            if (
                dependency_auto_merge
                and (approved_now or dependency_exception)
                and ci == "passing"
                and not held
            )
            else "wait_human"
        )
        auto3 = (
            action == "merge"
            and dependency_exception
            and (cfg["stage"] == "3" or uses_verified_gate_policy(cfg["stage"]))
        )
    elif state == "success":
        if (cfg["stage"] in ("2", "3") and risk == "low" and ci == "passing" and not held) or (
            uses_verified_gate_policy(cfg["stage"])
            and risk in ("low", "medium")
            and ci == "passing"
            and not held
        ):
            action = "merge"
        else:
            action = "wait_human"
    if risk == "high" and state == "success":
        action = "wait_human" if action != "escalate" else action
    if (
        uses_verified_gate_policy(cfg["stage"])
        and action == "merge"
        and not pr.get("_stage4_proven")
    ):
        action, auto3 = "wait_human", False
    # Ask only the three maintainers who can add manual app test steps.
    # Workflow-only changes are proved in CI. This note never changes the gate.
    needs_manual_steps = author.casefold() in MANUAL_TEST_NOTE_AUTHORS and any(
        not matches(f, LOW_GLOBS) and not matches(f, WORKFLOW_ONLY_GLOBS) for f in files
    )
    no_how_to_test = needs_manual_steps and "how to test" not in (pr.get("body") or "").lower()
    return {
        "number": pr["number"],
        "head": head,
        "base": (pr.get("base") or {}).get("sha"),
        "author": author,
        "state": state,
        "why": why,
        "risk": risk,
        "risk_reasons": risk_reasons,
        "no_how_to_test": no_how_to_test,
        "auto3": auto3,
        "advisory_only": advisory_only,
        "advisory_failures": advisory_failures,
        "dep_bot": dep_bot,
        "dependency_exception": dependency_exception,
        "bump": bump,
        "major": major,
        "bump_src": bump_src,
        "action": action,
        "ci": ci,
        "checks": external_check_snapshot(check_runs, statuses)
        if uses_verified_gate_policy(cfg["stage"])
        else (),
        "unresolved": unresolved,
        "approved_by": sorted(approved_now),
        "changes_by": sorted(changes),
        "n_reviews": n_reviews,
        "n_changes": n_changes,
        "files": len(files),
        "lines": lines,
        "held": held,
        "labels": labels,
        "requested": sorted(
            (u.get("login") or "") for u in pr.get("requested_reviewers", []) if u.get("login")
        ),
        "assignees": sorted(
            (a.get("login") or "") for a in pr.get("assignees", []) if a.get("login")
        ),
        "owner_mismatch": owner_mismatch(
            pr.get("body"),
            [a.get("login") or "" for a in pr.get("assignees", [])],
            set(cfg["approvers"])
            | {cfg["bot"]}
            | {u.get("login") or "" for u in pr.get("requested_reviewers", [])}
            | {login for login in latest},
        ),
    }


def status_text(d):
    """Commit-status description: the reason leads, the risk follows in parentheses.
    "CI is still running (risk: high)", never "high risk: CI is still running" (#422)."""
    return ("{} (risk: {})".format(d["why"], d["risk"]))[:140]


def next_step_text(d, stage):
    if uses_verified_gate_policy(stage) and d["action"] == "merge":
        return (
            "Automatic Stage 4 merge pending: the Admiral merges this once a fresh check passes, "
            "which can be within minutes. Add the `hold` label to stop it."
        )
    if d.get("merge_refused"):
        return (
            "Ready for a human to press Merge. The automatic merge was refused: "
            + d["merge_refused"]
        )
    if d["action"] == "merge" and d.get("auto3"):
        return (
            "Admiral Worlock auto-approves and merges this risk:low dependency bump ({}).".format(
                d["bump"]
            )
        )
    if d["action"] == "merge" and d.get("dependency_exception"):
        return (
            "Admiral Worlock will merge this dependency bump ({}), no peer approval needed.".format(
                d["bump"]
            )
        )
    if d["action"] == "merge":
        return f"Admiral Worlock will merge this one (risk:{d['risk']}, everything green)."
    if d["action"] == "wait_human" and d.get("dep_bot"):
        if d.get("major") or d["bump"] == "major":
            return "Major version bump: a human merges."
        if d["bump"] is None and d["ci"] == "passing":
            return "The version bump could not be parsed: a human merges."
        if d["ci"] != "passing":
            return "Waiting on green CI before this dependency bump can merge."
        return "Ready for a human to press Merge."
    if (
        d.get("dep_bot")
        and d["state"] == "pending"
        and not d["dependency_exception"]
        and not d["approved_by"]
    ):
        return "Waiting for independent approval on the latest commit."
    if d["action"] == "escalate":
        return (
            "The reviewers disagree on the latest commit."
            if d.get("approved_by") and d.get("changes_by")
            else "Many review rounds on this PR."
        )
    if d["action"] == "wait_human":
        who = (
            "A human must review and merge it (high risk)."
            if d["risk"] == "high"
            else "Ready for a human to press Merge."
        )
        if d["risk"] == "low" and stage not in ("2", "3") and not uses_verified_gate_policy(stage):
            who = "Ready. In stage 2 this low-risk PR would be merged automatically; for now a human merges."
        if d["held"]:
            who += " (A hold label is set.)"
        return who
    return "Waiting. Nothing for the Boss to do yet."


def policy_owner_failure(log):
    """A policy job can also fail for repo rules. Only the owner-only result is quiet."""
    findings = []
    for line in log.splitlines():
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        clean = re.sub(r"^\d{4}-\d\d-\d\dT[0-9:.]+Z +", "", clean)
        if clean.startswith("FAIL "):
            findings.append(clean)
    return findings == [POLICY_OWNER_FINDING]


def owner_policy_check_names(repo, head, check_runs):
    """Read only this head's known policy job log; a lookalike or unknown log is not proof."""
    by_name = {}
    for c in check_runs or []:
        name = c.get("name")
        if (
            name in POLICY_CHECK_NAMES
            and c.get("status") == "completed"
            and c.get("conclusion") == "failure"
        ):
            by_name.setdefault(name, []).append(c)
    quiet = []
    for name, red in by_name.items():
        for check in red:
            link = check.get("details_url") or ""
            source = re.fullmatch(
                r"https://github\.com/" + re.escape(repo) + r"/actions/runs/[0-9]+/job/([0-9]+)",
                link,
            )
            if (
                not source
                or (check.get("app") or {}).get("slug") != "github-actions"
                or check.get("head_sha") != head
            ):
                break
            try:
                log = gh(["api", f"repos/{repo}/actions/jobs/{source[1]}/logs"])
            except RuntimeError:
                break
            if not policy_owner_failure(log):
                break
        else:
            quiet.append(name)
    return quiet


def has_ci_red_notice(comments, head, bot):
    marker = MARK_CI_RED + head + " -->"
    return any(
        (comment.get("user") or {}).get("login") == bot
        and (comment.get("body") or "").partition("\n")[0] == marker
        for comment in comments
    )


def red_notice(d, comments, cfg):
    if d["ci"] != "failing" or d.get("advisory_only") or not cfg.get("ci_red_nudge", True):
        return None
    failures = d.get("failing", [])
    owner_only = d.get("owner_policy_checks", [])
    remaining = [name for name in failures if name not in owner_only]
    if (owner_only and not remaining) or has_ci_red_notice(comments, d["head"], cfg["bot"]):
        return None
    return ci_red_body(d, remaining[:5], cfg["agents"])


def ci_red_body(d, failing, agents):
    """One plain reminder for a red head commit. Only agent logins are mentioned, never the owner."""
    who = []
    for login in [d["author"], *d.get("requested", [])]:
        if login in agents and login not in who:
            who.append(login)
    if not who:
        return None
    return "\n".join(
        [
            MARK_CI_RED + d["head"] + " -->",
            " ".join("@" + w for w in who)
            + ", CI is failing on this PR (commit {}){}. Please take a look.".format(
                d["head"][:7], (": " + ", ".join(failing)) if failing else ""
            ),
        ]
    )


# #492: the two guard suites are always required, even when CHIEF_GATE_ADVISORY names them.
NEVER_ADVISORY = {"Screenshot core tests", "Security audit regression tests"}


def _failing_names(check_runs, statuses):
    """Every failing check name, uncapped: the advisory split in decide() needs the full list
    so a required failure can never hide past the display cap (#459)."""
    names = []
    for c in check_runs or []:
        if OWN_CHECK_PREFIX in (c.get("name") or "").lower():
            continue
        if c.get("status") == "completed" and c.get("conclusion") not in (
            "success",
            "neutral",
            "skipped",
        ):
            names.append(c.get("name") or "check")
    for s in statuses or []:
        if s.get("context") != OWN_STATUS and s.get("state") in ("failure", "error"):
            names.append(s.get("context") or "status")
    return names


def failing_checks(check_runs, statuses):
    return sorted(set(_failing_names(check_runs, statuses)))[:5]


def escalation(d):
    """One line on why a human is needed, and the Action Items line that names who must act."""

    def who(k):
        return ", ".join("@" + x for x in d[k])

    if d.get("approved_by") and d.get("changes_by"):
        return (
            "{} approved the latest commit but {} still asks for changes.".format(
                who("approved_by"), who("changes_by")
            ),
            "- [ ] @hgosalia: decide whether the requested changes are needed.",
        )
    return (
        f"{d['n_reviews']:d} review rounds without approval.",
        "- [ ] @hgosalia: look at this PR.",
    )


def report_body(d, stage):
    """Short and plain: a few facts, the next step, and an Action Items block."""
    owner_policy = bool(d.get("owner_policy_checks"))
    if owner_policy:
        todo = (
            "- [ ] The repository owner must approve the policy edit; then rerun the policy check."
        )
    elif d["action"] == "wait_human":
        todo = "- [ ] Review and merge."
    elif d["action"] == "escalate":
        todo = escalation(d)[1]
    else:
        todo = "None"
    approval = (
        ("yes, by " + ", ".join(d["approved_by"]))
        if d["approved_by"]
        else ("not needed (dependency bot)" if d.get("dependency_exception") else "not yet")
    )
    lines = [
        MARK_REPORT,
        "### Gate",
        "",
        "**" + d["why"][:1].upper() + d["why"][1:] + ".**",
        "",
        f"- Risk: {d['risk']} ({d['files']:d} files, {d['lines']:d} lines){': ' + '; '.join(d['risk_reasons']) if d['risk_reasons'] else ''}",
        f"- Approved: {approval}",
        "- CI: {}".format(
            "failing (advisory only: {})".format(", ".join(d["advisory_failures"]))
            if d.get("advisory_only")
            else {
                "passing": "passing",
                "pending": "running",
                "failing": "failing",
                "none": "no checks",
            }[d["ci"]]
        ),
        *(
            [
                "- Warning: an open Action Item names {}, who is not the assignee ({}).".format(
                    ", ".join(d["owner_mismatch"]), ", ".join(d["assignees"])
                )
            ]
            if d.get("owner_mismatch")
            else []
        ),
        *(
            [
                "- Note: this PR changes behavior but has no How to test section; add the numbered steps when you can (guidance, not a gate)."
            ]
            if d.get("no_how_to_test")
            else []
        ),
        *(
            [
                "- Stage 3: the Admiral auto-approved this risk:low dependency bump ({}).".format(
                    d["bump"]
                )
            ]
            if d.get("auto3") and not uses_verified_gate_policy(stage)
            else []
        ),
        "",
        (
            (
                "Owner approval is in; the policy check still needs a rerun."
                if d.get("owner_policy_approved")
                else "The policy check is waiting for the repository owner's approval."
            )
            if owner_policy
            else next_step_text(d, stage)
        ),
        "",
        "## Action Items",
        todo,
        "",
        "<sub>Commit {}</sub>".format(d["head"][:7]),
    ]
    return "\n".join(lines)


# ---------- talking to GitHub ----------
def verified_dependency_head(pr, commits):
    """Require the checked head and GitHub-linked identities, not git display names."""
    login = pr["user"]["login"]
    head = pr["head"]["sha"]
    if not commits or len(commits) != pr.get("commits") or commits[-1].get("sha") != head:
        return None
    if all(
        (c.get("author") or {}).get("login") == login
        and (c.get("committer") or {}).get("login") in (login, "web-flow")
        and ((c.get("commit") or {}).get("verification") or {}).get("verified") is True
        for c in commits
    ):
        return head
    return None


def required_checks_are_green(rules, check_runs, statuses):
    """Verify every named ruleset check, including its provider if specified."""
    if not isinstance(rules, list):
        return False
    for rule in rules:
        if rule["type"] == "required_workflows":
            # GitHub's workflow objects cannot be safely mapped to check names here.
            return False
        if rule["type"] != "required_status_checks":
            continue
        for needed in rule["parameters"]["required_status_checks"]:
            name = needed["context"]
            integration = needed.get("integration_id")
            if name == OWN_STATUS:
                # The gate posts this status before rechecking and merging.
                continue
            greens = [
                c
                for c in check_runs
                if c.get("name") == name
                and c.get("status") == "completed"
                and c.get("conclusion") == "success"
                and (not integration or (c.get("app") or {}).get("id") == integration)
            ]
            if not greens and (
                integration
                or not any(
                    s.get("context") == name and s.get("state") == "success" for s in statuses
                )
            ):
                return False
    return True


def read_base_codeowners(repo, base):
    # Locations and order from GitHub CODEOWNERS. Distinguish a real 404 from
    # authorization, throttling or transport errors; none of those prove absence.
    for name in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        response = subprocess.run(
            [
                "gh",
                "api",
                "-i",
                "-H",
                "Accept: application/vnd.github.raw",
                f"repos/{repo}/contents/{name}?ref={base}",
            ],
            capture_output=True,
            text=True,
        )
        status = response.stdout.splitlines()[0].split() if response.stdout else []
        if response.returncode == 0 and len(status) > 1 and status[1] == "200":
            parts = response.stdout.split("\n\n", 1)
            if len(parts) == 2:
                body = parts[1]
                # Refuse patterns the legacy approximate matcher cannot prove safe.
                if any(
                    re.search(r"[!\[\]\\]", row.split()[0])
                    for row in body.splitlines()
                    if row.strip() and not row.lstrip().startswith("#")
                ):
                    return None
                return body
        if len(status) < 2 or status[1] != "404":
            return None
    return ""


def collect_verified_merge_evidence(repo, pr, entries, threads, check_runs, statuses):
    base = pr["base"]
    if (
        not entries
        or len(entries) != pr.get("changed_files")
        or (not check_runs and not statuses)
        or threads.get("pageInfo", {}).get("hasNextPage") is not False
        or pr.get("state") != "open"
        or pr.get("draft") is not False
        or base.get("repo", {}).get("full_name") != repo
        or base.get("ref") != base["repo"].get("default_branch")
        or not re.fullmatch(r"[0-9a-f]{40}", base.get("sha") or "")
        or any(e.get("status") == "renamed" and not e.get("previous_filename") for e in entries)
    ):
        return False, ""
    owners = read_base_codeowners(repo, base["sha"])
    if owners is None:
        return False, ""
    branch = base["ref"]
    from urllib.parse import quote

    rules = api(f"repos/{repo}/rules/branches/{quote(branch, safe='')}")
    # A green gate self-status and neutral/skipped checks alone aren't CI evidence.
    real_green = any(
        c.get("status") == "completed" and c.get("conclusion") == "success" and not is_own_check(c)
        for c in check_runs
    ) or any(s.get("context") != OWN_STATUS and s.get("state") == "success" for s in statuses)
    return real_green and required_checks_are_green(rules, check_runs, statuses), owners


def external_check_snapshot(check_runs, statuses):
    """Compare external evidence without including the gate's own status write."""
    checks = [
        (
            "check",
            c.get("id"),
            c.get("name"),
            c.get("status"),
            c.get("conclusion"),
            (c.get("app") or {}).get("id"),
        )
        for c in (check_runs or [])
        if not is_own_check(c)
    ]
    commits = [
        ("status", row.get("id"), row.get("context"), row.get("state"))
        for row in (statuses or [])
        if row.get("context") != OWN_STATUS
    ]
    return tuple(sorted(checks + commits, key=repr))


def only_cancelled_gate_runs(check_runs, statuses):
    """True when cancelled runs of the gate's own job are all that is not green.

    Gate jobs share one concurrency slot per repo, so GitHub cancels a queued
    one when a newer one arrives. That leaves the head "unstable" for good.
    """
    cancelled = False
    for c in check_runs or []:
        done = c.get("status") == "completed"
        if done and c.get("conclusion") in ("success", "neutral", "skipped"):
            continue
        if not (
            done
            and c.get("conclusion") == "cancelled"
            and is_own_check(c)
            and (c.get("app") or {}).get("slug") == "github-actions"
        ):
            return False
        cancelled = True
    return cancelled and all(s.get("state") == "success" for s in statuses or [])


def merge_evidence_reason(repo, d, cfg):
    """A safe category for one complete, fresh evaluation; empty means ready."""
    try:
        data, skipped = collect(repo, d["number"], cfg)
        if skipped or not data:
            return "PR evidence unavailable or no longer eligible"
        pr = data[0]
        fresh = decide(*data, cfg)
        for keys, reason in (
            (("head",), "head changed"),
            (("base",), "base changed"),
            (("held",), "hold state changed"),
            (("approved_by", "changes_by"), "review evidence changed"),
            (("unresolved",), "review threads changed"),
            (("ci", "checks"), "CI evidence changed"),
            (
                ("risk", "dependency_exception", "bump", "major"),
                "risk or dependency evidence changed",
            ),
        ):
            if any(fresh[k] != d[k] for k in keys):
                return reason
        state = pr.get("mergeable_state")
        stale_gate = state == "unstable" and only_cancelled_gate_runs(data[4], data[5])
        if state in ("dirty", "blocked", "unstable") and not stale_gate:
            return f"mergeability {state}"
        if not pr.get("_stage4_proven"):
            return "required checks or protection evidence incomplete"
        if fresh["action"] != "merge":
            return "fresh decision no longer permits a merge"
        if state == "unknown":
            return "mergeability unknown"
        return "" if state == "clean" or stale_gate else "mergeability not verified clean"
    except (OSError, RuntimeError, KeyError, ValueError, TypeError, IndexError):
        return "could not verify fresh GitHub evidence"


def recheck_merge_evidence(repo, d, cfg, *, allow_retry=True):
    reason = merge_evidence_reason(repo, d, cfg)
    if allow_retry and reason == "mergeability unknown":
        print(f"PR #{d['number']:d}: Stage 4 mergeability unknown; checking once more")
        time.sleep(2)
        reason = merge_evidence_reason(repo, d, cfg)
    return reason


def merge_if_verified(repo, d, cfg, *, checked=False):
    # The write uses an expected head with no admin override or deferred merge.
    link = f"https://github.com/{repo}/pull/{d['number']:d}"
    if not checked and (reason := recheck_merge_evidence(repo, d, cfg)):
        print(f"Stage 4: no merge for {link}: {reason}")
        return
    print(f"Stage 4: {link} at {d['head']}; risk={d['risk']}; reviewers={d['approved_by']}")
    try:
        outcome = api(
            f"repos/{repo}/pulls/{d['number']:d}/merge",
            method="PUT",
            fields={"sha": d["head"], "merge_method": "squash"},
        )
    except RuntimeError:
        print(f"Stage 4: merge not confirmed for {link}; inspect the PR, don't reissue blindly")
        return
    print(f"Stage 4: {'merged' if (outcome or {}).get('merged') else 'not merged'} {link}")


def readiness_statuses(repo, statuses):
    """Exclude only the .github advisory from hard readiness and retry evidence."""
    if repo != PR_POLICY_REPO:
        return statuses
    return [row for row in statuses or [] if row.get("context") != PR_POLICY_ADVISORY_CONTEXT]


def collect(repo, number, cfg):
    pr = api(f"repos/{repo}/pulls/{number:d}")
    if pr["state"] != "open" or pr.get("draft"):
        return None, "closed or draft"
    if pr["head"]["repo"] is None or pr["head"]["repo"]["full_name"] != repo:
        return None, "fork"
    if any(label["name"] == "no-chief" for label in pr.get("labels", [])):
        return None, "no-chief label"
    entries = api(f"repos/{repo}/pulls/{number:d}/files?per_page=100", paginate=True)
    files = [f["filename"] for f in entries]
    pr["_patches"] = entries
    if pr["user"]["login"] in DEPENDENCY_BOTS:
        commits = api(f"repos/{repo}/pulls/{number:d}/commits?per_page=100", paginate=True)
        pr["_verified_dependency_head"] = verified_dependency_head(pr, commits)
        if len(files) != pr.get("changed_files"):
            pr["_verified_dependency_head"] = None
    reviews = api(f"repos/{repo}/pulls/{number:d}/reviews?per_page=100", paginate=True)
    owner, name = repo.split("/")
    q = "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved}}}}}"
    g = json.loads(
        gh(
            [
                "api",
                "graphql",
                "-f",
                "query=" + q,
                "-F",
                "owner=" + owner,
                "-F",
                "name=" + name,
                "-F",
                f"number={number:d}",
            ]
        )
    )
    thread_page = g["data"]["repository"]["pullRequest"]["reviewThreads"]
    threads = thread_page["nodes"]
    unresolved = len([t for t in threads if not t["isResolved"]])
    sha = pr["head"]["sha"]
    check_runs = api(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", paginate=True)
    statuses = api(f"repos/{repo}/commits/{sha}/status?per_page=100", paginate=True)
    # Keep the PR policy advisory status out of every downstream CI decision,
    # including verified merge evidence, snapshots, and retry observations.
    statuses = readiness_statuses(repo, statuses)
    if pr["user"]["login"] in DEPENDENCY_BOTS:
        latest = api(f"repos/{repo}/pulls/{number:d}")
        if (
            latest["state"] != "open"
            or latest.get("draft")
            or latest["head"]["sha"] != sha
            or latest["base"]["sha"] != pr["base"]["sha"]
            or {label["name"] for label in latest.get("labels", [])}
            != {label["name"] for label in pr.get("labels", [])}
        ):
            return None, "dependency PR changed while checking; wait for a fresh run"
    # A rename is judged by both names, at every stage: moving a protected
    # file to a low-risk path does not make the change low risk.
    files += [
        f["previous_filename"]
        for f in entries
        if f.get("previous_filename") and f["previous_filename"] not in files
    ]
    owners_txt = read_base_codeowners(repo, pr["base"]["sha"])
    if owners_txt is None:
        owners_txt = ""
        pr["_codeowners_unreadable"] = True
    if uses_verified_gate_policy(cfg["stage"]):
        pr["_stage4_proven"], verified_owners = collect_verified_merge_evidence(
            repo, pr, entries, thread_page, check_runs, statuses
        )
        if pr["_stage4_proven"]:
            owners_txt = verified_owners
    return (
        pr,
        files,
        reviews,
        unresolved,
        check_runs,
        statuses,
        codeowners_globs(owners_txt),
    ), None


def pr_numbers(repo):
    only = (os.environ.get("PR_NUMBER") or "").strip()
    if only:
        if not only.isdigit():
            raise SystemExit(f"PR_NUMBER must be a plain issue number, got: {only!r}")
        return [int(only)]
    path, ev = os.environ.get("GITHUB_EVENT_PATH"), {}
    if path and os.path.exists(path):
        with open(path) as fh:
            ev = json.load(fh)
    nums = []
    if ev.get("pull_request"):
        nums = [ev["pull_request"]["number"]]
    elif ev.get("workflow_run", {}).get("pull_requests"):
        nums = [p["number"] for p in ev["workflow_run"]["pull_requests"]]
    if nums:
        return nums
    return [p["number"] for p in api(f"repos/{repo}/pulls?state=open&per_page=100", paginate=True)]


MARK_LABEL = "<!-- admiral-worlock-gate-label -->"


def load_label_policy():
    """Chief-only labels and chief actors from chief-policy.json (#126).

    The gate runs from the .chief-src checkout at the pinned tag, so the policy
    file and this code move together; a version this gate does not know fails
    loudly instead of silently ignoring a knob. When no policy file exists at
    all (a checkout older than #126, or a local run), fall back to the built-in
    defaults with a note.
    """
    defaults = (["risk:*", "needs-human"], {"admiral-worlock[bot]", "hgosalia"})
    path = os.environ.get("POLICY", ".chief-src/.github/chief-policy.json")
    try:
        with open(path) as fh:
            policy = json.load(fh)
    except OSError:
        print(f"no policy file at {path}; using built-in label defaults")
        return defaults
    if policy.get("version") != 1:
        raise RuntimeError(f"policy version {policy.get('version')!r} is unknown to this gate")
    return policy["labels"]["chief_only"], set(policy["labels"]["chief_actors"])


def label_violations(labels_on_pr, events, chief_only, chief_actors):
    """(label, actor) pairs: chief-only labels whose latest labeler is not a chief actor.

    events are issue events in chronological order; a label with no labeled
    event in range is left alone (no attribution, no removal).
    """
    out = []
    for lab in labels_on_pr:
        if not any(fnmatch.fnmatch(lab, pat) for pat in chief_only):
            continue
        latest = None
        for ev in events:
            if ev.get("event") == "labeled" and (ev.get("label") or {}).get("name") == lab:
                latest = ev
        actor = ((latest or {}).get("actor") or {}).get("login")
        if actor and actor not in chief_actors:
            out.append((lab, actor))
    return out


def route_dependency_review(repo, d, stage, cfg):
    """Request independent review without changing the gate's merge decision."""
    reviewer = DEPENDABOT_REVIEWERS.get(d["risk"])
    if (
        not uses_verified_gate_policy(stage)
        or d.get("author") != "dependabot[bot]"
        or not reviewer
        or d.get("held")
        or d.get("approved_by")
    ):
        return

    number, head = d["number"], d["head"]
    pr_path = f"repos/{repo}/pulls/{number:d}"

    def still_needs_request(pr):
        return (
            isinstance(pr, dict)
            and pr.get("state") == "open"
            and pr.get("draft") is False
            and (pr.get("user") or {}).get("login") == "dependabot[bot]"
            and (pr.get("head") or {}).get("sha") == head
            and ((pr.get("head") or {}).get("repo") or {}).get("full_name") == repo
            and (pr.get("base") or {}).get("sha") == d["base"]
            and {label["name"] for label in pr.get("labels", [])} == set(d["labels"])
            and pr.get("requested_reviewers") == []
            and pr.get("requested_teams") == []
        )

    try:
        # The scheduled gate and comment recheck share the existing repo write lock.
        # Check current requests as well as reviews and removals. GitHub can clear a
        # request as soon as the reviewer submits a comment without approving.
        if not still_needs_request(api(pr_path)):
            return
        reviews = api(pr_path + "/reviews?per_page=100", paginate=True)
        if not isinstance(reviews, list):
            return
        if any(
            (r.get("user") or {}).get("login", "").casefold() == reviewer.casefold()
            and r.get("commit_id") == head
            and r.get("state") in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}
            for r in reviews
        ):
            return
        if any(
            r.get("commit_id") == head and r.get("state") == "APPROVED"
            for r in latest_reviews(reviews, d["author"], cfg["bot"], cfg["approvers"]).values()
        ):
            return
        timeline = api(f"repos/{repo}/issues/{number:d}/timeline?per_page=100", paginate=True)
        if not isinstance(timeline, list):
            return
        latest_request = next(
            (
                event["event"]
                for event in reversed(timeline)
                if event.get("event") in {"review_requested", "review_request_removed"}
                and (event.get("requested_reviewer") or {}).get("login", "").casefold()
                == reviewer.casefold()
            ),
            None,
        )
        # A human may request a reviewer or update the PR outside the gate lock.
        if latest_request == "review_request_removed" or not still_needs_request(api(pr_path)):
            return
        api(pr_path + "/requested_reviewers", method="POST", fields={"reviewers[]": reviewer})
        print(f"PR #{number:d}: requested {reviewer} for risk:{d['risk']} Dependabot review")
    except RuntimeError as exc:
        # An API refusal should not change the gate's status or block the other PRs.
        print(f"PR #{number:d}: Dependabot review request not confirmed: {exc}")


def apply(repo, d, stage, dry, cfg):
    n, sha = d["number"], d["head"]
    comments = api(f"repos/{repo}/issues/{n:d}/comments?per_page=100", paginate=True) or []
    body = report_body(d, stage)
    mine = [
        c
        for c in comments
        if (c.get("user") or {}).get("login") == cfg["bot"]
        and (c.get("body") or "").startswith(MARK_REPORT)
    ]
    # Both workflow entry points share a repository lock; this read and POST
    # cannot overlap another gate's notification for the same head.
    red = red_notice(d, comments, cfg)
    if dry:
        print(body)
        if red:
            print(red)
        return
    route_dependency_review(repo, d, stage, cfg)
    sync_dependabot_audit_link(repo, d)
    if red:
        api(f"repos/{repo}/issues/{n:d}/comments", method="POST", fields={"body": red})
    if mine:
        if mine[-1]["body"] != body:
            api(
                f"repos/{repo}/issues/comments/{mine[-1]['id']:d}",
                method="PATCH",
                fields={"body": body},
            )
    else:
        api(f"repos/{repo}/issues/{n:d}/comments", method="POST", fields={"body": body})
    want = "risk:" + d["risk"]
    have = [name for name in d["labels"] if name.startswith("risk:")]
    if want not in have:
        api(f"repos/{repo}/issues/{n:d}/labels", method="POST", fields={"labels[]": want})
    for name in have:
        if name != want:
            gh(
                [
                    "api",
                    "-X",
                    "DELETE",
                    f"repos/{repo}/issues/{n:d}/labels/{name.replace(':', '%3A')}",
                ],
                check=False,
            )
    chief_only, chief_actors = cfg["label_policy"]
    events = api(f"repos/{repo}/issues/{n:d}/events?per_page=100", paginate=True) or []
    for lab, actor in label_violations(d["labels"], events, chief_only, chief_actors):
        note = (
            f"{MARK_LABEL}\nRemoved `{lab}`: @{actor} applied it, and only the chief may set it "
            "(chief-policy.json labels knob). If it belongs, the Boss applies it himself."
        )
        if dry:
            print(note)
            continue
        gh(
            ["api", "-X", "DELETE", f"repos/{repo}/issues/{n:d}/labels/{lab.replace(':', '%3A')}"],
            check=False,
        )
        api(f"repos/{repo}/issues/{n:d}/comments", method="POST", fields={"body": note})
    if d["action"] == "escalate" and not d["held"]:
        api(f"repos/{repo}/issues/{n:d}/labels", method="POST", fields={"labels[]": "needs-human"})
        api(
            f"repos/{repo}/issues/{n:d}/comments",
            method="POST",
            fields={"body": "{}\n\n## Action Items\n{}".format(*escalation(d))},
        )
    if stage in ("2", "3") or uses_verified_gate_policy(stage):
        api(
            f"repos/{repo}/statuses/{sha}",
            method="POST",
            fields={"state": d["state"], "context": OWN_STATUS, "description": status_text(d)},
        )
        if d["action"] == "merge":
            time.sleep(3)
            if uses_verified_gate_policy(stage) and (
                reason := recheck_merge_evidence(repo, d, cfg)
            ):
                print(f"PR #{n:d}: Stage 4 merge deferred: {reason}")
                return
            if d.get("dependency_exception"):
                try:
                    done = (
                        api(f"repos/{repo}/pulls/{n:d}/reviews?per_page=100", paginate=True) or []
                    )
                    if not any(
                        (x.get("user") or {}).get("login") == cfg["bot"]
                        and x.get("state") == "APPROVED"
                        and x.get("commit_id") == sha
                        for x in done
                    ):
                        gh(
                            [
                                "api",
                                "-X",
                                "POST",
                                f"repos/{repo}/pulls/{n:d}/reviews",
                                "-f",
                                "event=APPROVE",
                                "-f",
                                "commit_id=" + sha,
                            ]
                        )
                except RuntimeError as e:
                    print(f"approve PR #{n:d}: not approved: {e}")
                    return
            if uses_verified_gate_policy(stage):
                # A dependency approval can change GitHub's verdict. Read it
                # once more before the only merge attempt, with no extra wait.
                if d.get("dependency_exception") and (
                    reason := recheck_merge_evidence(repo, d, cfg, allow_retry=False)
                ):
                    print(f"PR #{n:d}: Stage 4 merge deferred after dependency approval: {reason}")
                    return
                merge_if_verified(repo, d, cfg, checked=True)
                return
            r = subprocess.run(
                [
                    "gh",
                    "pr",
                    "merge",
                    str(n),
                    "--repo",
                    repo,
                    "--squash",
                    "--match-head-commit",
                    sha,
                ],
                capture_output=True,
                text=True,
            )
            print(
                f"merge PR #{n:d}: {'done' if r.returncode == 0 else 'not merged: ' + (r.stderr or r.stdout).strip()[:200]}"
            )
            if r.returncode != 0:
                why = (
                    "the base branch rules block it (for example a required approving review)."
                    if "policy" in (r.stderr or r.stdout)
                    else "see the gate run log."
                )
                d["merge_refused"], d["action"] = why, "wait_human"
                fresh = report_body(d, stage)
                if mine and fresh != body:
                    api(
                        f"repos/{repo}/issues/comments/{mine[-1]['id']:d}",
                        method="PATCH",
                        fields={"body": fresh},
                    )
                elif not mine:
                    api(
                        f"repos/{repo}/issues/{n:d}/comments", method="POST", fields={"body": fresh}
                    )


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    cfg = {
        "stage": os.environ.get("STAGE", "1"),
        "bot": os.environ.get("BOT_LOGIN", "admiral-worlock[bot]"),
        "approvers": set(json.loads(os.environ.get("APPROVERS") or "[]")),
        "advisory": {x.strip() for x in (os.environ.get("ADVISORY") or "").split(",") if x.strip()},
        "ci_red_nudge": os.environ.get("CI_RED_NUDGE") != "false",
        "agents": {
            x for x in (os.environ.get("INSTINCT_LOGIN"), os.environ.get("MUSE_LOGIN")) if x
        },
    }
    cfg["label_policy"] = load_label_policy()  # raises, loudly, on an unknown policy version (#126)
    for n in pr_numbers(repo):
        try:
            data, skip = collect(repo, n, cfg)
            if skip:
                print(f"PR #{n:d} skipped: {skip}")
                continue
            d = decide(*data, cfg)
            d["failing"] = sorted(set(_failing_names(data[4], data[5])))
            d["owner_policy_checks"] = owner_policy_check_names(repo, d["head"], data[4])
            owner_reviews = [
                r
                for r in data[2]
                if (r.get("user") or {}).get("login") == "hgosalia"
                and r.get("state") not in {"COMMENTED", "PENDING"}
            ]
            owner_reviews.sort(key=lambda r: r.get("submitted_at") or "")
            d["owner_policy_approved"] = bool(
                owner_reviews
                and owner_reviews[-1].get("state") == "APPROVED"
                and owner_reviews[-1].get("commit_id") == d["head"]
            )
            print(
                f"PR #{n:d}: risk={d['risk']} state={d['state']} action={d['action']} ({d['why']})"
            )
            apply(repo, d, cfg["stage"], dry, cfg)
        except Exception as e:
            print(f"PR #{n:d}: error: {e}")


def run():
    return main()


if __name__ == "__main__":
    run()
