// Tests for Printer.js. Run: node tests/test_printer.js
const fs = require("fs")
const path = require("path")
const assert = require("assert")

const src = fs.readFileSync(path.join(__dirname, "..", "Printer.js"), "utf8").replace(/^\.pragma library\s*/, "")
const exported = "return {" + [...src.matchAll(/^(?:function|var) (\w+)/gm)].map(m => m[1]).join(",") + "}"
const P = new Function(src + "\n" + exported)()

let passed = 0
function test(name, fn) {
  try {
    fn()
    passed++
  } catch (e) {
    console.error("FAIL " + name)
    throw e
  }
}

const DIR = "/home/someone/Pictures/Scanned"
const RLO = String.fromCharCode(0x202E)
const ZWSP = String.fromCharCode(0x200B)

// A report as the bridge prints it, for a printer that is on and idle.
function report(over) {
  return Object.assign({
    ok: true, queue: "Canon_TR4700_series", name: "Canon TR4700", model: "Canon TR4700 series",
    uri: "ipp://printer.local:631/ipp/print", online: true, state: "idle", reasons: [], message: "",
    accepting: true, paused: false,
    inks: [
      { name: "Color", level: 100, colors: ["#00FFFF", "#FF00FF", "#FFFF00"], low: -1 },
      { name: "Black", level: 90, colors: ["#000000"], low: -1 }
    ],
    media: ["na_letter_8.5x11in"], scanner: { state: "idle", adf: "empty" }, jobs: [],
    cupsRunning: true, scanDir: DIR, lastScan: { path: DIR + "/alien.jpg", name: "alien.jpg", at: 1794600000 }
  }, over || {})
}

function status(over) { return P.cleanStatus(report(over)) }

function job(over) {
  return Object.assign({ id: 12, name: "taxes.pdf", state: "pending", reasons: [], user: "someone", sheets: 0, created: 1 }, over || {})
}

// ------------------------------------------------------------------ text

test("plain drops markup, control and direction characters", () => {
  assert.strictEqual(P.plain("<b>ink</b> & paper"), "bink/b  paper")
  assert.strictEqual(P.plain("a\nb\tc" + RLO + "d" + ZWSP), "a bcd")
  assert.strictEqual(P.plain(null), "")
  assert.strictEqual(P.plain(undefined), "")
  assert.strictEqual(P.plain("x".repeat(500)).length, 200)
  assert.strictEqual(P.plain("abcdef", 3), "abc")
  assert.strictEqual(P.plain(42), "42")
})

test("visible keeps an ampersand but not the hidden characters", () => {
  assert.strictEqual(P.visible("R&D <draft>.pdf"), "R&D <draft>.pdf")
  assert.strictEqual(P.visible("in" + RLO + "voice.pdf"), "invoice.pdf")
})

test("noticeText can never start like an option", () => {
  assert.strictEqual(P.noticeText("--exec rm"), "exec rm")
  assert.strictEqual(P.noticeText("  - -u critical"), "u critical")
  assert.strictEqual(P.noticeText("Out of paper"), "Out of paper")
})

test("whole only takes integers in range", () => {
  assert.strictEqual(P.whole(5, 0, 10, -1), 5)
  assert.strictEqual(P.whole("7", 0, 10, -1), 7)
  assert.strictEqual(P.whole(5.5, 0, 10, -1), -1)
  assert.strictEqual(P.whole(11, 0, 10, -1), -1)
  assert.strictEqual(P.whole(NaN, 0, 10, -1), -1)
  assert.strictEqual(P.whole("x", 0, 10, -1), -1)
  assert.strictEqual(P.whole(Infinity, 0, 10, -1), -1)
})

// --------------------------------------------------------------- cleaning

