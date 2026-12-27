"""The worker's model memory (#771): key check, skip counts, success, expiry.

Runs the real worker/worker.js under node with node's built-in SQLite; no network.
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
node = shutil.which("node")
if not node:
    print("FAIL node not found; worker tests need node")
    sys.exit(1)

harness = """
import assert from "node:assert";
import { DatabaseSync } from "node:sqlite";
import worker, { ModelHealth } from "./worker.js";

const db = new DatabaseSync(":memory:");
const sql = {
	exec(query, ...args) {
		const rows = db.prepare(query).all(...args);
		return { toArray: () => rows };
	},
};
const memory = new ModelHealth({ storage: { sql } });
const env = {
	CHIEF_STATE_KEY: "k",
	MODEL_HEALTH: { idFromName: (n) => n, get: () => memory },
};
const call = (path, key, body, e = env) =>
	worker.fetch(
		new Request(`https://w.invalid${path}`, {
			method: body ? "POST" : "GET",
			headers: key ? { Authorization: `Bearer ${key}` } : {},
			body: body && JSON.stringify(body),
		}),
		e,
	);
const read = async () => (await call("/model-health", "k")).json();

assert.equal((await call("/", "k")).status, 404);
assert.equal((await call("/model-health")).status, 401);
assert.equal((await call("/model-health", "wrong")).status, 401);
assert.equal((await call("/model-health", "", null, {})).status, 401);

const bad = { model: "a/x:free", ok: false };
await call("/model-health", "k", {
	models: ["a/x:free", "paid/model"],
	results: [bad, bad, { model: "paid/model", ok: false }],
});
assert.deepEqual(await read(), { models: ["a/x:free"], failures: { "a/x:free": 2 } });
await call("/model-health", "k", { results: [{ model: "a/x:free", ok: true }] });
assert.deepEqual((await read()).failures, {});

await call("/model-health", "k", { results: [bad, bad] });
const start = Date.now();
const after = (minutes) => {
	Date.now = () => start + minutes * 60 * 1000;
	return read();
};
assert.deepEqual((await after(59)).failures, { "a/x:free": 2 });
assert.deepEqual(await after(61), { models: ["a/x:free"], failures: {} });
assert.deepEqual(await after(25 * 60), { models: null, failures: {} });
console.log("ok   worker model memory");
"""

with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    (work / "worker.js").write_text((root / "worker/worker.js").read_text())
    (work / "package.json").write_text('{"type": "module"}')
    (work / "harness.mjs").write_text(harness)
    flags = ["--experimental-sqlite"]
    result = subprocess.run(
        [node, *flags, "harness.mjs"], cwd=work, capture_output=True, text=True
    )
print(result.stdout, end="")
if result.returncode != 0:
    print(result.stderr, file=sys.stderr)
    sys.exit(1)
