"""The one Factory Digest job: every public repo, one at a time (#771).

Environment: what chief/digest.py needs except REPO, with GH_TOKEN read-only
across the repos and DIGEST_WRITE_TOKEN for the digest issue.
"""

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chief import digest


def included_repos():
    """Public, unarchived repos the app is installed on. Anything unclear is left out."""
    repos = []
    for page in digest.api("installation/repositories?per_page=100"):
        repos += [
            r["full_name"]
            for r in page["repositories"]
            if r.get("private") is False
            and r.get("visibility") == "public"
            and r.get("archived") is False
        ]
    return sorted(repos, key=str.lower)


def had_activity(repo):
    """Any issue or PR updated in the last 24 hours, leaving out digest issues."""
    since = (digest.NOW - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = digest.api(f"repos/{repo}/issues?state=all&since={since}&per_page=100")
    for item in items:
        labels = item.get("labels")
        if not isinstance(labels, list):
            raise ValueError("incomplete activity page")
        if "digest" not in [label["name"] for label in labels]:
            return True
    return False


def describe(error):
    detail = (getattr(error, "stderr", None) or "").strip().splitlines()
    return f"{type(error).__name__}" + (f": {detail[0][:200]}" if detail else "")


def main():
    boss = os.environ.get("BOSS_LOGIN", "hgosalia")
    failed = []
    repos = included_repos()
    if not repos:
        raise RuntimeError("no public repos to report on")
    for repo in repos:
        print(f"== {repo}", flush=True)
        try:
            digest.post_section(repo, boss, quiet=not had_activity(repo))
        except Exception as e:
            print(f"::error::digest section for {repo} failed ({describe(e)})", flush=True)
            failed.append(repo)
    if failed:
        print(f"::error::no digest section for: {', '.join(failed)}")
        return 1
    return 0


def run():
    """chief.py subcommand entry."""
    return main()


if __name__ == "__main__":
    sys.exit(main())