test("cleanPath takes absolute, tidy paths only", () => {
  assert.strictEqual(P.cleanPath("/home/someone/a b.pdf"), "/home/someone/a b.pdf")
  assert.strictEqual(P.cleanPath("relative.pdf"), "")
  assert.strictEqual(P.cleanPath("/"), "")
  assert.strictEqual(P.cleanPath(""), "")
  assert.strictEqual(P.cleanPath(null), "")
  assert.strictEqual(P.cleanPath("/a/../etc/passwd"), "")
  assert.strictEqual(P.cleanPath("/a/.."), "")
  assert.strictEqual(P.cleanPath("/a//b"), "")
  assert.strictEqual(P.cleanPath("/a/" + RLO + "fdp.exe"), "")
  assert.strictEqual(P.cleanPath("/a/b\nc"), "")
  assert.strictEqual(P.cleanPath("/" + "a".repeat(400)), "")
})

test("cleanStatus passes a good report through", () => {
  const s = status()
  assert.strictEqual(s.ok, true)
  assert.strictEqual(s.queue, "Canon_TR4700_series")
  assert.strictEqual(s.name, "Canon TR4700")
  assert.strictEqual(s.uri, "ipp://printer.local:631/ipp/print")
  assert.strictEqual(s.online, true)
  assert.strictEqual(s.state, "idle")
  assert.deepStrictEqual(s.inks[0], { name: "Color", level: 100, colors: ["#00FFFF", "#FF00FF", "#FFFF00"] })
  assert.deepStrictEqual(s.media, ["na_letter_8.5x11in"])
  assert.deepStrictEqual(s.scanner, { state: "idle", adf: "empty" })
  assert.deepStrictEqual(s.lastScan, { path: DIR + "/alien.jpg", name: "alien.jpg", at: 1794600000 })
})

test("cleanStatus turns anything odd into a safe default", () => {
  const s = status({
    queue: "bad queue; rm", uri: "http://evil.example/", state: "exploding", name: "<img src=x>",
    reasons: ["media-jam-error", "BAD REASON", {}, "x".repeat(70)], online: "yes", paused: 1, accepting: 0,
    inks: [{ name: "", level: 5 }, { name: "Black", level: 250, colors: ["red", "#12345G", "#abcdef"] }, null],
    media: ["na_letter_8.5x11in", "<b> bold", "a/b"], scanner: { state: "Idle!", adf: "loaded" },
    jobs: [job({ id: 0 }), job({ id: 3, state: "weird", sheets: -4, name: "a<b>&c" + RLO }), "junk"],
    scanDir: "relative", lastScan: { path: DIR + "/alien.jpg", name: "alien.jpg", at: 5 }
  })
  assert.strictEqual(s.queue, "")
  assert.strictEqual(s.uri, "")
  assert.strictEqual(s.state, "")
  assert.strictEqual(s.name, "img src=x")
  assert.deepStrictEqual(s.reasons, ["media-jam-error"])
  assert.strictEqual(s.online, false)
  assert.strictEqual(s.paused, false)
  assert.strictEqual(s.accepting, true)
  assert.deepStrictEqual(s.inks, [{ name: "Black", level: -1, colors: ["#abcdef"] }])
  assert.deepStrictEqual(s.media, ["na_letter_8.5x11in"])
  assert.deepStrictEqual(s.scanner, { state: "", adf: "loaded" })
  assert.deepStrictEqual(s.jobs, [{ id: 3, name: "a<b>&c", state: "pending", user: "someone", sheets: 0 }])
  assert.strictEqual(s.scanDir, "")
  assert.strictEqual(s.lastScan, null)
})

test("cleanStatus bounds the lists", () => {
  const many = []
  for (let i = 1; i <= 60; i++) many.push(job({ id: i }))
  const inks = []
  for (let i = 0; i < 40; i++) inks.push({ name: "Ink " + i, level: 50 })
  const s = status({ jobs: many, inks: inks })
  assert.strictEqual(s.jobs.length, P.MAX_JOBS)
  assert.strictEqual(s.inks.length, P.MAX_INKS)
})

