// WebCrypto only imports PKCS#8; wrap GitHub's PKCS#1 key so the .pem works as downloaded.
function pkcs1to8(k) {
	const len = (n) =>
		n < 128 ? [n] : n < 256 ? [0x81, n] : [0x82, n >> 8, n & 255];
	const tlv = (t, c) => [t, ...len(c.length), ...c];
	const algo = [
		0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01,
		0x01, 0x05, 0x00,
	];
	return new Uint8Array(
		tlv(0x30, [0x02, 0x01, 0x00, ...algo, ...tlv(0x04, [...k])]),
	).buffer;
}

async function appJwt(env) {
	const now = Math.floor(Date.now() / 1000);
	const b64 = (o) =>
		btoa(JSON.stringify(o))
			.replace(/=+$/, "")
			.replace(/\+/g, "-")
			.replace(/\//g, "_");
	const rsa = /BEGIN RSA PRIVATE KEY/.test(env.APP_PRIVATE_KEY); // GitHub's download is PKCS#1
	const raw = Uint8Array.from(
		atob(env.APP_PRIVATE_KEY.replace(/-----[^-]+-----|\s/g, "")),
		(c) => c.charCodeAt(0),
	);
	const key = await crypto.subtle.importKey(
		"pkcs8",
		rsa ? pkcs1to8(raw) : raw.buffer,
		{ name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
		false,
		["sign"],
	);
	const unsigned = `${b64({ alg: "RS256", typ: "JWT" })}.${b64({ iat: now - 60, exp: now + 540, iss: env.APP_CLIENT_ID })}`;
	const sig = await crypto.subtle.sign(
		"RSASSA-PKCS1-v1_5",
		key,
		new TextEncoder().encode(unsigned),
	);
	const s = btoa(String.fromCharCode(...new Uint8Array(sig)))
		.replace(/=+$/, "")
		.replace(/\+/g, "-")
		.replace(/\//g, "_");
	return `${unsigned}.${s}`;
}

async function gh(token, path, init) {
	return fetch(`https://api.github.com${path}`, {
		...init,
		headers: {
			Authorization: `Bearer ${token}`,
			Accept: "application/vnd.github+json",
			"User-Agent": "hothsys-chief-scheduler",
		},
	});
}

// Every GitHub call result is checked before its body is trusted: a failed
// call throws with its status instead of surfacing later as an undefined
// token, a missing list, or a TypeError far from the cause.
async function ghJson(token, path, init, request = gh) {
	const response = await request(token, path, init);
	if (!response.ok)
		throw new Error(
			`GitHub ${init?.method ?? "GET"} ${path}: ${response.status}`,
		);
	return response.json();
}

export function findInstallation(installations, login = "hothsys") {
	if (!Array.isArray(installations))
		throw new Error("GitHub installations response is not a list");
	const found = installations.find((i) => i.account?.login === login);
	if (!found) throw new Error(`no GitHub App installation for ${login}`);
	return found;
}

export async function installationToken(env, request = gh, jwt = null) {
	jwt ??= await appJwt(env);
	// Read past the first page so the installation is found however many
	// accounts have the App installed.
	let installation = null;
	for (let page = 1; !installation; page++) {
		const installations = await ghJson(
			jwt,
			`/app/installations?per_page=100&page=${page}`,
			undefined,
			request,
		);
		if (!Array.isArray(installations))
			throw new Error("GitHub installations response is not a list");
		if (installations.length === 0) break;
		installation = installations.find((i) => i.account?.login === "hothsys");
		if (installations.length < 100) break;
	}
	const { id } = findInstallation(installation ? [installation] : []);
	const { token } = await ghJson(
		jwt,
		`/app/installations/${id}/access_tokens`,
		{
			method: "POST",
			body: JSON.stringify({ permissions: { actions: "write" } }),
		},
		request,
	);
	if (!token) throw new Error("GitHub access token response has no token");
	return token;
}

// All repos the installation can see, past the first 100.
export async function listInstallationRepos(token, request = gh) {
	const repos = [];
	for (let page = 1; ; page++) {
		const body = await ghJson(
			token,
			`/installation/repositories?per_page=100&page=${page}`,
			undefined,
			request,
		);
		if (!Array.isArray(body?.repositories))
			throw new Error("GitHub repositories response has no list");
		repos.push(...body.repositories);
		if (body.repositories.length < 100) return repos;
		if (Number.isFinite(body.total_count) && repos.length >= body.total_count)
			return repos;
	}
}

// 204 accepted, 404 workflow not adopted in that repo, anything else is an
// error worth surfacing at error level, not a routine log line.
export function dispatchOutcome(status) {
	if (status === 204) return "accepted";
	if (status === 404) return "skipped";
	return "error";
}

function logDispatch(repo, file, status) {
	const outcome = dispatchOutcome(status);
	if (outcome === "skipped") console.log(`${repo}: skipped, no ${file}`);
	else if (outcome === "error")
		console.error(`${repo}: ${file} dispatch failed: ${status}`);
	else console.log(`${repo}: ${file} ${status}`);
}

// Dispatches each [repo, workflow] on main. One failure never stops the rest;
// any failure still fails the run once they have all been tried.
export async function dispatchAll(token, targets, request = gh) {
	const failed = [];
	for (const [repo, file] of targets) {
		try {
			const r = await request(
				token,
				`/repos/hothsys/${repo}/actions/workflows/${file}/dispatches`,
				// no inputs: sweep callers default to the sweep mode
				{ method: "POST", body: JSON.stringify({ ref: "main" }) },
			);
			logDispatch(repo, file, r.status);
			if (dispatchOutcome(r.status) === "error") failed.push(`${repo}/${file}`);
		} catch (error) {
			console.error(`${repo}: ${file} dispatch failed: ${error.message}`);
			failed.push(`${repo}/${file}`);
		}
	}
	if (failed.length) throw new Error(`dispatch failed: ${failed.join(", ")}`);
}

// Hourly sweep slots, 5 minutes apart, assigned by position in the sorted repo list.
// Any repo the App can see gets a slot automatically; up to 12 repos fit in the hour.
const SLOTS = [7, 12, 17, 22, 27, 32, 37, 42, 47, 52, 57, 2];
// Board sync fires every 15 minutes, on the :02/:17/:32/:47 wake-ups. GitHub's own
// schedule on chief-board.yml is throttled to hours, so the cadence lives here.
const BOARD_MINUTES = new Set([2, 17, 32, 47]);
// The gate's 15-minute pass fires here, on the :07/:22/:37/:52 wake-ups, because GitHub's
// cron is unreliable (issue #369). This replaces the schedule: lines in the callers.
const GATE_MINUTES = new Set([7, 22, 37, 52]);

// Use an existing tick, without changing any existing Cron Trigger.
const BOARD_SWEEP_CRON = "2-57/5 * * * *";
const BOARD_SWEEP_MINUTE = 12;

async function dispatchBoardSweep(
	event,
	env,
	token,
	now = Date.now(),
	request = gh,
) {
	if (event.cron !== BOARD_SWEEP_CRON || !Number.isFinite(event.scheduledTime))
		return;
	const tick = new Date(event.scheduledTime);
	if (tick.getUTCMinutes() !== BOARD_SWEEP_MINUTE) return;
	const mode = env.BOARD_SWEEP_MODE;
	if (mode !== "hourly" && mode !== "canary") return;
	const hour = tick.toISOString().slice(0, 13);
	const outcome = (result, status) => {
		console.log(
			JSON.stringify({ event: "board-sweep", slot: hour, result, status }),
		);
	};
	const age = now - event.scheduledTime;
	if (age < 0 || age >= 300_000) {
		outcome(age < 0 ? "skip-early" : "skip-stale");
		return;
	}
	if (mode === "canary" && env.BOARD_SWEEP_CANARY_SLOT !== hour) {
		outcome("skip-canary-slot-mismatch");
		return;
	}
	// Do not dispatch until an approved, durable, atomic one-per-slot claim is available.
	if (!env.BOARD_SWEEP_CLAIM) {
		outcome("skip-claim-binding-missing");
		return;
	}
	let stage = "claim";
	try {
		const claim = env.BOARD_SWEEP_CLAIM.getByName("board-sweep");
		const claimed = await claim.fetch(`https://claim.internal/${hour}`, {
			method: "POST",
		});
		if (claimed.status !== 201) {
			outcome("skip-claim-not-granted", claimed.status);
			return;
		}
		stage = "dispatch";
		const response = await request(
			token,
			"/repos/hothsys/.github/actions/workflows/board-sweep.yml/dispatches",
			{
				method: "POST",
				redirect: "error",
				body: JSON.stringify({ ref: "main", inputs: { slot: hour } }),
			},
		);
		outcome("dispatch-response", response.status);
	} catch {
		// A request may already have been accepted. Keep the claim; never retry the slot.
		outcome(stage === "claim" ? "claim-error" : "dispatch-unconfirmed");
	}
}

// A single row keeps the highest accepted UTC hour across restarts and deploys.
export class BoardSweepClaim {
	constructor(ctx) {
		this.sql = ctx.storage.sql;
		this.sql.exec(
			"CREATE TABLE IF NOT EXISTS sweep_slot (id INTEGER PRIMARY KEY, hour TEXT NOT NULL)",
		);
	}

	async fetch(request) {
		const hour = new URL(request.url).pathname.slice(1);
		if (
			request.method !== "POST" ||
			!/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3])$/.test(hour)
		) {
			return new Response(null, { status: 400 });
		}
		const rows = this.sql
			.exec(
				`INSERT INTO sweep_slot (id, hour) VALUES (1, ?)
			 ON CONFLICT(id) DO UPDATE SET hour = excluded.hour
			 WHERE excluded.hour > sweep_slot.hour RETURNING hour`,
				hour,
			)
			.toArray();
		return new Response(null, { status: rows.length === 1 ? 201 : 409 });
	}
}

// Which free models work, shared by every chief job (#771). Each failure is one
// row; a success removes the model's rows; rows older than 1 hour no longer
// count. The saved free-model list lasts a day. A Durable Object, so reports
// from jobs running together are not lost.
const FAILURE_MS = 60 * 60 * 1000;
const DAY_MS = 24 * 60 * 60 * 1000;
const MODEL_ID = /^[A-Za-z0-9~._/-]{1,120}:free$/;
const MAX_ITEMS = 200;

export class ModelHealth {
	constructor(ctx) {
		this.sql = ctx.storage.sql;
		this.sql.exec(
			"CREATE TABLE IF NOT EXISTS failure (model TEXT NOT NULL, at INTEGER NOT NULL)",
		);
		this.sql.exec(
			"CREATE TABLE IF NOT EXISTS free_list (id INTEGER PRIMARY KEY, models TEXT NOT NULL, at INTEGER NOT NULL)",
		);
	}

	async fetch(request) {
		const now = Date.now();
		this.sql.exec("DELETE FROM failure WHERE at <= ?", now - FAILURE_MS);
		if (request.method === "GET") {
			const list = this.sql
				.exec("SELECT models FROM free_list WHERE at > ?", now - DAY_MS)
				.toArray();
			const rows = this.sql
				.exec("SELECT model, COUNT(*) AS n FROM failure GROUP BY model")
				.toArray();
			return Response.json({
				models: list.length ? JSON.parse(list[0].models) : null,
				failures: Object.fromEntries(rows.map((r) => [r.model, r.n])),
			});
		}
		if (request.method !== "POST") return new Response(null, { status: 405 });
		let body;
		try {
			body = await request.json();
		} catch {
			return new Response(null, { status: 400 });
		}
		const valid = (m) => typeof m === "string" && MODEL_ID.test(m);
		const results = Array.isArray(body?.results) ? body.results : [];
		for (const r of results.slice(0, MAX_ITEMS)) {
			if (!valid(r?.model) || typeof r.ok !== "boolean") continue;
			if (r.ok) this.sql.exec("DELETE FROM failure WHERE model = ?", r.model);
			else
				this.sql.exec(
					"INSERT INTO failure (model, at) VALUES (?, ?)",
					r.model,
					now,
				);
		}
		const models = Array.isArray(body?.models)
			? body.models.filter(valid).slice(0, MAX_ITEMS)
			: [];
		if (models.length)
			this.sql.exec(
				"INSERT OR REPLACE INTO free_list (id, models, at) VALUES (1, ?, ?)",
				JSON.stringify(models),
				now,
			);
		return Response.json({ saved: true });
	}
}

// Compare digests, so the time taken says nothing about the key.
async function sameKey(given, expected) {
	const digest = async (s) =>
		new Uint8Array(
			await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)),
		);
	const [a, b] = await Promise.all([digest(given), digest(expected)]);
	return a.reduce((diff, byte, i) => diff | (byte ^ b[i]), 0) === 0;
}

