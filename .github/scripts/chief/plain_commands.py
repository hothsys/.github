"""Plain-English Admiral commands from a fixed phrase list (#816).

Exact phrases only, on their own line after the mention, from a trusted
account. Lane phrases are applied by the board sync (board.lane_override);
this handler replies so the requester knows, and explains when a request
cannot be applied. Close phrases close the issue here. Unlisted wording,
untrusted accounts, bots, and quoted text do nothing.
"""

import json
import os
import re
import subprocess
from pathlib import Path

PHRASES = {
    "move to backlog": ("lane", "Backlog"),
    "move this to backlog": ("lane", "Backlog"),
    "close this": ("close", "completed"),
    "close this as not planned": ("close", "not_planned"),
}
COMMAND_RE = re.compile(
    r"(?i)^@admiral-worlock\s+"
    r"(move(?:\s+this)?\s+to\s+backlog|close\s+this(?:\s+as\s+not\s+planned)?)\.?$"
)
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
LOGIN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\Z")


def parse(body):
    """The (kind, value) for the last exact phrase on its own unquoted line."""
    found = None
    for line in (body or "").splitlines():
        line = line.strip()
        if line.startswith(">"):
            continue
        m = COMMAND_RE.match(line)
        if m:
            found = PHRASES[" ".join(m.group(1).lower().split())]
    return found


def message(text):
    return f"{text}\n\n## Action Items\nNone."


def handle(event, repo, trusted_actors, api):
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    number = issue.get("number")
    command = parse(comment.get("body"))
    if (
        event.get("action") != "created"
        or (event.get("repository") or {}).get("full_name") != repo
        or type(number) is not int
        or number <= 0
        or command is None
    ):
        return
    user = comment.get("user") or {}
    sender = event.get("sender") or {}
    login = user.get("login") or ""
    allowed = {x.lower() for x in trusted_actors if x and LOGIN.fullmatch(x)}
    if (
        not LOGIN.fullmatch(login)
        or login.endswith("[bot]")
        or type(user.get("id")) is not int
        or sender.get("id") != user["id"]
        or sender.get("login") != login
        or (
            comment.get("author_association") not in TRUSTED
            and login.lower() not in allowed
        )
    ):
        return
    path = f"repos/{repo}/issues/{number}"
    kind, value = command
    if issue.get("pull_request") is not None:
        api(
            path + "/comments",
            "POST",
            {
                "body": message(
                    "Not applied: plain lane and close phrases work on issues, "
                    "not pull requests. Use the exact lane command on the issue, "
                    "or merge or close the pull request directly."
                )
            },
        )
        return
    live = api(path)
    labels = {lbl.get("name") for lbl in live.get("labels", [])}
    if kind == "lane":
        if live.get("state") != "open":
            reply = (
                "Not applied: this issue is closed, so its card stays in Done. "
                "Reopen the issue first, then ask again."
            )
        elif "needs-human" in labels:
            reply = (
                "Not applied yet: the needs-human label keeps this card in "
                "Blocked. Remove that label once the human decision is made, "
                "then the move to Backlog applies on the next board pass."
            )
        else:
            reply = (
                "Moving this card to Backlog on the next board pass. "
                "Say `@admiral-worlock lane auto` to hand it back to the automation."
            )
        api(path + "/comments", "POST", {"body": message(reply)})
        return
    if live.get("state") != "open":
        api(
            path + "/comments",
            "POST",
            {
                "body": message(
                    "Not applied: this issue is already closed. "
                    "Reopen it first if it should close a different way."
                )
            },
        )
        return
    try:
        updated = api(path, "PATCH", {"state": "closed", "state_reason": value})
        verified = updated.get("state") == "closed" and (
            updated.get("state_reason") or value
        ) == value
    except RuntimeError:
        verified = False
    if verified:
        reply = (
            "Closed as not planned."
            if value == "not_planned"
            else "Closed."
        )
    else:
        reply = "Close could not be verified. Check the issue state before trying again."
    api(path + "/comments", "POST", {"body": message(reply)})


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
    try:
        trusted = json.loads(os.getenv("TRUSTED_ACTORS") or "[]")
    except ValueError:
        trusted = []
    handle(event, os.environ["GITHUB_REPOSITORY"], trusted, api)