test("an empty or failed report is a blank status", () => {
  for (const bad of [null, undefined, "text", 5, [], { ok: false, queue: "Canon" }]) {
    const s = P.cleanStatus(bad)
    assert.strictEqual(s.ok, false)
    assert.strictEqual(s.queue, "")
    assert.strictEqual(s.online, false)
    assert.deepStrictEqual(s.jobs, [])
    assert.deepStrictEqual(s.inks, [])
    assert.strictEqual(s.cupsRunning, true)
  }
  assert.deepStrictEqual(P.empty(), P.cleanStatus(null))
})

test("the last scan must sit directly in the scan folder", () => {
  assert.strictEqual(status({ lastScan: { path: "/etc/passwd", name: "passwd", at: 1 } }).lastScan, null)
  assert.strictEqual(status({ lastScan: { path: DIR + "/sub/a.jpg", name: "sub/a.jpg", at: 1 } }).lastScan, null)
  assert.strictEqual(status({ lastScan: { path: DIR + "/.hidden.jpg", name: ".hidden.jpg", at: 1 } }).lastScan, null)
  assert.strictEqual(status({ lastScan: { path: DIR + "/a.jpg", name: "b.jpg", at: 1 } }).lastScan, null)
  assert.strictEqual(status({ lastScan: null }).lastScan, null)
  assert.strictEqual(status({ lastScan: { path: DIR + "/a.jpg", name: "a.jpg", at: "soon" } }).lastScan.at, 0)
})

// -------------------------------------------------------------- problems

test("problems reads the printer's reasons, errors first", () => {
  const found = P.problems(status({ reasons: ["marker-supply-low-warning", "media-empty-error"] }))
  assert.deepStrictEqual(found, [
    { key: "media-empty", text: "Out of paper", error: true },
    { key: "marker-supply-low", text: "Ink is low", error: false }
  ])
})

test("problems treats the low ones as warnings and skips reports", () => {
  assert.deepStrictEqual(P.problems(status({ reasons: ["marker-supply-low-error"] })),
    [{ key: "marker-supply-low", text: "Ink is low", error: false }])
  assert.deepStrictEqual(P.problems(status({ reasons: ["media-jam"] })),
    [{ key: "media-jam", text: "Paper jam", error: true }])
  assert.deepStrictEqual(P.problems(status({ reasons: ["none", "cups-ipp-conformance-failure-report"] })), [])
  assert.deepStrictEqual(P.problems(status({ reasons: ["connecting-to-device-error"] })),
    [{ key: "connecting-to-device", text: "Connecting", error: false }])
})

test("problems words an unknown reason and never repeats one", () => {
  assert.deepStrictEqual(P.problems(status({ reasons: ["fuser-over-temp-error"] })),
    [{ key: "fuser-over-temp", text: "Needs attention (fuser over temp)", error: true }])
  const twice = P.problems(status({ reasons: ["media-empty-error", "media-needed-error", "offline-error", "timed-out-error"] }))
  assert.deepStrictEqual(twice.map(p => p.text), ["Out of paper", "Not responding"])
})

test("problems adds the feeder jam and the queue's own state", () => {
  assert.strictEqual(P.problems(status({ scanner: { state: "stopped", adf: "jam" } }))[0].text, "Paper jam in the scanner feeder")
  assert.deepStrictEqual(P.problems(status({ paused: true })),
    [{ key: "queue-paused", text: "The print queue is paused", error: false }])
  assert.deepStrictEqual(P.problems(status({ accepting: false })),
    [{ key: "queue-rejecting", text: "The print queue is not taking jobs", error: false }])
  assert.deepStrictEqual(P.problems(P.empty()), [])
})

// ------------------------------------------------------------------- ink

