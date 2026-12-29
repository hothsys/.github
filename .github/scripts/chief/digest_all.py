"""The one Factory Digest job: every public repo, one at a time (#771).

Environment: what chief/digest.py needs except REPO, with GH_TOKEN read-only
across the repos and DIGEST_WRITE_TOKEN for the digest issue. PROSE_MODELS is
the single model list for the whole run.
"""

import datetime as dt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chief import digest, model_health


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
    digest.RUN_DEADLINE = time.monotonic() + digest.PROSE_RUN_SECONDS
    digest.RUN_CALLS = 0
    digest.KNOWN_FAILURES.clear()
    digest.KNOWN_FAILURES.update(model_health.read()[1])
    sent = 0

    def report():
        # After each repo, so a run that dies keeps what it learned.
        nonlocal sent
        if model_health.report(digest.RUN_RESULTS[sent:]):
            sent = len(digest.RUN_RESULTS)

    failed, pending = [], []
    repos = included_repos()
    if not repos:
        raise RuntimeError("no public repos to report on")
    for repo in repos:
        print(f"== {repo}", flush=True)
        try:
            left = digest.post_section(repo, boss, quiet=not had_activity(repo))
            if left:
                pending.append(left)
        except Exception as e:
            print(f"::error::digest section for {repo} failed ({describe(e)})", flush=True)
            failed.append(repo)
        report()
    if pending:
        time.sleep(digest.PROSE_RETRY_DELAY_SECONDS)
    for item in pending:
        print(f"== second try: {item['repo']}", flush=True)
        try:
            digest.retry_summary(item)
        except Exception as e:
            # The section itself is already posted.
            print(f"::warning::summary retry for {item['repo']} failed ({describe(e)})")
        report()
    if failed:
        print(f"::error::no digest section for: {', '.join(failed)}")
        return 1
    return 0


def run():
    """chief.py subcommand entry."""
    return main()


if __name__ == "__main__":
    sys.exit(main())
