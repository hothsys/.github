"""Read only the App's own organization installation, then report counts."""

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import policy

ORG = "hothsys"
URL = "https://api.github.com/orgs/hothsys/installation"
MAX_RESPONSE = 128 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def app_jwt(client_id, private_key, now):
    if not client_id or not private_key:
        raise ValueError("App credential is not configured")
    header = b64url(b'{"alg":"RS256","typ":"JWT"}')
    claims = b64url(
        json.dumps({"iat": now - 60, "exp": now + 120, "iss": client_id}).encode()
    )
    message = header + b"." + claims
    fd = os.memfd_create("app-audit-key", flags=os.MFD_CLOEXEC)
    try:
        with os.fdopen(os.dup(fd), "wb") as handle:
            handle.write(private_key.encode())
        os.lseek(fd, 0, os.SEEK_SET)
        process = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", f"/proc/self/fd/{fd}"],
            input=message,
            capture_output=True,
            check=True,
            timeout=10,
            pass_fds=(fd,),
            env={"PATH": "/usr/bin:/bin"},
        )
    finally:
        os.close(fd)
    return (message + b"." + b64url(process.stdout)).decode("ascii")


def fetch_installation(token):
    req = urllib.request.Request(
        URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "hothsys-permission-audit",
        },
    )
    with urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    ).open(req, timeout=15) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("installation snapshot is too large")
    return json.loads(data)


def excess_app_permissions(held, expected):
    """List unapproved scopes and stronger-than-declared grants."""
    if not isinstance(held, dict) or not isinstance(expected, dict):
        raise TypeError("permission comparison needs two permission maps")
    for grants in (held, expected):
        if any(
            not isinstance(name, str)
            or not name
            or not isinstance(level, str)
            or level not in policy.LEVELS
            for name, level in grants.items()
        ):
            raise RuntimeError("permission map contains an unrecognized grant")
    return [
        (name, actual, expected.get(name, "none"))
        for name, actual in sorted(held.items())
        if policy.LEVELS[actual] > policy.LEVELS[expected.get(name, "none")]
        and not (name == "metadata" and actual == "read" and name not in expected)
    ]


def report(snapshot, expected):
    account = snapshot.get("account") if isinstance(snapshot, dict) else None
    if (
        not isinstance(account, dict)
        or account.get("login") != ORG
        or account.get("type") != "Organization"
    ):
        raise ValueError(
            "installation snapshot did not identify the expected organization"
        )
    held = snapshot.get("permissions")
    excess = excess_app_permissions(held, expected)
    low = sum(
        policy.LEVELS[held.get(name, "none")] < policy.LEVELS[want]
        for name, want in expected.items()
    )
    if excess:
        print(f"::warning::App permission audit: {len(excess)} grant(s) exceed policy")
    if low:
        print(f"::warning::App permission audit: {low} grant(s) are below policy")
    if not excess and not low:
        print("App permission audit: grants match policy")
    return 0


def main():
    try:
        expected = policy.load_policy(Path(".github/chief-policy.json"))[
            "app_permissions"
        ]
        pin = os.environ.pop("PERMISSION_AUDIT_APP_KEY", "")
        token = app_jwt(os.environ.get("APP_CLIENT_ID", ""), pin, int(time.time()))
        del pin
        return report(fetch_installation(token), expected)
    except (OSError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError):
        # Do not print credential, subprocess stderr, URLs with parameters, or grant details.
        print(
            "::error::App permission audit could not verify the installation snapshot"
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