test("inkRows marks low, empty and unknown", () => {
  const s = status({ inks: [{ name: "Color", level: 15 }, { name: "Black", level: 0 }, { name: "Photo", level: -1 }, { name: "Gray", level: 16 }] })
  const rows = P.inkRows(s, 15)
  assert.deepStrictEqual(rows.map(r => [r.name, r.text, r.known, r.low, r.empty]), [
    ["Color", "15%", true, true, false],
    ["Black", "0%", true, true, true],
    ["Photo", "?", false, false, false],
    ["Gray", "16%", true, false, false]
  ])
  assert.deepStrictEqual(P.lowInks(s, 15).map(r => r.name), ["Color", "Black"])
  assert.deepStrictEqual(P.lowInks(s, 20).map(r => r.name), ["Color", "Black", "Gray"])
  // A setting out of range falls back to the default.
  assert.deepStrictEqual(P.lowInks(s, 900).map(r => r.name), ["Color", "Black"])
  assert.deepStrictEqual(P.lowInks(s, "x").map(r => r.name), ["Color", "Black"])
})

test("inkLine is one line for the tooltip", () => {
  assert.strictEqual(P.inkLine(status()), "Color 100%" + P.DOT + "Black 90%")
  assert.strictEqual(P.inkLine(P.empty()), "")
})

// ----------------------------------------------------------------- paper

test("mediaName knows the common sizes", () => {
  assert.strictEqual(P.mediaName("na_letter_8.5x11in"), "Letter")
  assert.strictEqual(P.mediaName("iso_a4_210x297mm"), "A4")
  assert.strictEqual(P.mediaName("na_index-4x6_4x6in"), "4" + P.TIMES + "6 photo")
  assert.strictEqual(P.mediaName("custom_card_100x148mm"), "100" + P.TIMES + "148 mm")
  assert.strictEqual(P.mediaName("something_else"), "something else")
  assert.strictEqual(P.mediaName(""), "")
  assert.strictEqual(P.mediaName(null), "")
})

test("mediaLine lists each paper once", () => {
  assert.strictEqual(P.mediaLine(status()), "Letter paper loaded")
  assert.strictEqual(P.mediaLine(status({ media: ["na_letter_8.5x11in", "na_letter_8.5x11in", "iso_a4_210x297mm"] })), "Letter, A4 paper loaded")
  assert.strictEqual(P.mediaLine(status({ media: [] })), "")
})

// ------------------------------------------------------------------ jobs

test("jobRows words each job", () => {
  const rows = P.jobRows(status({ jobs: [
    job({ id: 1, state: "processing", sheets: 2 }), job({ id: 2, state: "held", name: "" }), job({ id: 3 }), job({ id: 4, state: "stopped" })
  ] }))
  assert.deepStrictEqual(rows.map(r => [r.id, r.title, r.stateText]), [
    [1, "taxes.pdf", "Printing" + P.DOT + "page 3"],
    [2, "Job 2", "Held"],
    [3, "taxes.pdf", "Waiting"],
    [4, "taxes.pdf", "Stopped"]
  ])
})

test("printing is true for a busy printer or a job in progress", () => {
  assert.strictEqual(P.printing(status()), false)
  assert.strictEqual(P.printing(status({ state: "processing" })), true)
  assert.strictEqual(P.printing(status({ jobs: [job({ state: "processing" })] })), true)
  assert.strictEqual(P.printing(status({ jobs: [job({ state: "held" })] })), false)
})

// ------------------------------------------------------------------ scan

test("validSource only knows the three sources", () => {
  assert.strictEqual(P.validSource("auto"), "auto")
  assert.strictEqual(P.validSource("glass"), "glass")
  assert.strictEqual(P.validSource("feeder"), "feeder")
  for (const bad of ["", "Glass", "glass; rm -rf", "--crop-file", null, undefined, 3, ["glass"].concat(["x"])])
    assert.strictEqual(P.validSource(bad), "", String(bad))
})

