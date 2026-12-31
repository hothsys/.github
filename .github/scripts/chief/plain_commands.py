"""Plain-English Admiral commands from a fixed phrase list (#816).

Exact phrases only, as the first line of the comment, from a trusted
account, so this handler, the board sync (board.lane_override), and the
workflow routing all see the same commands. Lane phrases are applied by
the board sync; this handler replies so the requester knows, and explains
when a request cannot be applied. Close phrases close the issue here. A
first line that starts like a plain phrase but is not exact gets a reply
naming the exact forms, never silence. Untrusted accounts, bots, and
quoted text do nothing.
"""

import json
import os
import re
import subprocess
from pathlib import Path

LANES = {
    "backlog": "Backlog",
    "ready": "Ready",
    "blocked": "Blocked",
    "done": "Done",
    "in progress": "In Progress",
    "in review": "In Review",
}
PHRASES = {
    **{
        f"move{this} to {word}": ("lane", lane)
        for word, lane in LANES.items()
        for this in ("", " this")
    },
    "close this": ("close", "completed"),
    "close this as not planned": ("close", "not_planned"),
}
# Single spaces throughout, matching the workflow's startsWith routing.
COMMAND_RE = re.compile(
    r"(?i)^@admiral-worlock "
    r"(move(?: this)? to (?:backlog|ready|blocked|done|in[ -]progress|in[ -]review)"
    r"|close this(?: as not planned)?)\.?$"
)
NEAR_MISS_PREFIXES = (
    "@admiral-worlock move to ",
    "@admiral-worlock move this to ",
    "@admiral-worlock close this",
)
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
LOGIN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\Z")


def first_line(body):
    return (body or "").splitlines()[0].rstrip() if body else ""


def parse(body):
    """The (kind, value) for an exact phrase as the comment's first line."""
    m = COMMAND_RE.match(first_line(body))
    if not m:
        return None
    return PHRASES[" ".join(m.group(1).lower().replace("-", " ").split())]


def is_near_miss(body):
    """A first line that starts like a plain phrase but is not exact."""
    return first_line(body).lower().startswith(NEAR_MISS_PREFIXES)


def message(text):
    return f"{text}\n\n## Action Items\nNone."


def handle(event, repo, trusted_actors, api):
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    number = issue.get("number")
    command = parse(comment.get("body"))
    near_miss = command is None and is_near_miss(comment.get("body"))
    if (
        event.get("action") != "created"
        or (event.get("repository") or {}).get("full_name") != repo
        or type(number) is not int
        or number <= 0
        or (command is None and not near_miss)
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
        or (comment.get("author_association") not in TRUSTED and login.lower() not in allowed)
    ):
        return
    path = f"repos/{repo}/issues/{number}"
    if near_miss:
        api(
            path + "/comments",
            "POST",
            {
                "body": message(
                    "Not applied: that is not an exact plain phrase. Use "
                    "`@admiral-worlock move to <lane>` or "
                    "`@admiral-worlock move this to <lane>` (backlog, ready, "
                    "blocked, done, in progress, in review), "
                    "`@admiral-worlock close this`, or "
                    "`@admiral-worlock close this as not planned`, as the "
                    "first line of the comment on its own."
                )
            },
        )
        return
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
        elif "needs-human" in labels and value != "Blocked":
            reply = (
                "Not applied yet: the needs-human label keeps this card in "
                "Blocked. Remove that label once the human decision is made, "
                f"then the move to {value} applies on the next board pass."
            )
        else:
            reply = (
                f"Moving this card to {value} on the next board pass. "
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
        verified = (
            updated.get("state") == "closed" and (updated.get("state_reason") or value) == value
        )
    except RuntimeError:
        verified = False
    if verified:
        reply = "Closed as not planned." if value == "not_planned" else "Closed."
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
