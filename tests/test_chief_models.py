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

    def test_notes_results_to_a_file_and_publishes_them(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        with mock.patch.dict(os.environ, {"CHIEF_MODEL_RESULTS": path}):
            for argv in (["cool", "openrouter/a/alpha:free"], ["ok", "b/bravo:free"]):
                with mock.patch.object(cm.sys, "argv", ["chief-models.py", *argv]):
                    self.assertEqual(cm.main(), 0)
        with mock.patch.object(cm.model_health, "report", return_value=True) as report, \
             mock.patch.object(cm.sys, "argv", ["chief-models.py", "publish", path]):
            self.assertEqual(cm.main(), 0)
        os.unlink(path)
        report.assert_called_once_with(
            [{"model": "a/alpha:free", "ok": False}, {"model": "b/bravo:free", "ok": True}]
        )


class Memory(unittest.TestCase):
    def test_two_failures_skip_and_success_clears(self):
        mh = cm.model_health
        fail = mh.result("openrouter/a/x:free", False)
        good = mh.result("a/x:free", True)
        self.assertEqual(mh.skipped({}, [fail]), set())
        self.assertEqual(mh.skipped({"a/x:free": 1}, [fail]), {"a/x:free"})
        self.assertEqual(mh.skipped({"a/x:free": 5}, [good]), set())
        self.assertEqual(mh.skipped({"a/x:free": 5}, [good, fail]), set())

    def test_no_key_means_no_network(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(cm.model_health.opener, "open") as opened:
            self.assertEqual(cm.model_health.read(), (None, {}))
            self.assertFalse(cm.model_health.report([{"model": "a/x:free", "ok": True}]))
        opened.assert_not_called()

    def test_unreachable_memory_is_not_an_error(self):
        with mock.patch.dict(os.environ, {"CHIEF_STATE_KEY": "k"}), \
             mock.patch.object(cm.model_health.opener, "open", side_effect=OSError("down")):
            self.assertEqual(cm.model_health.read(), (None, {}))

    def test_bad_reply_fields_are_dropped(self):
        reply = {"models": ["a/x:free", "paid/model", 3], "failures": {"a/x:free": 2, "bad": 9}}
        with mock.patch.object(cm.model_health, "call", return_value=reply):
            self.assertEqual(cm.model_health.read(), (["a/x:free"], {"a/x:free": 2}))


class ListCommand(unittest.TestCase):
    def run_list(self, failures, env_extra=None, saved=None):
        env = {
            "GITHUB_REPOSITORY": "o/r",
            "CHIEF_MODEL_PREFERRED": "a/alpha:free",
        }
        env.update(env_extra or {})
        tmp = tempfile.NamedTemporaryFile(delete=False)
        env["GITHUB_OUTPUT"] = tmp.name
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(cm.urllib.request, "urlopen", return_value=fake_urlopen(MODELS_PAYLOAD)), \
             mock.patch.object(cm.model_health, "read", return_value=(saved, failures)), \
             mock.patch.object(cm, "remaining_free_requests", return_value=None):
            rc = cm.main.__wrapped__() if hasattr(cm.main, "__wrapped__") else None
            with mock.patch.object(cm.sys, "argv", ["chief-models.py", "list"]):
                rc = cm.main()
        tmp.close()
        with open(tmp.name, encoding="utf-8") as f:
            out = f.read()
        os.unlink(tmp.name)
        return rc, out

    def test_list_orders_and_skips_failing(self):
        rc, out = self.run_list({"b/bravo:free": 2, "c/charlie:free": 1})
        self.assertEqual(rc, 0)
        self.assertIn("models=openrouter/a/alpha:free,openrouter/c/charlie:free", out)

    def test_list_reuses_the_saved_list(self):
        rc, out = self.run_list({}, saved=["z/zulu:free", "a/alpha:free"])
        self.assertIn("models=openrouter/a/alpha:free,openrouter/z/zulu:free", out)

    def test_list_keeps_everything_when_all_are_failing(self):
        rc, out = self.run_list({"z/zulu:free": 2}, saved=["z/zulu:free"])
        self.assertIn("models=openrouter/z/zulu:free", out)

    def test_list_preferred_accepts_prefixed_form(self):
        with mock.patch.dict(os.environ, {"CHIEF_MODEL_PREFERRED": "openrouter/a/alpha:free"}):
            rc, out = self.run_list({})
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
             mock.patch.object(cm.model_health, "read", return_value=(None, {})), \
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
             mock.patch.object(cm.model_health, "read", return_value=(None, {})), \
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
             mock.patch.object(cm.model_health, "read", return_value=(None, {})), \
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


if __name__ == "__main__":
    unittest.main()
