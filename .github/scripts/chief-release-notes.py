#!/usr/bin/env python3
"""Merge a workflow-owned notice into existing release notes (#570).

Reads the existing release body on stdin and prints the updated body.
The notice lives between HTML comment markers so a rerun replaces it in
place instead of duplicating it, and everything outside the markers
(handwritten notes, generated changelog) is preserved. An empty notice
removes a previously marked block. A legacy unmarked copy of the same
notice at the top of the body is folded into the marked block.
"""

import argparse
import re
import sys

START = "<!-- workflow-notice:start -->"
END = "<!-- workflow-notice:end -->"
BLOCK = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)


def merge(existing, notice):
    notice = notice.strip()
    block = f"{START}\n{notice}\n{END}" if notice else ""

    if BLOCK.search(existing):
        # Replace the first marked block, drop any duplicates.
        seen = False

        def replace(_match):
            nonlocal seen
            if seen:
                return ""
            seen = True
            return block

        merged = BLOCK.sub(replace, existing)
        merged = re.sub(r"\n{3,}", "\n\n", merged).strip("\n")
        return merged + "\n" if merged else ""

    body = existing.strip("\n")
    if notice and body.startswith(notice):
        # Legacy unmarked notice from before markers existed.
        body = body[len(notice) :].lstrip("\n")
    if not block:
        return body + "\n" if body else ""
    if not body:
        return block + "\n"
    return f"{block}\n\n{body}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notice", required=True, help="file with the workflow notice")
    args = parser.parse_args()
    with open(args.notice, encoding="utf-8") as handle:
        notice = handle.read()
    sys.stdout.write(merge(sys.stdin.read(), notice))


if __name__ == "__main__":
    main()
