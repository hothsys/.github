// Shared screenshot capture core for the hothsys apps.
//
// Extracted from the sweepr and cinefetch capture scripts (issue #408). It
// owns everything that was duplicated per repo:
//
//   - the fixed Chromium context (1280x800, scale 1, en-US, UTC, no service
//     workers, animations frozen),
//   - the PNG decoder and pixel-diff comparison (SHA-256 first, then a small
//     drift budget with per-channel tolerance),
//   - the --write / --check command line and its output format.
//
// A repo keeps a thin driver (tests/capture.js) that supplies its scenes and
// hooks, then calls runCli. The driver resolves this file through the
// HOTHSYS_CAPTURE_CORE environment variable; the shared reusable workflow
// checks out hothsys/.github at the caller-pinned ref and sets it, and a
// local run falls back to a sibling checkout (../.github).
//
// Versioning: callers pin the reusable workflow like any other shared
// workflow in this repo (@v2 or a SHA), and the workflow reads the core from
// the same pinned ref via its core-ref input. Changes here ride the same tag
// as the reusables.
//
// This file takes the Playwright chromium object from its caller (the repo's
// driver requires @playwright/test itself), so the core never resolves npm
// modules from its own location in a shared checkout.
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");

const sha256 = (buf) => crypto.createHash("sha256").update(buf).digest("hex");

// Committed images normally match byte for byte. Native form controls show a
// few antialiased edge pixels that wobble run to run on the same machine, so
// the check allows a small pixel budget after an exact match fails. The
// budget stays far below any real UI change.
const MAX_DIFF_PIXELS = 64;
// Compositor rounding shifts some edge pixels by a few levels per channel on
// the same machine (observed up to 5 of 255). A pixel only counts as
// different when a channel moves more than this, which no real UI change
// stays under.
const CHANNEL_TOLERANCE = 8;

function decodePng(buf) {
  if (buf.readUInt32BE(0) !== 0x89504e47) throw new Error("not a PNG");
  let pos = 8;
  let width, height, colorType;
  const idat = [];
  while (pos < buf.length) {
    const len = buf.readUInt32BE(pos);
    const type = buf.toString("ascii", pos + 4, pos + 8);
    if (type === "IHDR") {
      width = buf.readUInt32BE(pos + 8);
      height = buf.readUInt32BE(pos + 12);
      colorType = buf[pos + 17];
    } else if (type === "IDAT") {
      idat.push(buf.subarray(pos + 8, pos + 8 + len));
    }
    pos += 12 + len;
  }
  const bpp = colorType === 6 ? 4 : colorType === 2 ? 3 : null;
  if (!bpp) throw new Error(`unsupported PNG color type ${colorType}`);
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = width * bpp;
  const pixels = Buffer.alloc(height * stride);
  let src = 0;
  for (let y = 0; y < height; y++) {
    const filter = raw[src++];
    const rowOff = y * stride;
    for (let x = 0; x < stride; x++) {
      const v = raw[src++];
      const a = x >= bpp ? pixels[rowOff + x - bpp] : 0;
      const b = y > 0 ? pixels[rowOff + x - stride] : 0;
      const c = x >= bpp && y > 0 ? pixels[rowOff + x - stride - bpp] : 0;
      let out;
      if (filter === 0) out = v;
      else if (filter === 1) out = v + a;
      else if (filter === 2) out = v + b;
      else if (filter === 3) out = v + ((a + b) >> 1);
      else {
        const p = a + b - c;
        const pa = Math.abs(p - a),
          pb = Math.abs(p - b),
          pc = Math.abs(p - c);
        out = v + (pa <= pb && pa <= pc ? a : pb <= pc ? b : c);
      }
      pixels[rowOff + x] = out & 255;
    }
  }
  return { width, height, bpp, pixels };
}

function diffPixelCount(aBuf, bBuf) {
  const a = decodePng(aBuf);
  const b = decodePng(bBuf);
  if (a.width !== b.width || a.height !== b.height || a.bpp !== b.bpp) return Infinity;
  let diff = 0;
  for (let i = 0; i < a.pixels.length; i += a.bpp) {
    if (
      Math.abs(a.pixels[i] - b.pixels[i]) > CHANNEL_TOLERANCE ||
      Math.abs(a.pixels[i + 1] - b.pixels[i + 1]) > CHANNEL_TOLERANCE ||
      Math.abs(a.pixels[i + 2] - b.pixels[i + 2]) > CHANNEL_TOLERANCE
    ) {
      diff++;
      if (diff > MAX_DIFF_PIXELS) return diff;
    }
  }
  return diff;
}

