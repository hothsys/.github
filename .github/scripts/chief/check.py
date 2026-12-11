#!/usr/bin/env python3
"""Decide whether a model reply may be posted. Reads the reply on stdin.

Exit 0: clean. Any other exit, including a crash, means do not post it.
Prints reason codes only, never any part of the reply or of a secret.

Checks, on the raw text and on normalized views (HTML entities decoded, Unicode
folded, zero-width and control characters dropped, then whitespace and Markdown
punctuation removed so a value split across lines or spaces still matches):
  - the secret, error and blob patterns from chief-patterns.sh
  - three or more NAME=value lines (an environment dump)
  - the literal value of every secret-looking environment variable, also as
    base64, hex, URL-encoded and reversed
  - images, scripts, frames and forms (a way to send text to another host)
  - an empty reply or one over the size cap
"""

import base64
import html
import os
import re
import sys
import unicodedata
import urllib.parse

MAX = 4000
MIN_SECRET = 12
HERE = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)  # patterns live beside the chief package


def load_patterns():
    out = {}
    with open(os.path.join(HERE, "chief-patterns.sh")) as f:
        for line in f:
            m = re.match(r"^(CHIEF_[A-Z_]+)='(.*)'\s*$", line.rstrip("\n"))
            if m:
                out[m.group(1)] = m.group(2)
    return out


def views(text):
    t = html.unescape(unicodedata.normalize("NFKC", text))
    t = "".join(
        c
        for c in t
        if c in "\n\t" or (unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn"))
    )
    squashed = re.sub(r"[\s`*\\|>]+", "", t)
    return [text, t, squashed]


def secret_values():
    vals = set()
    for name, v in os.environ.items():
        if (
            re.search(r"TOKEN|KEY|SECRET|PASSWORD|PRIVATE|CREDENTIAL", name, re.I)
            and len(v) >= MIN_SECRET
        ):
            vals.add(v)
    forms = set()
    for v in vals:
        b = v.encode()
        forms |= {
            v,
            v[::-1],
            b.hex(),
            b.hex().upper(),
            urllib.parse.quote(v, safe=""),
            base64.b64encode(b).decode(),
            base64.urlsafe_b64encode(b).decode(),
            base64.b64encode(b).decode().rstrip("="),
            base64.b64encode(b[::-1]).decode(),
        }
    return {f for f in forms if len(f) >= MIN_SECRET}


def main():
    data = sys.stdin.buffer.read()
    reasons = []
    if not data.strip():
        reasons.append("empty")
    if len(data) > MAX:
        reasons.append("too-long")
    text = data.decode("utf-8", errors="replace")
    if "\x00" in text:
        reasons.append("nul")
    pats = load_patterns()
    secret, fail, blob, envline = (
        pats.get(k)
        for k in ("CHIEF_SECRET_PAT", "CHIEF_FAIL_PAT", "CHIEF_BLOB_PAT", "CHIEF_ENVLINE_PAT")
    )
    if not all((secret, fail, blob, envline)):
        reasons.append("patterns-missing")
    else:
        vs = views(text)
        for v in vs:
            if re.search(secret, v):
                reasons.append("secret-pattern")
            if re.search(fail, v):
                reasons.append("error-text")
        if re.search(blob, vs[1]):
            reasons.append("blob")
        if len(re.findall(envline, vs[1], re.M)) >= 3:
            reasons.append("env-lines")
    for form in secret_values():
        if form in text or any(form in v for v in views(text)):
            reasons.append("secret-value")
            break
    if re.search(
        r"!\[[^\]]*\]\(|<\s*(img|script|iframe|form|svg|object|embed|style|link|meta)\b",
        html.unescape(text),
        re.I,
    ):
        reasons.append("active-content")
    # A reply that is only an Action Items block answered nothing.
    m = re.search(r"^#{1,4}\s*Action Items\s*$|^Action Items\s*$", text, re.M | re.I)
    if m and not re.sub(r"[\s`*_#>-]", "", text[: m.start()]):
        reasons.append("no-answer-text")
    # Action Items are for other people: the bot never names itself there.
    if m and re.search(r"admiral[- ]worlock", text[m.start() :], re.I):
        reasons.append("self-action-item")
    if reasons:
        print(" ".join(sorted(set(reasons))))
        return 1
    return 0


def run():
    try:
        return main()
    except Exception:
        print("check-crashed")
        sys.exit(2)


if __name__ == "__main__":
    sys.exit(run())