export default {
	// The only public route: the model memory, behind CHIEF_STATE_KEY.
	async fetch(request, env) {
		if (new URL(request.url).pathname !== "/model-health")
			return new Response(null, { status: 404 });
		const given = request.headers.get("Authorization") || "";
		if (
			!env.CHIEF_STATE_KEY ||
			!(await sameKey(given, `Bearer ${env.CHIEF_STATE_KEY}`))
		)
			return new Response(null, { status: 401 });
		return env.MODEL_HEALTH.get(env.MODEL_HEALTH.idFromName("models")).fetch(
			request,
		);
	},
	async scheduled(event, env, ctx) {
		ctx.waitUntil(
			(async () => {
				const digest = event.cron === "0 12 * * *";
				const token = await installationToken(env);
				ctx.waitUntil(dispatchBoardSweep(event, env, token));
				const all = await listInstallationRepos(token);
				const skipped = all.filter(
					(r) => r.private !== false || r.archived,
				).length;
				const repos = all
					.filter((r) => r.private === false && !r.archived)
					.map((r) => r.name)
					.sort();
				const unslotted = repos.slice(SLOTS.length);
				if (unslotted.length)
					console.log(
						`warning: ${repos.length} repos, only ${SLOTS.length} hourly slots`,
					);
				if (digest) {
					console.log(
						`digest: excluded from sweeps (private or archived): ${skipped}`,
					);
					console.log(
						`digest: no hourly sweep slot: ${unslotted.join(", ") || "none"}`,
					);
				}
				const minute = new Date(event.scheduledTime).getUTCMinutes();
				const jobs = [];
				// One org-wide run covers every repo, so the board lives only in hothsys/.github.
				if (!digest && BOARD_MINUTES.has(minute))
					jobs.push([".github", "chief-board.yml"]);
				// Every repo with a chief-gate.yml caller gets its 15-minute pass.
				if (!digest && GATE_MINUTES.has(minute))
					for (const repo of repos) jobs.push([repo, "chief-gate.yml"]);
				// One digest job in hothsys/.github covers every repo (#771).
				const targets = digest
					? [".github"]
					: repos.filter((_r, i) => SLOTS[i] === minute);
				for (const repo of targets)
					jobs.push([repo, digest ? "chief-digest.yml" : "chief-sweep.yml"]);
				await dispatchAll(token, jobs);
			})().catch((error) => {
				// One clear error line per failed wake-up, then rethrow so
				// Cloudflare records the Cron event as failed, not successful.
				console.error(`scheduled run failed: ${error.message}`);
				throw error;
			}),
		);
	},
};
