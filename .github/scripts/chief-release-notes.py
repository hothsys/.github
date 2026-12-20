#!/usr/bin/env python3
"""Merge a workflow-owned notice into existing release notes (#570).

Reads the existing release body from the GitHub API JSON response in
--release-json (never through shell command substitution, which strips
trailing newlines) and prints the updated body.
The notice lives between HTML comment markers so a rerun replaces it in
place instead of duplicating it, and everything outside the markers
(handwritten notes, generated changelog) is preserved byte for byte,
including blank lines and the ends of the body. An empty notice
removes a previously marked block. A legacy unmarked copy of the same
notice is folded into the marked block only when it is the whole
opening block at the expected separator; ambiguous text that merely
starts with the same words is left alone.
"""

import argparse
import json
import re
import sys

START = "<!-- workflow-notice:start -->"
END = "<!-- workflow-notice:end -->"
BLOCK = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)


def merge(existing, notice):
    notice = notice.strip()
    block = f"{START}\n{notice}\n{END}" if notice else ""

    if BLOCK.search(existing):
        # Replace the first marked block, drop any duplicates, and
        # leave every character outside the blocks unchanged.
        seen = False

        def replace(_match):
            nonlocal seen
            if seen:
                return ""
            seen = True
            return block

        return BLOCK.sub(replace, existing)

    if notice and existing in (notice, notice + "\n"):
        # Legacy notice with no other notes.
        return block + "\n"
    if notice and existing.startswith(notice + "\n\n"):
        # Legacy unmarked notice as the whole opening block.
        return block + "\n\n" + existing[len(notice) + 2 :]
    if not block:
        return existing
    if not existing:
        return block + "\n"
    return f"{block}\n\n{existing}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notice", required=True, help="file with the workflow notice")
    parser.add_argument(
        "--release-json",
        required=True,
        help="file with the GitHub API release JSON; its body is preserved exactly",
    )
    args = parser.parse_args()
    with open(args.notice, encoding="utf-8") as handle:
        notice = handle.read()
    with open(args.release_json, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict) or "body" not in payload:
        parser.error("release JSON in --release-json has no body key")
    existing = payload["body"]
    if existing is None:
        existing = ""
    if not isinstance(existing, str):
        parser.error("release body in --release-json is not a string")
    sys.stdout.write(merge(existing, notice))


if __name__ == "__main__":
    main()
