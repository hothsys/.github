"""Offline validation for a checkpoint restored from GitHub Actions metadata.

Call only after verifying transport and current-run identity. Source metadata
must come from the repository's specific workflow, not search across workflows.
"""

import hashlib
import io
import json
import re
import zipfile

from board_sweep_state import MAX_ITEMS, VERSION

NAME = "board-sweep-checkpoint-v1"
MEMBER = "checkpoint.json"
MAX_BYTES = 64 * 1024


def artifact_for(
    runs,
    artifact_list,
    *,
    repo,
    workflow_id,
    current_run,
    current_number,
    cutover_run,
    cutover_last=None,
):
    """Restore the newest successful checkpoint or allow the bounded first baseline."""
    if cutover_last is None:
        cutover_last = cutover_run
    if (
        type(cutover_run) is not int
        or type(cutover_last) is not int
        or not 1 <= cutover_run <= cutover_last <= cutover_run + 2
    ):
        raise ValueError("An explicit cutover window of at most three runs is required")
    if not isinstance(runs, list) or len(runs) > 12:
        raise ValueError("Previous successful run lookup incomplete")
    successful = [
        r
        for r in runs
        if r.get("conclusion") == "success"
        and r.get("status") == "completed"
        and type(r.get("id")) is int
        and r["id"] != current_run
        and type(r.get("run_number")) is int
        and r["run_number"] < current_number
        and r.get("event") == "workflow_dispatch"
        and r.get("head_branch") == "main"
        and r.get("workflow_id") == workflow_id
        and (r.get("repository") or {}).get("full_name") == repo
    ]
    recent = sorted(successful, key=lambda row: row["run_number"], reverse=True)
    if not recent or recent[0]["run_number"] < cutover_run:
        if cutover_run <= current_number <= cutover_last:
            return None
        raise ValueError("No successful post-cutover checkpoint; stop and recover explicitly")
    run = recent[0]
    if run.get("run_attempt") != 1:
        raise ValueError("Successful checkpoint candidate is not a first-attempt run")
    listed = artifact_list(run["id"])
    artifacts = listed["artifacts"]
    if listed["total_count"] != len(artifacts) or len(artifacts) > 20:
        raise ValueError("Artifact listing was incomplete")
    matches = [a for a in artifacts if a.get("name") == NAME]
    if len(matches) != 1:
        raise ValueError("Successful run is missing its unique checkpoint; do not fall back")
    a = matches[0]
    if a.get("expired") is not False or not 0 < a.get("size_in_bytes", 0) <= MAX_BYTES:
        raise ValueError("Checkpoint expired or exceeds the size limit")
    if (a.get("workflow_run") or {}).get("id") != run["id"]:
        raise ValueError("Checkpoint does not belong to the selected run")
    digest = a.get("digest", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Missing or invalid checkpoint digest")
    if type(a.get("id")) is not int or a["id"] < 1:
        raise ValueError("Invalid artifact ID")
    return a["id"], digest


def decode_checkpoint(blob, digest):
    if len(blob) > MAX_BYTES or "sha256:" + hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError("Checkpoint archive size or digest mismatch")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        members = archive.infolist()
        if (
            len(members) != 1
            or members[0].filename != MEMBER
            or not 0 < members[0].file_size <= MAX_BYTES
        ):
            raise ValueError("Invalid checkpoint archive")
        state = json.loads(archive.read(members[0]))
    if (
        set(state) != {"version", "complete_at", "items"}
        or state["version"] != VERSION
        or type(state["complete_at"]) is not int
        or state["complete_at"] < 0
        or not isinstance(state["items"], dict)
        or len(state["items"]) > MAX_ITEMS
    ):
        raise ValueError("Invalid checkpoint schema")
    for key, item in state["items"].items():
        if (
            not re.fullmatch(r"[A-Za-z0-9_/+.:=\-]{1,160}", key)
            or not isinstance(item, dict)
            or set(item) != {"since", "deferred", "new_at", "reminded_at"}
            or type(item["deferred"]) is not bool
            or type(item["since"]) is not int
        ):
            raise ValueError("Invalid checkpoint item")
        for stamp in (item["since"], item["new_at"], item["reminded_at"]):
            if stamp is not None and (
                type(stamp) is not int or not 0 <= stamp <= state["complete_at"]
            ):
                raise ValueError("Invalid checkpoint timestamp")
    return state