test("feederText follows the feeder", () => {
  assert.strictEqual(P.feederText(status({ scanner: { state: "idle", adf: "loaded" } })), "Paper is in the feeder")
  assert.strictEqual(P.feederText(status({ scanner: { state: "idle", adf: "jam" } })), "The feeder is jammed")
  assert.strictEqual(P.feederText(status()), "Feeder is empty, so Scan uses the glass")
  assert.strictEqual(P.feederText(status({ scanner: null })), "")
  assert.strictEqual(P.feederText(status({ scanner: { state: "idle", adf: "" } })), "")
})

test("scanTitle says where the page comes from", () => {
  assert.strictEqual(P.scanTitle("glass", status()), "Scanning the glass" + P.ELLIPSIS)
  assert.strictEqual(P.scanTitle("feeder", status()), "Scanning the feeder" + P.ELLIPSIS)
  assert.strictEqual(P.scanTitle("auto", status()), "Scanning the glass" + P.ELLIPSIS)
  assert.strictEqual(P.scanTitle("auto", status({ scanner: { state: "idle", adf: "loaded" } })), "Scanning the feeder" + P.ELLIPSIS)
})

test("scanResult reads the script's title line and paths", () => {
  const one = P.scanResult("Scan saved: a.jpg in Pictures/Scanned\n" + DIR + "/a.jpg\n", 0, DIR)
  assert.deepStrictEqual(one, { ok: true, message: "Scan saved: a.jpg in Pictures/Scanned", paths: [DIR + "/a.jpg"], pages: 1 })
  const three = P.scanResult("3 pages scanned: Saved in Pictures/Scanned\n" + [1, 2, 3].map(n => DIR + "/s-p" + n + ".jpg").join("\n"), 0, DIR)
  assert.strictEqual(three.ok, true)
  assert.strictEqual(three.pages, 3)
})

test("scanResult keeps the script's own failure message", () => {
  const jam = P.scanResult("Scanner jammed: Open the feeder cover\n", 1, DIR)
  assert.strictEqual(jam.ok, false)
  assert.strictEqual(jam.message, "Scanner jammed: Open the feeder cover")
  assert.deepStrictEqual(P.scanResult("", 1, DIR), { ok: false, message: "The scan did not finish", paths: [], pages: 0 })
  assert.deepStrictEqual(P.scanResult(null, 143, DIR), { ok: false, message: "The scan did not finish", paths: [], pages: 0 })
})

test("scanResult ignores paths outside the scan folder", () => {
  const out = P.scanResult("Scan saved: x\n/etc/passwd\n" + DIR + "/sub/a.jpg\n" + DIR + "/../b.jpg\nnot a path\n", 0, DIR)
  assert.strictEqual(out.ok, false)
  assert.strictEqual(out.message, "The scan did not finish")
  assert.deepStrictEqual(out.paths, [])
  assert.strictEqual(P.scanResult("Scan saved: x\n" + DIR + "/a.jpg", 0, "").ok, false)
  // Markup in the title line is dropped before the panel shows it.
  assert.strictEqual(P.scanResult("Scan failed: <b>no</b>\n", 1, DIR).message, "Scan failed: bno/b")
})

test("scanResult caps how many pages it will take", () => {
  const lines = ["Many pages: saved"]
  for (let i = 0; i < 300; i++) lines.push(DIR + "/p" + i + ".jpg")
  assert.ok(P.scanResult(lines.join("\n"), 0, DIR).pages <= 100)
})

test("pickedPath takes the chooser's first line", () => {
  assert.strictEqual(P.pickedPath("/home/someone/Documents/form.pdf\n"), "/home/someone/Documents/form.pdf")
  assert.strictEqual(P.pickedPath("/a/b.pdf\n/c/d.pdf\n"), "/a/b.pdf")
  assert.strictEqual(P.pickedPath(""), "")
  assert.strictEqual(P.pickedPath("\n"), "")
  assert.strictEqual(P.pickedPath("form.pdf\n"), "")
  assert.strictEqual(P.pickedPath("/a/../b.pdf\n"), "")
})

