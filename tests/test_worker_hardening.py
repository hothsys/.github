"""Worker hardening tests (#713): checked GitHub call results, a missing
installation, reading past the first 100 repos, and dispatch outcomes.
Runs the real worker/worker.js exports under node with a fake GitHub
request function; no network."""
import pathlib, shutil, subprocess, sys, tempfile

root = pathlib.Path(__file__).resolve().parent.parent
node = shutil.which("node")
if not node:
    print("FAIL node not found; worker tests need node")
    sys.exit(1)

harness = """
import assert from "node:assert";
import worker, {
	dispatchAll,
	dispatchOutcome,
	findInstallation,
	installationToken,
	listInstallationRepos,
	sweepTargets,
} from "./worker.js";

const reply = (status, body) => ({
	ok: status >= 200 && status < 300,
	status,
	json: async () => body,
});
const repos = (n, start = 0) =>
	Array.from({ length: n }, (_, i) => ({ name: `repo-${start + i}` }));

// Missing installation is a clear error, not a TypeError on undefined.
assert.throws(() => findInstallation([]), /no GitHub App installation for hothsys/);
assert.throws(() => findInstallation({ message: "Bad credentials" }), /not a list/);
assert.equal(
	findInstallation([{ id: 7, account: { login: "hothsys" } }]).id,
	7,
);

// A failed installations call throws with its status.
await assert.rejects(
	installationToken({}, async () => reply(401, { message: "Bad credentials" }), "jwt"),
	/GitHub GET \\/app\\/installations\\?per_page=100&page=1: 401/,
);
// Installation present but token call fails: status surfaces, no undefined token.
await assert.rejects(
	installationToken(
		{},
		async (_t, path) =>
			path.startsWith("/app/installations?")
				? reply(200, [{ id: 7, account: { login: "hothsys" } }])
				: reply(403, { message: "Forbidden" }),
		"jwt",
	),
	/access_tokens: 403/,
);
// Token response without a token is an error, not a silent undefined.
await assert.rejects(
	installationToken(
		{},
		async (_t, path) =>
			path.startsWith("/app/installations?")
				? reply(200, [{ id: 7, account: { login: "hothsys" } }])
				: reply(201, {}),
		"jwt",
	),
	/no token/,
);
// A non-array 2xx installations response is invalid, not end of pagination,
// on the first page and after a valid full page alike.
await assert.rejects(
	installationToken({}, async () => reply(200, { message: "nope" }), "jwt"),
	/installations response is not a list/,
);
await assert.rejects(
	installationToken(
		{},
		async (_t, path) =>
			path.endsWith("page=1")
				? reply(
						200,
						Array.from({ length: 100 }, (_, i) => ({
							id: i,
							account: { login: `other-${i}` },
						})),
					)
				: reply(200, { message: "nope" }),
		"jwt",
	),
	/installations response is not a list/,
);
// Happy path, with the installation on the second page.
const many = Array.from({ length: 100 }, (_, i) => ({
	id: i,
	account: { login: `other-${i}` },
}));
assert.equal(
	await installationToken(
		{},
		async (_t, path) => {
			if (path.endsWith("page=1")) return reply(200, many);
			if (path.endsWith("page=2"))
				return reply(200, [{ id: 7, account: { login: "hothsys" } }]);
			assert.match(path, /\\/app\\/installations\\/7\\/access_tokens/);
			return reply(201, { token: "tok" });
		},
		"jwt",
	),
	"tok",
);

// Repos read past the first 100.
const pages = {
	1: { total_count: 205, repositories: repos(100) },
	2: { total_count: 205, repositories: repos(100, 100) },
	3: { total_count: 205, repositories: repos(5, 200) },
};
const all = await listInstallationRepos("tok", async (_t, path) =>
	reply(200, pages[path.split("&page=")[1]]),
);
assert.equal(all.length, 205);
assert.equal(all[204].name, "repo-204");

// A failed or malformed repositories call throws instead of crashing later.
await assert.rejects(
	listInstallationRepos("tok", async () => reply(500, {})),
	/repositories\\?per_page=100&page=1: 500/,
);
await assert.rejects(
	listInstallationRepos("tok", async () => reply(200, { message: "nope" })),
	/no list/,
);

// Dispatch outcomes: accepted, not adopted, and everything else is an error.
assert.equal(dispatchOutcome(204), "accepted");
assert.equal(dispatchOutcome(404), "skipped");
assert.equal(dispatchOutcome(403), "error");
assert.equal(dispatchOutcome(500), "error");

// A rejected or failed dispatch is logged and the rest still run.
const tried = [];
const errors = [];
const originalError = console.error;
console.error = (...args) => errors.push(args.join(" "));
try {
	await assert.rejects(
		dispatchAll(
			"tok",
			[["a", "x.yml"], ["b", "x.yml"], ["c", "x.yml"], ["d", "x.yml"]],
			async (_t, path) => {
				const repo = path.split("/")[3];
				tried.push(repo);
				if (repo === "b") throw new Error("network down");
				return { status: repo === "c" ? 500 : 204 };
			},
		),
		/dispatch failed: b\/x.yml, c\/x.yml/,
	);
} finally {
	console.error = originalError;
}
assert.deepEqual(tried, ["a", "b", "c", "d"]);
assert.ok(errors.includes("b: x.yml dispatch failed: network down"));
await dispatchAll("tok", [["a", "x.yml"]], async () => ({ status: 404 }));

// Every repo is swept exactly once an hour, within and past the 12 slots.
for (const count of [1, 12, 13, 30]) {
	const names = repos(count).map((r) => r.name);
	const swept = [];
	for (let minute = 2; minute < 60; minute += 5)
		swept.push(...sweepTargets(names, minute));
	assert.deepEqual(swept.sort(), [...names].sort(), `${count} repos`);
}

// A scheduled run that fails before dispatch logs once and rejects the
// waitUntil promise, so the Cron event is recorded as failed.
let captured;
const logged = [];
const realError = console.error;
console.error = (...args) => logged.push(args.join(" "));
try {
	await worker.scheduled(
		{ cron: "0 12 * * *", scheduledTime: Date.now() },
		{},
		{ waitUntil: (p) => (captured = p) },
	);
	await assert.rejects(captured);
} finally {
	console.error = realError;
}
assert.equal(logged.length, 1);
assert.match(logged[0], /^scheduled run failed: /);

console.log("worker hardening harness: all checks passed");
"""

with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    (work / "worker.js").write_text((root / "worker/worker.js").read_text())
    (work / "harness.mjs").write_text(harness)
    result = subprocess.run(
        [node, "harness.mjs"], cwd=work, capture_output=True, text=True
    )
print(result.stdout, end="")
if result.returncode != 0:
    print(result.stderr, file=sys.stderr)
    print("FAIL worker hardening harness")
    sys.exit(1)
print("ok   worker hardening")
