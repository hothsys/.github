"""Let a configured receiving agent request a handoff through Admiral."""

import json
import os
import re
import subprocess
from pathlib import Path

COMMAND = "@admiral-worlock - re-assign to me"


def _asks_handoff(body):
    """The command counts on its own line, with natural text around it; a
    mid-sentence or bulleted mention does not."""
    return any(line.strip() == COMMAND for line in (body or "").splitlines())


TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
LOGIN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\Z")


def handle(event, repo, agents, api):
    """Mutate only the assignee field after checking the issue and request."""
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    number = issue.get("number")
    if (
        event.get("action") != "created"
        or (event.get("repository") or {}).get("full_name") != repo
        or issue.get("pull_request") is not None
        or type(number) is not int
        or number <= 0
        or not _asks_handoff(comment.get("body"))
    ):
        return
    path = f"repos/{repo}/issues/{number}"
    user = comment.get("user") or {}
    sender = event.get("sender") or {}
    target = user.get("login") or ""
    allowed = {login.lower() for login in agents if login and LOGIN.fullmatch(login)}
    if (
        not LOGIN.fullmatch(target)
        or target.lower() not in allowed
        or type(user.get("id")) is not int
        or sender.get("id") != user["id"]
        or sender.get("login") != target
        or comment.get("author_association") not in TRUSTED
    ):
        api(
            path + "/comments",
            "POST",
            {"body": message("Handoff declined: only a configured agent can claim the handoff.")},
        )
        return
    live = api(path)
    owners = live.get("assignees")
    if live.get("state") != "open" or not isinstance(owners, list) or len(owners) != 1:
        api(
            path + "/comments",
            "POST",
            {
                "body": message(
                    "Handoff declined: the issue must be open and have exactly one current assignee."
                )
            },
        )
        return
    previous = owners[0].get("login") or ""
    if previous.lower() == target.lower():
        api(
            path + "/comments",
            "POST",
            {"body": message(f"No change: {target} already owns this issue.")},
        )
        return
    if not LOGIN.fullmatch(previous) or previous.lower() not in allowed:
        api(
            path + "/comments",
            "POST",
            {"body": message("Handoff declined: the current assignee is not a configured agent.")},
        )
        return
    if [a.get("login") for a in issue.get("assignees", [])] != [previous]:
        api(
            path + "/comments",
            "POST",
            {
                "body": message(
                    "Handoff declined: the assignee changed after the request. Confirm the handoff again."
                )
            },
        )
        return
    try:
        updated = api(path, "PATCH", {"assignees": [target]})
        verified = [a.get("login", "").lower() for a in updated.get("assignees", [])] == [
            target.lower()
        ]
    except RuntimeError:
        verified = False
    if verified:
        reply = f"Handoff complete: {previous} to {target}."
    else:
        reply = "Handoff could not be verified. Check the assignee field before trying again."
    api(path + "/comments", "POST", {"body": message(reply)})


def message(text):
    return f"{text}\n\n## Action Items\nNone."


def api(path, method="GET", payload=None):
    args = ["gh", "api", "--method", method, path]
    if payload is not None:
        args.extend(["--input", "-"])
    result = subprocess.run(
        args,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError("GitHub did not confirm the request")
    return json.loads(result.stdout)


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    handle(
        event,
        os.environ["GITHUB_REPOSITORY"],
        [os.getenv("INSTINCT_LOGIN"), os.getenv("MUSE_LOGIN")],
        api,
    )
