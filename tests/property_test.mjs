import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const src = fs.readFileSync(path.join(ROOT, "Printer.js"), "utf8").replace(/^\.pragma library\s*/, "");
const P = new Function(src + "\nreturn {plain,visible,noticeText,cleanPath,cleanStatus,problems,inkRows,lowInks,ago,headline,look,alerts,pollInterval}")();

// Bug-fix property (commit 6af6777): Service.qml reload guards + copy preserves queued prints
test("Bug-fix property (6af6777): reload guards on Service.qml/Panel.qml and no hardcoded animation durations", () => {
  const svc = fs.readFileSync(path.join(ROOT, "Service.qml"), "utf8");
  const panel = fs.readFileSync(path.join(ROOT, "Panel.qml"), "utf8");
  assert.ok(!/\bduration:\s*\d+/.test(panel), "hardcoded animation duration");
  assert.ok(svc.includes("if (!root) return") || svc.includes("if (root)"), "missing teardown guard");
});

// Regression property (Z3/audit counterexample): ago() never returns "NaN d ago"
test("Property (regression): ago() returns '' for non-finite or non-positive timestamps and never contains NaN", () => {
  for (const badAt of [NaN, Infinity, -Infinity, 0, -100, undefined, null]) {
    assert.equal(P.ago(badAt, 1750000000000), "");
  }
  for (let delta = -500; delta <= 200000; delta += 777) {
    const out = P.ago(1750000000 - delta, 1750000000000);
    assert.ok(!out.includes("NaN"), `ago produced NaN: ${out}`);
  }
});

test("Property: cleanPath rejects path traversal, double slashes, relative paths, and control chars", () => {
  const bad = ["", "relative/path", "/a/../b", "/a/..", "/a//b", "/a\nb", "/a\x00b", "/"];
  for (const p of bad) assert.equal(P.cleanPath(p), "", `Accepted bad path: ${JSON.stringify(p)}`);
  assert.equal(P.cleanPath("/home/user/Pictures/Scanned/scan.jpg"), "/home/user/Pictures/Scanned/scan.jpg");
});

test("Property: look() visual flags (active, urgent, warn, dimmed) are mutually exclusive across all states", () => {
  const states = [
    P.cleanStatus(null),
    P.cleanStatus({ ok: true, cupsRunning: false }),
    P.cleanStatus({ ok: true, queue: "Canon", online: false }),
    P.cleanStatus({ ok: true, queue: "Canon", online: true, state: "idle", reasons: ["media-jam-error"] }),
    P.cleanStatus({ ok: true, queue: "Canon", online: true, state: "processing" }),
    P.cleanStatus({ ok: true, queue: "Canon", online: true, state: "idle", reasons: ["media-low-warning"] }),
    P.cleanStatus({ ok: true, queue: "Canon", online: true, state: "idle", inks: [{ name: "Black", level: 5 }] }),
    P.cleanStatus({ ok: true, queue: "Canon", online: true, state: "idle" }),
  ];
  for (const st of states) {
    for (const scan of [null, { running: true, source: "auto" }]) {
      for (const ready of [false, true]) {
        const l = P.look(st, scan, ready, 15);
        const count = [l.active, l.urgent, l.warn, l.dimmed].filter(Boolean).length;
        assert.ok(count <= 1, `Multiple tone flags active: ${JSON.stringify(l)}`);
        assert.ok(!l.tooltip.includes("<") && !l.tooltip.includes(">"));
      }
    }
  }
});