test("fileUrl escapes what a file name can hold", () => {
  assert.strictEqual(P.fileUrl(DIR + "/a b#1?.jpg"), "file://" + DIR + "/a%20b%231%3F.jpg")
  assert.strictEqual(P.fileUrl("relative"), "")
  assert.strictEqual(P.fileUrl(""), "")
})

test("ago rounds to something readable", () => {
  const now = 1794600000 * 1000
  assert.strictEqual(P.ago(1794600000 - 30, now), "just now")
  assert.strictEqual(P.ago(1794600000 - 1200, now), "20 min ago")
  assert.strictEqual(P.ago(1794600000 - 7200, now), "2 h ago")
  assert.strictEqual(P.ago(1794600000 - 3 * 86400, now), "3 d ago")
  assert.strictEqual(P.ago(1794600000 + 500, now), "just now")
  assert.strictEqual(P.ago(0, now), "")
})

// -------------------------------------------------------------- headline

test("headline walks from not ready to ready", () => {
  const idle = { running: false, source: "" }
  assert.strictEqual(P.headline(P.empty(), idle, false, 15).tone, "wait")
  assert.strictEqual(P.headline(status({ cupsRunning: false }), idle, true, 15).tone, "none")
  assert.strictEqual(P.headline(status({ cupsRunning: false }), idle, true, 15).title, "Printing is switched off")
  assert.strictEqual(P.headline(status({ queue: "" }), idle, true, 15).title, "No printer set up")
  const off = P.headline(status({ online: false }), idle, true, 15)
  assert.deepStrictEqual(off, { title: "Offline", meta: "Canon TR4700 is not answering. Is it switched on?", tone: "offline" })
  assert.deepStrictEqual(P.headline(status(), idle, true, 15),
    { title: "Ready", meta: "Canon TR4700" + P.DOT + "Letter paper loaded", tone: "idle" })
  assert.strictEqual(P.headline(status({ media: [] }), idle, true, 15).meta, "Canon TR4700")
})

test("headline puts scanning first, then errors, printing, warnings", () => {
  const idle = { running: false, source: "" }
  const scanning = P.headline(status({ reasons: ["media-jam-error"] }), { running: true, source: "glass" }, true, 15)
  assert.deepStrictEqual(scanning, { title: "Scanning the glass" + P.ELLIPSIS, meta: "Canon TR4700", tone: "scan" })
  const busy = { state: "processing", jobs: [job({ state: "processing", name: "taxes.pdf" })] }
  assert.strictEqual(P.headline(status(Object.assign({ reasons: ["media-empty-error"] }, busy)), idle, true, 15).tone, "error")
  const printing = P.headline(status(Object.assign({ reasons: ["marker-supply-low-warning"] }, busy)), idle, true, 15)
  assert.deepStrictEqual(printing, { title: "Printing" + P.ELLIPSIS, meta: "taxes.pdf", tone: "print" })
  assert.deepStrictEqual(P.headline(status({ reasons: ["marker-supply-low-warning"] }), idle, true, 15).title, "Ink is low")
  assert.strictEqual(P.headline(status({ reasons: ["marker-supply-low-warning"] }), idle, true, 15).tone, "warn")
})

