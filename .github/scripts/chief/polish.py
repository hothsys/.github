#!/usr/bin/env python3
"""Normalize a model reply before the safety check. Reads stdin, writes stdout.

Two cosmetic fixes, both seen live (issue #420):

1. Strip a leading self-@mention. The model echoes the commenter's opener
   ("@admiral-worlock - understood") back as its own address. Only the first
   non-empty line is touched, and only when it starts with the mention.
2. Collapse an Action Items block whose every entry is a None-variant
   ("None", "@someone: None", "- [ ] @someone: None - note") to a single
   "None". The job answers questions; it does not know anyone's queue, so
   per-person None lines are noise at best and false claims at worst. A block
   with even one real task is left untouched.

Anything unrecognized passes through unchanged.
"""

import re
import sys

SELF = re.compile(r"@admiral[- ]worlock(\[bot\])?\s*([-,:]\s*)?", re.I)
HEADING = re.compile(r"^#{1,4}\s*Action Items\s*$|^Action Items\s*$", re.M | re.I)
ENTRY = re.compile(r"^\s*-\s*(\[[ xX]\]\s*)?")
NONE_ENTRY = re.compile(r"^\s*-\s*(\[[ xX]\]\s*)?([^:\n]{0,60}:\s*)?None\b.*$", re.I)


def strip_self_mention(text):
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        m = SELF.match(line)
        if not m:
            return text
        rest = line[m.end() :].strip()
        if not rest:
            del lines[i]
        else:
            lines[i] = rest[0].upper() + rest[1:]
        return "\n".join(lines)
    return text


def collapse_none_items(text):
    m = HEADING.search(text)
    if not m:
        return text
    body = text[m.end() :]
    lines = body.split("\n")
    entries = [ln for ln in lines if ENTRY.match(ln)]
    if not entries:
        return text
    real = [ln for ln in entries if not NONE_ENTRY.match(ln)]
    if real and len(real) == len(entries):
        return text
    kept = [ln for ln in lines if not ENTRY.match(ln) or ln in real]
    # Drop leading blank lines between the heading and the first kept line.
    while kept and not kept[0].strip():
        kept.pop(0)
    tail = "\n".join(kept).lstrip("\n") if any(ln.strip() for ln in kept) else ""
    if not real:
        return text[: m.end()] + "\nNone\n" + tail
    return text[: m.end()] + "\n" + tail


def main():
    text = sys.stdin.read()
    text = strip_self_mention(text)
    text = collapse_none_items(text)
    sys.stdout.write(text)
    return 0


def run():
    try:
        return main()
    except Exception:
        # Polish is cosmetic: on any crash, pass the reply through unchanged.
        sys.exit(3)


if __name__ == "__main__":
    sys.exit(run())
