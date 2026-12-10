// Unit tests for the shared screenshot capture core: the PNG decoder, the
// pixel diff and the hash. The browser-driving half (captureAll, runCli) is
// exercised by each adopting repo's own e2e check.
const test = require("node:test");
const assert = require("node:assert/strict");
const zlib = require("node:zlib");
const core = require("../../.github/scripts/screenshots/capture-core.js");

// Minimal PNG writer for fixtures. The decoder does not verify CRCs, so the
// chunks carry zero CRC bytes.
function encodePng(width, height, bpp, rows, filters) {
  const colorType = bpp === 4 ? 6 : 2;
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = colorType;
  const stride = width * bpp;
  const raw = Buffer.alloc(height * (stride + 1));
  for (let y = 0; y < height; y++) {
    raw[y * (stride + 1)] = filters ? filters[y] : 0;
    Buffer.from(rows[y]).copy(raw, y * (stride + 1) + 1);
  }
  const chunk = (type, data) =>
    Buffer.concat([
      Buffer.from([0, 0, 0, data.length]),
      Buffer.from(type, "ascii"),
      data,
      Buffer.alloc(4),
    ]);
  chunk("IHDR", ihdr); // length prefix written below
  const len = Buffer.alloc(4);
  const fix = (type, data) => {
    len.writeUInt32BE(data.length);
    return Buffer.concat([len, Buffer.from(type, "ascii"), data, Buffer.alloc(4)]);
  };
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    fix("IHDR", ihdr),
    fix("IDAT", zlib.deflateSync(raw)),
    fix("IEND", Buffer.alloc(0)),
  ]);
}

test("decodePng round-trips a filter-0 RGBA image", () => {
  const rows = [
    [10, 20, 30, 255, 40, 50, 60, 255],
    [70, 80, 90, 128, 100, 110, 120, 0],
  ];
  const png = encodePng(2, 2, 4, rows);
  const img = core.decodePng(png);
  assert.equal(img.width, 2);
  assert.equal(img.height, 2);
  assert.equal(img.bpp, 4);
  assert.deepEqual([...img.pixels], [...rows[0], ...rows[1]]);
});

test("decodePng applies the up filter (2) to later rows", () => {
  // Row 1 stored as filter 2: each byte is (actual - row0) mod 256.
  const row0 = [100, 100, 100, 255];
  const actual1 = [120, 90, 100, 255];
  const stored1 = actual1.map((v, i) => (v - row0[i]) & 255);
  const png = encodePng(1, 2, 4, [row0, stored1], [0, 2]);
  const img = core.decodePng(png);
  assert.deepEqual([...img.pixels], [...row0, ...actual1]);
});

test("decodePng applies the sub filter (1)", () => {
  // Filter 1: each byte after the first pixel is (actual - left) mod 256.
  const actual = [50, 60, 70, 255, 80, 90, 100, 255];
  const stored = [...actual];
  for (let x = 4; x < 8; x++) stored[x] = (actual[x] - actual[x - 4]) & 255;
  const png = encodePng(2, 1, 4, [stored], [1]);
  const img = core.decodePng(png);
  assert.deepEqual([...img.pixels], actual);
});

test("decodePng rejects a non-PNG and an unsupported color type", () => {
  assert.throws(() => core.decodePng(Buffer.from("not a png at all")), /not a PNG/);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(1, 0);
  ihdr.writeUInt32BE(1, 4);
  ihdr[8] = 8;
  ihdr[9] = 3; // palette, unsupported
  const len = Buffer.alloc(4);
  const fix = (type, data) => {
    len.writeUInt32BE(data.length);
    return Buffer.concat([len, Buffer.from(type, "ascii"), data, Buffer.alloc(4)]);
  };
  const png = Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    fix("IHDR", ihdr),
    fix("IDAT", zlib.deflateSync(Buffer.alloc(5))),
    fix("IEND", Buffer.alloc(0)),
  ]);
  assert.throws(() => core.decodePng(png), /unsupported PNG color type/);
});

test("diffPixelCount: identical, tolerated, counted and dimension mismatch", () => {
  const a = encodePng(2, 1, 4, [[10, 20, 30, 255, 40, 50, 60, 255]]);
  assert.equal(core.diffPixelCount(a, a), 0);
  // One pixel moves 5 per channel: under the tolerance, not counted.
  const b = encodePng(2, 1, 4, [[15, 25, 35, 255, 40, 50, 60, 255]]);
  assert.equal(core.diffPixelCount(a, b), 0);
  // One pixel moves 40 per channel: counted.
  const c = encodePng(2, 1, 4, [[50, 60, 70, 255, 40, 50, 60, 255]]);
  assert.equal(core.diffPixelCount(a, c), 1);
  const d = encodePng(3, 1, 4, [[10, 20, 30, 255, 40, 50, 60, 255, 70, 80, 90, 255]]);
  assert.equal(core.diffPixelCount(a, d), Infinity);
});

test("diffPixelCount early-exits past the budget", () => {
  const w = core.MAX_DIFF_PIXELS + 5;
  const zero = encodePng(w, 1, 4, [Array(w * 4).fill(0)]);
  const far = encodePng(w, 1, 4, [Array(w * 4).fill(200)]);
  assert.equal(core.diffPixelCount(zero, far), core.MAX_DIFF_PIXELS + 1);
});

test("sha256 hashes bytes", () => {
  assert.equal(
    core.sha256(Buffer.from("abc")),
    "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
  );
});
