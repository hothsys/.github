import importlib.util
import io
import json
import os
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "chief_models", os.path.join(os.path.dirname(__file__), "..", ".github", "scripts", "chief-models.py")
)
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)

MODELS_PAYLOAD = {
    "data": [
        {"id": "a/alpha:free", "context_length": 32000, "supported_parameters": ["tools"]},
        {"id": "b/bravo:free", "context_length": 128000, "supported_parameters": ["tools"]},
        {"id": "c/charlie:free", "context_length": 64000, "supported_parameters": ["tools"]},
        {"id": "d/delta", "context_length": 999999, "supported_parameters": ["tools"]},
        {"id": "e/echo:free", "context_length": 256000, "supported_parameters": []},
    ]
}


def fake_urlopen(payload):
    resp = io.BytesIO(json.dumps(payload).encode())
    resp.__enter__ = lambda s: s
    resp.__exit__ = mock.Mock(return_value=False)
    return resp


class Keys(unittest.TestCase):
    def test_safe(self):
        self.assertEqual(cm.safe("google/gemma-4-31b-it:free"), "google-gemma-4-31b-it-free")

    def test_bucket_keys(self):
        now = 1000 * cm.COOL_SECONDS + 5
        self.assertEqual(cm.cool_key("m", now), "chief-cool-1000-m")
        day = 100 * cm.BENCH_SECONDS + 5
        self.assertEqual(cm.bench_key("m", day), "chief-bench-100-m")

    def test_parse_cooled(self):
        now = 1000 * cm.COOL_SECONDS + 5
        keys = [
            "chief-cool-1000-hot",   # recorded this bucket: cooled
            "chief-cool-999-warm",   # previous bucket, expired at the boundary
            "chief-cool-998-cold",   # expired
            "chief-bench-11-today",  # 12 * 86400 > now
            "chief-bench-0-old",     # expired
            "unrelated-key",
        ]
        # warm expired at the bucket boundary, per the agreed bucket semantics.
        self.assertEqual(cm.parse_cooled(keys, now), {"hot", "today"})


class Listing(unittest.TestCase):
    def test_fetch_free_models_filters(self):
        with mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(MODELS_PAYLOAD)):
            self.assertEqual(
                cm.fetch_free_models(),
                [("a/alpha:free", 32000), ("b/bravo:free", 128000), ("c/charlie:free", 64000)],
            )

    def test_order_preferred_first_then_context(self):
        models = [("a/alpha:free", 32000), ("b/bravo:free", 128000), ("c/charlie:free", 64000)]
        self.assertEqual(
            cm.order_models(models, ["c/charlie:free", "g/gone:free"]),
            ["c/charlie:free", "b/bravo:free", "a/alpha:free"],
        )

    def test_remaining_free_requests(self):
        payload = {"data": {"usage_daily": 30, "free_model_daily_requests": 50}}
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), \
             mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(payload)):
            self.assertEqual(cm.remaining_free_requests(), 20)
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ.pop("OPENROUTER_API_KEY", None)
            self.assertIsNone(cm.remaining_free_requests())

    def test_remaining_free_requests_dict_limit(self):
        # #463: the live /key payload once carried a dict under limit; degrade to None, never crash.
        payload = {"data": {"usage_daily": 30, "limit": {"requests": 50}, "label": "hothsys-chief"}}
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}),              mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(payload)):
            self.assertIsNone(cm.remaining_free_requests())

    def test_remaining_free_requests_dict_usage(self):
        payload = {"data": {"usage_daily": {"count": 30}, "free_model_daily_requests": 50}}
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}),              mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(payload)):
            self.assertEqual(cm.remaining_free_requests(), 50)

    def test_list_cache_keys_paginates(self):
        pages = [
            {"actions_caches": [{"key": f"k{i}"} for i in range(100)]},
            {"actions_caches": [{"key": "k100"}]},
        ]
        calls = []

        def fake_run(cmd, capture_output, text, check):
            calls.append(cmd)
            r = mock.Mock()
            r.stdout = json.dumps(pages[len(calls) - 1])
            return r

        with mock.patch.object(cm.subprocess, "run", side_effect=fake_run):
            keys = cm.list_cache_keys("o/r")
        self.assertEqual(len(keys), 101)
        self.assertEqual(len(calls), 2)
        self.assertIn("page=2", calls[1][2])

    def test_list_cache_keys_tolerates_api_failure(self):
        def boom(cmd, capture_output, text, check):
            raise cm.subprocess.CalledProcessError(1, cmd)

        with mock.patch.object(cm.subprocess, "run", side_effect=boom):
            self.assertEqual(cm.list_cache_keys("o/r"), [])

    def test_cool_strips_openrouter_prefix(self):
        saved = []
        with mock.patch.object(cm, "save_cache", side_effect=lambda k: saved.append(k) or True),              mock.patch.object(cm.sys, "argv", ["chief-models.py", "cool", "openrouter/a/alpha:free"]):
            self.assertEqual(cm.main(), 0)
        self.assertEqual(saved, [cm.cool_key("a/alpha:free", cm.time.time())])


