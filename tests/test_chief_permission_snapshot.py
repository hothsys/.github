"""Offline checks for the manual App permissions baseline."""

import base64
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts/chief"))
import permission_snapshot as snapshot


class ManualBaselineTests(unittest.TestCase):
    def test_no_real_keys_or_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = pathlib.Path(tmp) / "synthetic-test-gen.pem"
            pub = pathlib.Path(tmp) / "synthetic-test-gen.pub"
            subprocess.run(
                [
                    "openssl",
                    "genpkey",
                    "-algorithm",
                    "RSA",
                    "-pkeyopt",
                    "rsa_keygen_bits:2048",
                    "-out",
                    str(key),
                ],
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
                check=True,
                capture_output=True,
            )
            encoded = snapshot.app_jwt("synthetic-app", key.read_text(), 500)
            header, claims, sig = encoded.split(".")

            def decode(value):
                return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

            self.assertEqual(
                json.loads(decode(claims)),
                {"iss": "synthetic-app", "iat": 440, "exp": 620},
            )
            signature = pathlib.Path(tmp) / "synthetic.sig"
            signature.write_bytes(decode(sig))
            examined = subprocess.run(
                [
                    "openssl",
                    "dgst",
                    "-sha256",
                    "-verify",
                    str(pub),
                    "-signature",
                    str(signature),
                ],
                input=f"{header}.{claims}".encode(),
                check=True,
                capture_output=True,
            )
            self.assertIn(b"Verified OK", examined.stdout)

    def test_mismatch_report_fails_and_counts_without_details(self):
        result = io.StringIO()
        with contextlib.redirect_stdout(result):
            self.assertEqual(
                snapshot.report(
                    {
                        "account": {"login": "hothsys", "type": "Organization"},
                        "permissions": {
                            "contents": "read",
                            "actions": "write",
                            "checks": "write",
                        },
                    },
                    {"contents": "write", "actions": "read"},
                ),
                1,
            )
        text = result.getvalue()
        self.assertIn("::error::", text)
        self.assertNotIn("::warning::", text)
        self.assertIn("2 grant(s) exceed policy", text)
        self.assertIn("1 grant(s) are below policy", text)
        for value in ("contents", "actions", "checks"):
            self.assertNotIn(value, text)

    def test_matching_grants_pass(self):
        result = io.StringIO()
        with contextlib.redirect_stdout(result):
            self.assertEqual(
                snapshot.report(
                    {
                        "account": {"login": "hothsys", "type": "Organization"},
                        "permissions": {"contents": "write", "metadata": "read"},
                    },
                    {"contents": "write"},
                ),
                0,
            )
        self.assertIn("grants match policy", result.getvalue())

    def test_wrong_org_or_missing_grants_stop(self):
        for document in (
            {
                "account": {"login": "not-hothsys", "type": "Organization"},
                "permissions": {"actions": "write"},
            },
            {"account": {"login": "hothsys", "type": "Organization"}},
        ):
            with self.assertRaises((RuntimeError, TypeError, ValueError)):
                snapshot.report(document, {"actions": "write"})

    def test_fixed_read_only_request_and_no_redirect(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"permissions": {}}'
        with mock.patch.object(snapshot.urllib.request, "build_opener") as build:
            build.return_value.open.return_value = response
            self.assertEqual(snapshot.fetch_installation("synthetic"), {"permissions": {}})
            request = build.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, "https://api.github.com/orgs/hothsys/installation")
            self.assertIsInstance(build.call_args.args[1], snapshot.NoRedirect)


if __name__ == "__main__":
    unittest.main()