test("headline reports low ink and waiting jobs", () => {
  const idle = { running: false, source: "" }
  const low = P.headline(status({ inks: [{ name: "Black", level: 9 }] }), idle, true, 15)
  assert.strictEqual(low.title, "Black ink is low")
  assert.strictEqual(low.tone, "warn")
  assert.strictEqual(P.headline(status({ inks: [{ name: "Black", level: 0 }] }), idle, true, 15).title, "Black ink is empty")
  assert.strictEqual(P.headline(status({ inks: [{ name: "Black", level: 9 }] }), idle, true, 5).title, "Ready")
  assert.strictEqual(P.headline(status({ jobs: [job({ state: "held" })] }), idle, true, 15).title, "1 job waiting")
  assert.strictEqual(P.headline(status({ jobs: [job({ id: 1 }), job({ id: 2 })] }), idle, true, 15).title, "2 jobs waiting")
  // A printer that reports itself busy with no job of ours still reads as printing.
  assert.strictEqual(P.headline(status({ state: "processing" }), idle, true, 15).meta, "Canon TR4700" + P.DOT + "Letter paper loaded")
})

test("look turns the headline into the bar icon", () => {
  const idle = { running: false, source: "" }
  const ready = P.look(status(), idle, true, 15)
  assert.deepStrictEqual(ready, {
    glyph: P.GLYPH.printer, active: false, urgent: false, warn: false, dimmed: false, count: 0,
    tooltip: "Ready\nCanon TR4700" + P.DOT + "Letter paper loaded\nColor 100%" + P.DOT + "Black 90%"
  })
  const jam = P.look(status({ reasons: ["media-jam-error"] }), idle, true, 15)
  assert.strictEqual(jam.glyph, P.GLYPH.alert)
  assert.strictEqual(jam.urgent, true)
  const low = P.look(status({ reasons: ["marker-supply-low-warning"] }), idle, true, 15)
  assert.strictEqual(low.glyph, P.GLYPH.alert)
  assert.strictEqual(low.warn, true)
  assert.strictEqual(low.urgent, false)
  const scan = P.look(status(), { running: true, source: "feeder" }, true, 15)
  assert.strictEqual(scan.glyph, P.GLYPH.scanner)
  assert.strictEqual(scan.active, true)
  const print = P.look(status({ state: "processing", jobs: [job({ state: "processing" }), job({ id: 13 })] }), idle, true, 15)
  assert.strictEqual(print.active, true)
  assert.strictEqual(print.count, 2)
  assert.strictEqual(P.look(status({ online: false }), idle, true, 15).dimmed, true)
  assert.strictEqual(P.look(P.empty(), idle, false, 15).dimmed, true)
  assert.strictEqual(P.look(P.empty(), idle, false, 15).tooltip, "Looking for the printer" + P.ELLIPSIS)
})

test("the tooltip carries no markup from the printer", () => {
  const tip = P.look(status({ name: "<img src=x onerror=1>", jobs: [job({ state: "processing", name: "<b>x</b>&amp;" })], state: "processing" }),
    { running: false, source: "" }, true, 15).tooltip
  assert.ok(!/[<>&]/.test(tip), tip)
})

test("the glyphs are single private-use characters", () => {
  for (const key of Object.keys(P.GLYPH)) {
    const points = Array.from(P.GLYPH[key])
    assert.strictEqual(points.length, 1, key)
    assert.ok(points[0].codePointAt(0) >= 0xF0000, key)
  }
})

// ---------------------------------------------------------------- alerts

test("alerts says nothing on the first report", () => {
  const first = P.alerts({}, status({ reasons: ["media-jam-error"], inks: [{ name: "Black", level: 3 }] }), 15, false)
  assert.deepStrictEqual(first.list, [])
  assert.deepStrictEqual(first.seen, { "ink:Black": true, "problem:media-jam": true })
})

test("alerts announces a thing once, and again after it came back", () => {
  let seen = P.alerts({}, status(), 15, false).seen
  const jam = status({ reasons: ["media-jam-error"] })
  let r = P.alerts(seen, jam, 15, true)
  assert.deepStrictEqual(r.list, [{ key: "problem:media-jam", urgency: "critical", title: "Paper jam", body: "Canon TR4700" }])
  seen = r.seen
  r = P.alerts(seen, jam, 15, true)
  assert.deepStrictEqual(r.list, [])
  seen = P.alerts(r.seen, status(), 15, true).seen
  assert.deepStrictEqual(seen, {})
  assert.strictEqual(P.alerts(seen, jam, 15, true).list.length, 1)
})