class ListCommand(unittest.TestCase):
    def run_list(self, cache_keys, env_extra=None):
        env = {
            "GITHUB_REPOSITORY": "o/r",
            "CHIEF_MODEL_PREFERRED": "a/alpha:free",
        }
        env.update(env_extra or {})
        tmp = tempfile.NamedTemporaryFile(delete=False)
        env["GITHUB_OUTPUT"] = tmp.name
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(MODELS_PAYLOAD)), \
             mock.patch.object(cm, "list_cache_keys", return_value=cache_keys), \
             mock.patch.object(cm, "remaining_free_requests", return_value=None):
            rc = cm.main.__wrapped__() if hasattr(cm.main, "__wrapped__") else None
            with mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
                rc = cm.main()
        tmp.close()
        with open(tmp.name, encoding="utf-8") as f:
            out = f.read()
        os.unlink(tmp.name)
        return rc, out

    def test_list_orders_and_skips_cooled(self):
        bucket = int(cm.time.time() // cm.COOL_SECONDS)
        keys = [f"chief-cool-{bucket}-b-bravo-free"]
        rc, out = self.run_list(keys)
        self.assertEqual(rc, 0)
        self.assertIn("models=openrouter/a/alpha:free,openrouter/c/charlie:free", out)

    def test_list_preferred_accepts_prefixed_form(self):
        with mock.patch.dict(os.environ, {"CHIEF_MODEL_PREFERRED": "openrouter/a/alpha:free"}):
            rc, out = self.run_list([])
        self.assertEqual(rc, 0)
        self.assertIn("models=openrouter/a/alpha:free,openrouter/b/bravo:free,openrouter/c/charlie:free", out)

    def test_list_fetch_failure_falls_back_to_static(self):
        env = {
            "GITHUB_REPOSITORY": "o/r",
            "CHIEF_MODEL_STATIC": "openrouter/x/xray:free, y/yankee:free",
        }
        fd, path = tempfile.mkstemp()
        os.close(fd)
        env["GITHUB_OUTPUT"] = path
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(cm.urllib.request, "urlopen", side_effect=OSError("down")), \
             mock.patch.object(cm, "list_cache_keys", return_value=[]), \
             mock.patch.object(cm, "remaining_free_requests", return_value=None), \
             mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
            rc = cm.main()
        with open(path, encoding="utf-8") as f:
            out = f.read()
        os.unlink(path)
        self.assertEqual(rc, 0)
        self.assertIn("models=openrouter/x/xray:free,openrouter/y/yankee:free", out)

    def test_list_fetch_failure_uses_builtin_default_without_env(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": path}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(cm.urllib.request, "urlopen", side_effect=OSError("down")), \
             mock.patch.object(cm, "list_cache_keys", return_value=[]), \
             mock.patch.object(cm, "remaining_free_requests", return_value=None), \
             mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
            rc = cm.main()
        with open(path, encoding="utf-8") as f:
            out = f.read()
        os.unlink(path)
        self.assertEqual(rc, 0)
        self.assertIn(
            "models=openrouter/google/gemma-4-31b-it:free,openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
            out,
        )

    def test_list_preferred_defaults_to_static_when_unset(self):
        env = {
            "GITHUB_REPOSITORY": "o/r",
            "CHIEF_MODEL_STATIC": "c/charlie:free",
        }
        fd, path = tempfile.mkstemp()
        os.close(fd)
        env["GITHUB_OUTPUT"] = path
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(MODELS_PAYLOAD)), \
             mock.patch.object(cm, "list_cache_keys", return_value=[]), \
             mock.patch.object(cm, "remaining_free_requests", return_value=None), \
             mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
            rc = cm.main()
        with open(path, encoding="utf-8") as f:
            out = f.read()
        os.unlink(path)
        self.assertEqual(rc, 0)
        self.assertIn("models=openrouter/c/charlie:free,openrouter/b/bravo:free,openrouter/a/alpha:free", out)

    def test_list_empty_when_no_requests_left(self):
        with mock.patch.object(cm, "remaining_free_requests", return_value=0), \
             mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
            tmp = tempfile.NamedTemporaryFile(delete=False)
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": tmp.name, "GITHUB_REPOSITORY": "o/r"}):
                rc = cm.main()
            tmp.close()
            with open(tmp.name, encoding="utf-8") as f:
                out = f.read()
            os.unlink(tmp.name)
        self.assertEqual(rc, 0)
        self.assertIn("models=\n", out)


class Saving(unittest.TestCase):
    ENV = {"ACTIONS_RESULTS_URL": "https://results.invalid/some/path/", "ACTIONS_RUNTIME_TOKEN": "t"}

    def save(self, replies):
        seen = []

        def opener(req, timeout):
            seen.append(req)
            reply = replies[len(seen) - 1]
            if isinstance(reply, Exception):
                raise reply
            return fake_urlopen(reply)

        with mock.patch.dict(os.environ, self.ENV, clear=True), \
             mock.patch.object(cm.urllib.request, "urlopen", side_effect=opener):
            return cm.save_cache("chief-cool-1-m"), seen

    def test_creates_uploads_and_finalizes(self):
        ok, seen = self.save(
            [{"ok": True, "signed_upload_url": "https://blob.invalid/x?sig=1"}, {}, {"ok": True}]
        )
        self.assertTrue(ok)
        base = "https://results.invalid/twirp/github.actions.results.api.v1.CacheService/"
        self.assertEqual(
            [(r.get_method(), r.full_url) for r in seen],
            [
                ("POST", base + "CreateCacheEntry"),
                ("PUT", "https://blob.invalid/x?sig=1"),
                ("POST", base + "FinalizeCacheEntryUpload"),
            ],
        )
        self.assertIsNone(seen[1].get_header("Authorization"))
        self.assertEqual(json.loads(seen[2].data)["size_bytes"], "1")

    def test_repeat_key_is_harmless(self):
        err = cm.urllib.error.HTTPError("https://results.invalid", 409, "exists", {}, None)
        self.assertTrue(self.save([err])[0])

    def test_refused_entry_is_not_reported_as_saved(self):
        ok, seen = self.save([{"ok": False, "message": "denied"}])
        self.assertEqual((ok, len(seen)), (False, 1))

    def test_no_cache_values(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(cm.urllib.request, "urlopen") as opened:
            self.assertFalse(cm.save_cache("k"))
        opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
