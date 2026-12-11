"""Find an existing explanation for a proposed automatic Blocked transition."""

import re

BOT = "admiral-worlock[bot]"
GATE_MARK = "<!-- admiral-worlock-gate -->"
MERGE_NEXT = re.compile(
    r"^(?:Ready for a human to press Merge\.|A human must review and merge it \(high risk\)\."
    r"|Ready\. In stage 2 this low-risk PR would be merged automatically; for now a human merges\.)",
    re.M,
)
DEPENDENCY_NOTE = re.compile(
    r"^Waiting on (#[1-9]\d*(?:, #[1-9]\d*)*)\. Unblocks when (.+)\.$", re.M
)
GENERIC = re.compile(
    r"(?:decide|review|respond|reply|approve|clarify|confirm|choose|give input|take a look|tbd)[.!?]*",
    re.I,
)


def issue_source(entries, open_dependencies, needs_human, action_block, is_owner_action):
    """Match the current owner action, or a note explaining the exact open dependencies."""
    for entry in reversed(entries):
        body = entry.get("body") or ""
        if "admiral-worlock-nudge" in body:
            continue
        block = action_block(body)
        if not block:
            continue
        actions = [line for line in block.splitlines() if is_owner_action(line)]
        if actions:
            details = [line.partition(":")[2].strip() for line in actions]
            return (
                entry.get("url") if all(d and not GENERIC.fullmatch(d) for d in details) else None
            )
        break
    if needs_human or not open_dependencies:
        return None
    refs = sorted(open_dependencies)
    condition = f"#{refs[0]} closes" if len(refs) == 1 else "all of these items close"
    for entry in reversed(entries):
        for match in DEPENDENCY_NOTE.finditer(entry.get("body") or ""):
            if match[1] == ", ".join(f"#{n}" for n in refs) and match[2] == condition:
                return entry.get("url")
    return None


def pr_source(comments, head):
    """Use the latest authentic Gate report only if it asks for a current-head merge."""
    for comment in reversed(comments):
        body = comment.get("body") or ""
        actor = comment.get("author") or {}
        if actor.get("login") != BOT.removesuffix("[bot]") or actor.get("__typename") != "Bot":
            continue
        if not body.startswith(GATE_MARK + "\n"):
            continue
        return (
            comment.get("url")
            if len(head or "") >= 7
            and body.rstrip().endswith(f"<sub>Commit {head[:7]}</sub>")
            and MERGE_NEXT.search(body)
            else None
        )
    return None
