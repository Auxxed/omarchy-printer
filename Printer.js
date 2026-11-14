.pragma library

// Decisions and wording for the Printer widget, kept out of the QML so node
// can test them (tests/test_printer.js).

var LOW_INK = 15
var MAX_JOBS = 20
var MAX_INKS = 12
var SOURCES = ["auto", "glass", "feeder"]
// What the print button offers in the file chooser; the bridge checks again.
var PRINT_EXTENSIONS = "pdf jpg jpeg png gif txt"

function cp(n) { return String.fromCodePoint(n) }

// Material Design glyphs from the Nerd Font, built from code points so this
// file holds no private-use characters.
var GLYPH = {
  printer: cp(0xF042A),
  alert: cp(0xF042B),
  scanner: cp(0xF06AB),
  folder: cp(0xF0770),
  close: cp(0xF0156),
  refresh: cp(0xF0450),
  open: cp(0xF03CC),
  copy: cp(0xF018F),
  image: cp(0xF02E9)
}

var ELLIPSIS = cp(0x2026)
var DOT = " " + cp(0xB7) + " "
var TIMES = cp(0xD7)

// ------------------------------------------------------------------ text

// Markup characters, control characters and the invisible direction and
// joiner characters. Built from code points for the same reason as above.
function stripper(extra) {
  function r(a, b) { return String.fromCharCode(a) + "-" + String.fromCharCode(b) }
  return new RegExp("[" + extra + r(0, 9) + r(11, 31) + r(127, 159) + String.fromCharCode(0x061C) +
    r(0x200B, 0x200F) + r(0x202A, 0x202E) + r(0x2060, 0x2069) + String.fromCharCode(0xFEFF) + "]", "g")
}
var STRIP = stripper("<>&")
// For file names, which are only ever drawn as plain text: "&" may stay.
var STRIP_HIDDEN = stripper("")

// Plain, single-line, capped. Everything the shell draws for us (tooltip,
// hero title, notifications) and everything from the printer goes through here.
function plain(value, limit) {
  var s = String(value === undefined || value === null ? "" : value)
  return s.replace(STRIP, "").replace(/\n/g, " ").slice(0, limit || 200)
}

// One line for a notification: never something the notifier reads as an option.
function noticeText(value, limit) {
  return plain(value, limit || 200).replace(/^[\s-]+/, "")
}

function visible(value, limit) {
  var s = String(value === undefined || value === null ? "" : value)
  return s.replace(STRIP_HIDDEN, "").replace(/\n/g, " ").slice(0, limit || 200)
}

function whole(value, lo, hi, fallback) {
  var n = Number(value)
  if (!isFinite(n) || Math.floor(n) !== n || n < lo || n > hi) return fallback
  return n
}

// --------------------------------------------------------------- cleaning

function cleanPath(value) {
  var s = String(value || "")
  if (s.length < 2 || s.length > 400 || s.charAt(0) !== "/") return ""
  if (s !== visible(s, 400) || s.indexOf("/../") >= 0 || /\/\.\.$/.test(s) || s.indexOf("//") >= 0) return ""
  return s
}

function cleanList(value, max, pattern, limit) {
  var out = []
  if (!value || typeof value.length !== "number") return out
  for (var i = 0; i < value.length && out.length < max; i++) {
    // One past the limit, so an over-long value is dropped, not trimmed to fit.
    var s = plain(value[i], limit + 1)
    if (s !== "" && s.length <= limit && (!pattern || pattern.test(s))) out.push(s)
  }
  return out
}

function cleanScan(value, scanDir) {
  if (!value || typeof value !== "object" || scanDir === "") return null
  var name = visible(value.name, 200)
  var path = cleanPath(value.path)
  if (name === "" || name.indexOf("/") >= 0 || name.charAt(0) === ".") return null
  if (path !== scanDir + "/" + name) return null
  return { path: path, name: name, at: whole(value.at, 0, 4102444800, 0) }
}