test("alerts words low and empty ink, and leaves warnings alone", () => {
  const r = P.alerts({}, status({ inks: [{ name: "Color", level: 10 }, { name: "Black", level: 0 }], reasons: ["marker-supply-low-warning"] }), 15, true)
  assert.deepStrictEqual(r.list, [
    { key: "ink:Color", urgency: "normal", title: "Color ink is low", body: "Canon TR4700" + P.DOT + "10% left" },
    { key: "ink:Black", urgency: "critical", title: "Black ink is empty", body: "Canon TR4700" + P.DOT + "0% left" }
  ])
})

test("alerts keeps what it knows while the printer is off", () => {
  const seen = { "ink:Black": true }
  const r = P.alerts(seen, status({ online: false, inks: [{ name: "Black", level: 3 }] }), 15, true)
  assert.deepStrictEqual(r.list, [])
  assert.strictEqual(r.seen, seen)
  assert.deepStrictEqual(P.alerts(undefined, P.empty(), 15, true), { seen: {}, list: [] })
})

// ------------------------------------------------------------- plumbing

test("watchers are a set of open panels", () => {
  let w = P.withWatcher({}, "DP-1", true)
  w = P.withWatcher(w, "DP-2", true)
  assert.deepStrictEqual(w, { "DP-1": true, "DP-2": true })
  assert.strictEqual(P.anyWatcher(w), true)
  w = P.withWatcher(w, "DP-1", false)
  w = P.withWatcher(w, "DP-2", false)
  assert.deepStrictEqual(w, {})
  assert.strictEqual(P.anyWatcher(w), false)
})

test("pollInterval is quick only when someone is looking or it prints", () => {
  assert.strictEqual(P.pollInterval(P.empty(), false, false), 3000)
  assert.strictEqual(P.pollInterval(status(), true, true), 4000)
  assert.strictEqual(P.pollInterval(status({ jobs: [job()] }), false, true), 4000)
  assert.strictEqual(P.pollInterval(status({ state: "processing" }), false, true), 4000)
  assert.strictEqual(P.pollInterval(status({ online: false }), false, true), 60000)
  assert.strictEqual(P.pollInterval(status(), false, true), 45000)
})

test("ipcStatus is a small, plain summary", () => {
  const out = P.ipcStatus(status({ jobs: [job({ state: "held", name: "" })], inks: [{ name: "Black", level: -1 }, { name: "Color", level: 8 }] }),
    { running: false, source: "" }, true, 15)
  assert.deepStrictEqual(out, {
    ready: true, printer: "Canon TR4700", online: true, state: "warn", headline: "Color ink is low", problems: [],
    inks: [{ name: "Black", level: null, low: false }, { name: "Color", level: 8, low: true }],
    paper: ["Letter"], feeder: "empty", jobs: [{ id: 12, name: "Job 12", state: "held" }],
    scanning: false, lastScan: DIR + "/alien.jpg"
  })
  const blank = P.ipcStatus(P.empty(), null, false, 15)
  assert.strictEqual(blank.ready, false)
  assert.strictEqual(blank.feeder, null)
  assert.strictEqual(blank.lastScan, null)
  JSON.stringify(out)
})

test("the print button offers what the bridge will take", () => {
  const bridge = fs.readFileSync(path.join(__dirname, "..", "bridge", "printer.py"), "utf8")
  const match = /PRINT_SUFFIXES = \(([^)]*)\)/.exec(bridge)
  const suffixes = match[1].split(",").map(s => s.trim().replace(/^"\.|"$/g, "")).filter(Boolean)
  assert.deepStrictEqual(P.PRINT_EXTENSIONS.split(" ").sort(), suffixes.sort())
})

console.log(passed + " tests passed")