// Runs one capture pass over the scenes and returns one result per scene.
// hooks:
//   chromium          the Playwright chromium object, required by the driver
//   scenes            [{ name, alt, prepare(page) }], each navigating fresh
//   startServer()     resolves to the server handle, started before launch
//   stopServer(s)     stops it, always called
//   configureContext  (context) => Promise, e.g. font routing
//   settle            (page) => Promise, per scene after prepare, e.g. the
//                     font check; the core waits 300ms afterwards
async function captureAll(outDir, hooks) {
  fs.mkdirSync(outDir, { recursive: true });
  const server = await hooks.startServer();
  let browser;
  try {
    browser = await hooks.chromium.launch();
    const context = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      deviceScaleFactor: 1,
      locale: "en-US",
      timezoneId: "UTC",
      reducedMotion: "reduce",
      serviceWorkers: "block",
    });
    if (hooks.configureContext) await hooks.configureContext(context);
    // Freeze transitions and animations so captures never catch a mid-flight frame.
    await context.addInitScript(() => {
      const freeze = () => {
        const style = document.createElement("style");
        style.textContent =
          "*, *::before, *::after { transition: none !important; animation: none !important; }";
        (document.head || document.documentElement).appendChild(style);
      };
      if (document.head) freeze();
      else document.addEventListener("DOMContentLoaded", freeze, { once: true });
    });
    const page = await context.newPage();
    const results = [];
    for (const scene of hooks.scenes) {
      await scene.prepare(page);
      // Let fonts and any post-render paint settle so captures do not wobble.
      if (hooks.settle) await hooks.settle(page);
      await page.waitForTimeout(300);
      const file = path.join(outDir, `${scene.name}.png`);
      await page.screenshot({ path: file });
      results.push({ name: scene.name, file, hash: sha256(fs.readFileSync(file)) });
    }
    return results;
  } finally {
    if (browser) await browser.close();
    hooks.stopServer(server);
  }
}

// Implements the shared command line:
//   node capture.js --write [dir]   capture scenes into dir (default docs/images)
//   node capture.js --check         re-capture to a temp dir and compare
//                                   against the committed images
// --check never writes into docs/images: committed screenshots only change
// when a human copies freshly captured files in, and CI fails on drift.
// opts: { appName, repoRoot, hooks, updateHint } - updateHint is the command a
// human runs to re-capture, e.g. "npm run screenshots".
async function runCli(opts) {
  const { appName, repoRoot, hooks, updateHint } = opts;
  const images = path.join(repoRoot, "docs", "images");
  const args = process.argv.slice(2);
  const mode = args[0];
  if (mode === "--write") {
    const outDir = args[1] ? path.resolve(args[1]) : images;
    const results = await captureAll(outDir, hooks);
    for (const r of results)
      console.log(`wrote ${path.relative(repoRoot, r.file)}  sha256:${r.hash}`);
    return;
  }
  if (mode === "--check") {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), `${appName}-shots-`));
    const results = await captureAll(tmp, hooks);
    let failed = false;
    for (const r of results) {
      const committed = path.join(images, `${r.name}.png`);
      if (!fs.existsSync(committed)) {
        console.error(`MISSING  ${r.name}.png is not committed in docs/images/`);
        failed = true;
        continue;
      }
      const committedHash = sha256(fs.readFileSync(committed));
      if (committedHash === r.hash) {
        console.log(`OK       ${r.name}.png  sha256:${r.hash}`);
        continue;
      }
      const diff = diffPixelCount(fs.readFileSync(committed), fs.readFileSync(r.file));
      if (diff <= MAX_DIFF_PIXELS) {
        console.log(
          `OK       ${r.name}.png  ${diff} edge pixel(s) differ, within the ${MAX_DIFF_PIXELS}px budget`,
        );
      } else {
        console.error(
          `DRIFT    ${r.name}.png  ${diff} pixels differ (budget ${MAX_DIFF_PIXELS})  committed sha256:${committedHash}  fresh sha256:${r.hash}`,
        );
        console.error(
          `         Re-capture with: ${updateHint} (and review the diff before committing).`,
        );
        failed = true;
      }
    }
    if (failed) process.exitCode = 1;
    return;
  }
  console.error("usage: node capture.js --write [dir] | --check");
  process.exitCode = 2;
}

module.exports = {
  sha256,
  decodePng,
  diffPixelCount,
  MAX_DIFF_PIXELS,
  CHANNEL_TOLERANCE,
  captureAll,
  runCli,
};