// The bridge's report, bounded and typed. Anything odd becomes a safe default,
// so the panel never draws a value it has not checked.
function cleanStatus(msg) {
  var ok = !!msg && typeof msg === "object" && msg.ok === true
  var m = ok ? msg : {}
  var queue = /^[A-Za-z0-9_.\-]{1,127}$/.test(String(m.queue || "")) ? String(m.queue) : ""
  var uri = /^ipp:\/\/[A-Za-z0-9.\-]{1,253}:\d{1,5}\/[A-Za-z0-9_.\/\-]{0,200}$/.test(String(m.uri || "")) ? String(m.uri) : ""
  var state = ["idle", "processing", "stopped"].indexOf(m.state) >= 0 ? m.state : ""
  var scanDir = cleanPath(m.scanDir)

  var inks = []
  var rawInks = m.inks && typeof m.inks.length === "number" ? m.inks : []
  for (var i = 0; i < rawInks.length && inks.length < MAX_INKS; i++) {
    var ink = rawInks[i] || {}
    var name = plain(ink.name, 40)
    if (name === "") continue
    inks.push({
      name: name,
      level: whole(ink.level, 0, 100, -1),
      colors: cleanList(ink.colors, 6, /^#[0-9A-Fa-f]{6}$/, 7)
    })
  }

  var jobs = []
  var rawJobs = m.jobs && typeof m.jobs.length === "number" ? m.jobs : []
  for (var j = 0; j < rawJobs.length && jobs.length < MAX_JOBS; j++) {
    var job = rawJobs[j] || {}
    var id = whole(job.id, 1, 2147483647, 0)
    if (id === 0) continue
    jobs.push({
      id: id,
      // Drawn only as plain text, so a title may keep its "&" and brackets.
      name: visible(job.name, 120),
      state: ["pending", "held", "processing", "stopped"].indexOf(job.state) >= 0 ? job.state : "pending",
      user: plain(job.user, 64),
      sheets: whole(job.sheets, 0, 100000, 0)
    })
  }

  var scanner = null
  if (m.scanner && typeof m.scanner === "object") {
    scanner = {
      state: /^[a-z]{1,24}$/.test(String(m.scanner.state || "")) ? String(m.scanner.state) : "",
      adf: /^[a-z]{1,32}$/.test(String(m.scanner.adf || "")) ? String(m.scanner.adf) : ""
    }
  }

  return {
    ok: ok,
    queue: queue,
    name: plain(m.name, 80),
    model: plain(m.model, 80),
    uri: uri,
    online: m.online === true,
    state: state,
    reasons: cleanList(m.reasons, 8, /^[a-z0-9\-]{1,64}$/, 64),
    message: plain(m.message, 160),
    accepting: m.accepting !== false,
    paused: m.paused === true,
    inks: inks,
    media: cleanList(m.media, 6, /^[A-Za-z0-9_.\-]{1,64}$/, 64),
    scanner: scanner,
    jobs: jobs,
    cupsRunning: m.cupsRunning !== false,
    scanDir: scanDir,
    lastScan: cleanScan(m.lastScan, scanDir)
  }
}

function empty() { return cleanStatus(null) }

// -------------------------------------------------------------- problems

// IPP printer-state-reasons, minus the -error / -warning / -report ending.
var REASONS = {
  "media-jam": "Paper jam",
  "media-empty": "Out of paper",
  "media-needed": "Out of paper",
  "media-low": "Paper is running low",
  "marker-supply-empty": "Out of ink",
  "marker-supply-low": "Ink is low",
  "toner-empty": "Out of toner",
  "toner-low": "Toner is low",
  "marker-waste-almost-full": "Ink absorber is almost full",
  "marker-waste-full": "Ink absorber is full",
  "cover-open": "A cover is open",
  "door-open": "A door is open",
  "interlock-open": "A cover is open",
  "input-tray-missing": "The paper tray is missing",
  "output-tray-missing": "The output tray is missing",
  "output-area-full": "The output tray is full",
  "output-area-almost-full": "The output tray is almost full",
  "spool-area-full": "The printer's memory is full",
  "offline": "Not responding",
  "shutdown": "Switched off",
  "timed-out": "Not responding",
  "connecting-to-device": "Connecting",
  "paused": "Paused at the printer",
  "moving-to-paused": "Pausing",
  "stopped-partly": "Partly stopped"
}

// What is wrong, worst first: [{key, text, error}]. A warning tints the
// icon; an error turns it urgent.
function problems(status) {
  var out = []
  var seen = {}
  function add(key, text, error) {
    if (seen[text]) return
    seen[text] = true
    out.push({ key: key, text: text, error: error })
  }
  if (!status.ok || status.queue === "") return out
  if (status.scanner && status.scanner.adf === "jam") add("feeder-jam", "Paper jam in the scanner feeder", true)
  for (var i = 0; i < status.reasons.length; i++) {
    var reason = status.reasons[i]
    var match = /^(.*?)-(error|warning|report)$/.exec(reason)
    var stem = match ? match[1] : reason
    var level = match ? match[2] : "error"
    if (level === "report" || stem === "none") continue
    var text = REASONS[stem]
    // The low ones are warnings whatever ending the printer gave them.
    var error = level === "error" && !/-low$|almost-full$|^connecting|^moving/.test(stem)
    add(stem, text || "Needs attention (" + stem.replace(/-/g, " ") + ")", error)
  }
  if (status.paused) add("queue-paused", "The print queue is paused", false)
  else if (!status.accepting) add("queue-rejecting", "The print queue is not taking jobs", false)
  out.sort(function(a, b) { return (b.error ? 1 : 0) - (a.error ? 1 : 0) })
  return out
}

// ------------------------------------------------------------------- ink

function inkRows(status, lowAt) {
  var limit = whole(lowAt, 1, 50, LOW_INK)
  var rows = []
  for (var i = 0; i < status.inks.length; i++) {
    var ink = status.inks[i]
    var known = ink.level >= 0
    rows.push({
      name: ink.name,
      level: known ? ink.level : 0,
      known: known,
      empty: known && ink.level === 0,
      low: known && ink.level <= limit,
      colors: ink.colors,
      text: known ? ink.level + "%" : "?"
    })
  }
  return rows
}

function lowInks(status, lowAt) {
  return inkRows(status, lowAt).filter(function(r) { return r.low })
}

function inkLine(status) {
  return inkRows(status, LOW_INK).map(function(r) { return r.name + " " + r.text }).join(DOT)
}

// ----------------------------------------------------------------- paper

var MEDIA = {
  "na_letter": "Letter",
  "na_legal": "Legal",
  "iso_a4": "A4",
  "iso_a5": "A5",
  "iso_a6": "A6",
  "jis_b5": "B5",
  "na_index-4x6": "4" + TIMES + "6 photo",
  "na_5x7": "5" + TIMES + "7 photo",
  "na_govt-letter": "8" + TIMES + "10",
  "na_number-10": "#10 envelope",
  "iso_dl": "DL envelope",
  "oe_photo-l": "L photo",
  "jpn_hagaki": "Hagaki"
}

// na_letter_8.5x11in -> Letter; an unknown size keeps its measurements.
function mediaName(keyword) {
  var k = String(keyword || "")
  var match = /^([a-z]+_[a-z0-9\-]+)_([0-9.]+)x([0-9.]+)(mm|in)$/.exec(k)
  if (!match) return plain(k.replace(/_/g, " "), 40)
  if (MEDIA[match[1]]) return MEDIA[match[1]]
  return match[2] + TIMES + match[3] + " " + match[4]
}

function mediaLine(status) {
  if (status.media.length === 0) return ""
  var names = []
  for (var i = 0; i < status.media.length; i++) {
    var n = mediaName(status.media[i])
    if (names.indexOf(n) < 0) names.push(n)
  }
  return names.join(", ") + " paper loaded"
}

// ------------------------------------------------------------------ jobs

var JOB_STATE = { pending: "Waiting", held: "Held", processing: "Printing", stopped: "Stopped" }

function jobRows(status) {
  return status.jobs.map(function(job) {
    return {
      id: job.id,
      title: job.name !== "" ? job.name : "Job " + job.id,
      state: job.state,
      stateText: JOB_STATE[job.state] + (job.state === "processing" && job.sheets > 0 ? DOT + "page " + (job.sheets + 1) : ""),
      user: job.user
    }
  })
}

function printing(status) {
  if (status.state === "processing") return true
  for (var i = 0; i < status.jobs.length; i++) if (status.jobs[i].state === "processing") return true
  return false
}

// ------------------------------------------------------------------ scan

function validSource(source) {
  return SOURCES.indexOf(String(source)) >= 0 ? String(source) : ""
}

function feederText(status) {
  if (!status.scanner) return ""
  var adf = status.scanner.adf
  if (adf === "loaded") return "Paper is in the feeder"
  if (adf === "jam") return "The feeder is jammed"
  if (adf === "empty" || adf === "processing") return "Feeder is empty, so Scan uses the glass"
  return ""
}

function scanTitle(source, status) {
  if (source === "feeder") return "Scanning the feeder" + ELLIPSIS
  if (source === "glass") return "Scanning the glass" + ELLIPSIS
  var loaded = status.scanner && status.scanner.adf === "loaded"
  return (loaded ? "Scanning the feeder" : "Scanning the glass") + ELLIPSIS
}

// What bin/scan-to-photos printed: a "Title: body" line, then one path per page.
function scanResult(text, exitCode, scanDir) {
  var lines = String(text || "").slice(0, 8192).split("\n").map(function(l) { return l.replace(/\s+$/, "") })
    .filter(function(l) { return l !== "" })
  var message = lines.length > 0 ? plain(lines[0], 200) : ""
  var paths = []
  for (var i = 1; i < lines.length && paths.length < 100; i++) {
    var p = cleanPath(lines[i])
    if (p !== "" && scanDir !== "" && p.indexOf(scanDir + "/") === 0 && p.slice(scanDir.length + 1).indexOf("/") < 0) paths.push(p)
  }
  var ok = exitCode === 0 && paths.length > 0
  if (!ok && (message === "" || exitCode === 0)) message = "The scan did not finish"
  return { ok: ok, message: message, paths: paths, pages: paths.length }
}

// The path the file chooser printed, or "" when it is not one we will print.
function pickedPath(text) {
  var line = String(text || "").slice(0, 2048).split("\n")[0].replace(/\s+$/, "")
  return cleanPath(line)
}

function fileUrl(path) {
  var p = cleanPath(path)
  if (p === "") return ""
  return "file://" + p.split("/").map(encodeURIComponent).join("/")
}

function ago(at, now) {
  var s = Math.max(0, Math.round(now / 1000) - at)
  if (at <= 0) return ""
  if (s < 90) return "just now"
  if (s < 3600) return Math.round(s / 60) + " min ago"
  if (s < 86400) return Math.round(s / 3600) + " h ago"
  return Math.round(s / 86400) + " d ago"
}

// -------------------------------------------------------------- headline

// scan: {running, source}. Returns {title, meta, tone} where tone is one of
// wait, none, offline, error, scan, print, warn, idle.
function headline(status, scan, ready, lowAt) {
  var name = status.name || "Printer"
  if (scan && scan.running) return { title: scanTitle(scan.source, status), meta: name, tone: "scan" }
  if (!ready) return { title: "Looking for the printer" + ELLIPSIS, meta: "", tone: "wait" }
  if (!status.cupsRunning) return { title: "Printing is switched off", meta: "The print service (CUPS) is not running", tone: "none" }
  if (status.queue === "") return { title: "No printer set up", meta: "Add one and it shows up here", tone: "none" }
  if (!status.online) return { title: "Offline", meta: name + " is not answering. Is it switched on?", tone: "offline" }
  var found = problems(status)
  var paper = mediaLine(status)
  var base = paper !== "" ? name + DOT + paper : name
  if (found.length > 0 && found[0].error) return { title: found[0].text, meta: base, tone: "error" }
  if (printing(status)) {
    var rows = jobRows(status)
    var current = rows.filter(function(r) { return r.state === "processing" })[0]
    return { title: "Printing" + ELLIPSIS, meta: current ? plain(current.title, 100) : base, tone: "print" }
  }
  if (found.length > 0) return { title: found[0].text, meta: base, tone: "warn" }
  var low = lowInks(status, lowAt)
  if (low.length > 0) return { title: low[0].empty ? low[0].name + " ink is empty" : low[0].name + " ink is low", meta: base, tone: "warn" }
  if (status.jobs.length > 0) return { title: status.jobs.length === 1 ? "1 job waiting" : status.jobs.length + " jobs waiting", meta: base, tone: "idle" }
  return { title: "Ready", meta: base, tone: "idle" }
}

// How the bar icon looks.
function look(status, scan, ready, lowAt) {
  var h = headline(status, scan, ready, lowAt)
  var lines = [h.title]
  if (h.meta !== "") lines.push(h.meta)
  var inks = inkLine(status)
  if (inks !== "") lines.push(inks)
  return {
    glyph: h.tone === "scan" ? GLYPH.scanner : (h.tone === "error" || h.tone === "warn" ? GLYPH.alert : GLYPH.printer),
    active: h.tone === "scan" || h.tone === "print",
    urgent: h.tone === "error",
    warn: h.tone === "warn",
    dimmed: h.tone === "offline" || h.tone === "none" || h.tone === "wait",
    count: status.jobs.length,
    tooltip: lines.map(function(l) { return plain(l, 200) }).join("\n")
  }
}

// ---------------------------------------------------------------- alerts

// seen: {key: true} for what has already been announced. A thing is
// announced once and again only after it has gone away and come back. The
// first report after the shell starts announces nothing.
function alerts(seen, status, lowAt, primed) {
  var next = {}
  var list = []
  if (!status.ok || !status.online) return { seen: seen || {}, list: list }
  var name = status.name || "Printer"
  var low = lowInks(status, lowAt)
  for (var i = 0; i < low.length; i++) {
    var key = "ink:" + low[i].name
    next[key] = true
    if (primed && !(seen && seen[key])) {
      list.push({
        key: key,
        urgency: low[i].empty ? "critical" : "normal",
        title: low[i].empty ? low[i].name + " ink is empty" : low[i].name + " ink is low",
        body: name + DOT + low[i].text + " left"
      })
    }
  }
  var found = problems(status)
  for (var j = 0; j < found.length; j++) {
    if (!found[j].error) continue
    var pkey = "problem:" + found[j].key
    next[pkey] = true
    if (primed && !(seen && seen[pkey])) list.push({ key: pkey, urgency: "critical", title: found[j].text, body: name })
  }
  return { seen: next, list: list }
}

// ------------------------------------------------------------- plumbing

function withWatcher(watchers, key, on) {
  var next = {}
  for (var k in watchers) if (k !== key) next[k] = true
  if (on) next[key] = true
  return next
}

function anyWatcher(watchers) {
  for (var k in watchers) return true
  return false
}

// Milliseconds until the next look at the printer.
function pollInterval(status, watching, ready) {
  if (!ready) return 3000
  if (watching || status.jobs.length > 0 || printing(status)) return 4000
  if (!status.online) return 60000
  return 45000
}

function ipcStatus(status, scan, ready, lowAt) {
  var h = headline(status, scan, ready, lowAt)
  return {
    ready: ready,
    printer: status.name,
    online: status.online,
    state: h.tone,
    headline: h.title,
    problems: problems(status).map(function(p) { return p.text }),
    inks: inkRows(status, lowAt).map(function(r) { return { name: r.name, level: r.known ? r.level : null, low: r.low } }),
    paper: status.media.map(mediaName),
    feeder: status.scanner ? status.scanner.adf : null,
    jobs: jobRows(status).map(function(r) { return { id: r.id, name: r.title, state: r.state } }),
    scanning: !!(scan && scan.running),
    lastScan: status.lastScan ? status.lastScan.path : null
  }
}
