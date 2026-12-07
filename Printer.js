.pragma library

var LOW_INK = 15
var MAX_JOBS = 20
var MAX_INKS = 12
var SOURCES = ["auto", "glass", "feeder"]
var PRINT_EXTENSIONS = "pdf jpg jpeg png gif txt"

function cp(n) { return String.fromCodePoint(n) }

var GLYPH = {
  printer: cp(0xF042A), alert: cp(0xF042B), scanner: cp(0xF06AB), folder: cp(0xF0770),
  close: cp(0xF0156), refresh: cp(0xF0450), open: cp(0xF03CC), copy: cp(0xF018F), image: cp(0xF02E9)
}
var ELLIPSIS = cp(0x2026)
var DOT = " " + cp(0xB7) + " "
var TIMES = cp(0xD7)

function stripper(extra) {
  function r(a, b) { return String.fromCharCode(a) + "-" + String.fromCharCode(b) }
  return new RegExp("[" + extra + r(0, 9) + r(11, 31) + r(127, 159) + String.fromCharCode(0x061C) +
    r(0x200B, 0x200F) + r(0x202A, 0x202E) + r(0x2060, 0x2069) + String.fromCharCode(0xFEFF) + "]", "g")
}
var STRIP = stripper("<>&")
var STRIP_HIDDEN = stripper("")
var NL_RE = /\n/g
var QUEUE_RE = /^[A-Za-z0-9_.\-]{1,127}$/
var URI_RE = /^ipp:\/\/[A-Za-z0-9.\-]{1,253}:\d{1,5}\/[A-Za-z0-9_.\/\-]{0,200}$/
var COLOR_RE = /^#[0-9A-Fa-f]{6}$/
var REASON_CHAR_RE = /^[a-z0-9\-]{1,64}$/
var MEDIA_CHAR_RE = /^[A-Za-z0-9_.\-]{1,64}$/
var SCAN_STATE_RE = /^[a-z]{1,24}$/
var SCAN_ADF_RE = /^[a-z]{1,32}$/
var REASON_LVL_RE = /^(.*?)-(error|warning|report)$/
var LOW_STEM_RE = /-low$|almost-full$|^connecting|^moving/
var MEDIA_KW_RE = /^([a-z]+_[a-z0-9\-]+)_([0-9.]+)x([0-9.]+)(mm|in)$/
var STATE_SET = { idle: 1, processing: 1, stopped: 1 }
var JOB_STATE = { pending: "Waiting", held: "Held", processing: "Printing", stopped: "Stopped" }
var SOURCE_SET = { auto: 1, glass: 1, feeder: 1 }

var REASONS = {
  "media-jam": "Paper jam", "media-empty": "Out of paper", "media-needed": "Out of paper",
  "media-low": "Paper is running low", "marker-supply-empty": "Out of ink", "marker-supply-low": "Ink is low",
  "toner-empty": "Out of toner", "toner-low": "Toner is low",
  "marker-waste-almost-full": "Ink absorber is almost full", "marker-waste-full": "Ink absorber is full",
  "cover-open": "A cover is open", "door-open": "A door is open", "interlock-open": "A cover is open",
  "input-tray-missing": "The paper tray is missing", "output-tray-missing": "The output tray is missing",
  "output-area-full": "The output tray is full", "output-area-almost-full": "The output tray is almost full",
  "spool-area-full": "The printer's memory is full", "offline": "Not responding", "shutdown": "Switched off",
  "timed-out": "Not responding", "connecting-to-device": "Connecting",
  "paused": "Paused at the printer", "moving-to-paused": "Pausing", "stopped-partly": "Partly stopped"
}
var MEDIA = {
  na_letter: "Letter", na_legal: "Legal", iso_a4: "A4", iso_a5: "A5", iso_a6: "A6", jis_b5: "B5",
  "na_index-4x6": "4" + TIMES + "6 photo", na_5x7: "5" + TIMES + "7 photo",
  "na_govt-letter": "8" + TIMES + "10", "na_number-10": "#10 envelope",
  iso_dl: "DL envelope", "oe_photo-l": "L photo", jpn_hagaki: "Hagaki"
}

function _cleanText(value, limit, stripMarkup) {
  if (value === undefined || value === null || value === "") return ""
  var s = String(value), cap = limit || 200, clean = true
  for (var i = 0; i < s.length; i++) {
    var c = s.charCodeAt(i)
    if (c < 0x20 || c >= 0x7F || (stripMarkup && (c === 0x3C || c === 0x3E || c === 0x26))) { clean = false; break }
  }
  if (!clean) s = s.replace(stripMarkup ? STRIP : STRIP_HIDDEN, "").replace(NL_RE, " ")
  return s.length > cap ? s.slice(0, cap) : s
}

function plain(value, limit) { return _cleanText(value, limit, true) }
function noticeText(value, limit) { return plain(value, limit || 200).replace(/^[\s-]+/, "") }
function visible(value, limit) { return _cleanText(value, limit, false) }
function whole(value, lo, hi, fallback) {
  var n = Number(value)
  return isFinite(n) && Math.floor(n) === n && n >= lo && n <= hi ? n : fallback
}

function cleanPath(value) {
  var s = String(value || "")
  if (s.length < 2 || s.length > 400 || s.charCodeAt(0) !== 0x2F) return ""
  if (s !== visible(s, 400) || s.indexOf("/../") >= 0 || s.endsWith("/..") || s.indexOf("//") >= 0) return ""
  return s
}

function cleanList(value, max, pattern, limit) {
  var out = []
  if (!value || typeof value.length !== "number") return out
  for (var i = 0; i < value.length && out.length < max; i++) {
    var s = plain(value[i], limit + 1)
    if (s !== "" && s.length <= limit && (!pattern || pattern.test(s))) out.push(s)
  }
  return out
}

function cleanScan(value, scanDir) {
  if (!value || typeof value !== "object" || scanDir === "") return null
  var name = visible(value.name, 200), p = cleanPath(value.path)
  if (name === "" || name.indexOf("/") >= 0 || name.charCodeAt(0) === 0x2E || p !== scanDir + "/" + name) return null
  return { path: p, name: name, at: whole(value.at, 0, 4102444800, 0) }
}

function cleanStatus(msg) {
  var ok = !!msg && typeof msg === "object" && msg.ok === true, m = ok ? msg : {}
  var scanDir = cleanPath(m.scanDir)
  var inks = [], rawInks = m.inks && typeof m.inks.length === "number" ? m.inks : []
  for (var i = 0; i < rawInks.length && inks.length < MAX_INKS; i++) {
    var ink = rawInks[i] || {}, name = plain(ink.name, 40)
    if (name !== "") inks.push({ name: name, level: whole(ink.level, 0, 100, -1), colors: cleanList(ink.colors, 6, COLOR_RE, 7) })
  }
  var jobs = [], rawJobs = m.jobs && typeof m.jobs.length === "number" ? m.jobs : []
  for (var j = 0; j < rawJobs.length && jobs.length < MAX_JOBS; j++) {
    var job = rawJobs[j] || {}, id = whole(job.id, 1, 2147483647, 0)
    if (id !== 0) jobs.push({
      id: id, name: visible(job.name, 120), state: JOB_STATE[job.state] ? job.state : "pending",
      user: plain(job.user, 64), sheets: whole(job.sheets, 0, 100000, 0)
    })
  }
  var scanner = m.scanner && typeof m.scanner === "object" ? {
    state: SCAN_STATE_RE.test(String(m.scanner.state || "")) ? String(m.scanner.state) : "",
    adf: SCAN_ADF_RE.test(String(m.scanner.adf || "")) ? String(m.scanner.adf) : ""
  } : null
  return {
    ok: ok, queue: QUEUE_RE.test(String(m.queue || "")) ? String(m.queue) : "",
    name: plain(m.name, 80), model: plain(m.model, 80),
    uri: URI_RE.test(String(m.uri || "")) ? String(m.uri) : "",
    online: m.online === true, state: STATE_SET[m.state] ? m.state : "",
    reasons: cleanList(m.reasons, 8, REASON_CHAR_RE, 64), message: plain(m.message, 160),
    accepting: m.accepting !== false, paused: m.paused === true, inks: inks,
    media: cleanList(m.media, 6, MEDIA_CHAR_RE, 64), scanner: scanner, jobs: jobs,
    cupsRunning: m.cupsRunning !== false, scanDir: scanDir, lastScan: cleanScan(m.lastScan, scanDir)
  }
}

function empty() { return cleanStatus(null) }

function problems(status) {
  var out = [], seen = Object.create(null)
  function add(key, txt, error) { if (!seen[txt]) { seen[txt] = true; out.push({ key: key, text: txt, error: error }) } }
  if (!status.ok || status.queue === "") return out
  if (status.scanner && status.scanner.adf === "jam") add("feeder-jam", "Paper jam in the scanner feeder", true)
  for (var i = 0; i < status.reasons.length; i++) {
    var reason = status.reasons[i], m = REASON_LVL_RE.exec(reason)
    var stem = m ? m[1] : reason, level = m ? m[2] : "error"
    if (level === "report" || stem === "none") continue
    add(stem, REASONS[stem] || "Needs attention (" + stem.replace(/-/g, " ") + ")", level === "error" && !LOW_STEM_RE.test(stem))
  }
  if (status.paused) add("queue-paused", "The print queue is paused", false)
  else if (!status.accepting) add("queue-rejecting", "The print queue is not taking jobs", false)
  out.sort(function(a, b) { return (b.error ? 1 : 0) - (a.error ? 1 : 0) })
  return out
}

function inkRows(status, lowAt) {
  var limit = whole(lowAt, 1, 50, LOW_INK), rows = new Array(status.inks.length)
  for (var i = 0; i < status.inks.length; i++) {
    var ink = status.inks[i], known = ink.level >= 0
    rows[i] = {
      name: ink.name, level: known ? ink.level : 0, known: known,
      empty: known && ink.level === 0, low: known && ink.level <= limit,
      colors: ink.colors, text: known ? ink.level + "%" : "?"
    }
  }
  return rows
}
function lowInks(status, lowAt) { return inkRows(status, lowAt).filter(function(r) { return r.low }) }
function inkLine(status) { return inkRows(status, LOW_INK).map(function(r) { return r.name + " " + r.text }).join(DOT) }

function mediaName(keyword) {
  var k = String(keyword || ""), m = MEDIA_KW_RE.exec(k)
  if (!m) return plain(k.replace(/_/g, " "), 40)
  return MEDIA[m[1]] || (m[2] + TIMES + m[3] + " " + m[4])
}
function mediaLine(status) {
  if (status.media.length === 0) return ""
  var names = [], seen = Object.create(null)
  for (var i = 0; i < status.media.length; i++) {
    var n = mediaName(status.media[i])
    if (!seen[n]) { seen[n] = true; names.push(n) }
  }
  return names.join(", ") + " paper loaded"
}

function jobRows(status) {
  return status.jobs.map(function(job) {
    return {
      id: job.id, title: job.name !== "" ? job.name : "Job " + job.id, state: job.state,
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

function validSource(source) { var s = String(source); return SOURCE_SET[s] ? s : "" }
function feederText(status) {
  var adf = status.scanner ? status.scanner.adf : ""
  if (adf === "loaded") return "Paper is in the feeder"
  if (adf === "jam") return "The feeder is jammed"
  return adf === "empty" || adf === "processing" ? "Feeder is empty, so Scan uses the glass" : ""
}
function scanTitle(source, status) {
  var feeder = source === "feeder" || (source !== "glass" && status.scanner && status.scanner.adf === "loaded")
  return (feeder ? "Scanning the feeder" : "Scanning the glass") + ELLIPSIS
}

function scanResult(text, exitCode, scanDir) {
  var lines = String(text || "").slice(0, 8192).split("\n"), nonEmpty = []
  for (var k = 0; k < lines.length; k++) { var l = lines[k].replace(/\s+$/, ""); if (l !== "") nonEmpty.push(l) }
  var message = nonEmpty.length > 0 ? plain(nonEmpty[0], 200) : "", paths = [], prefix = scanDir + "/"
  for (var i = 1; i < nonEmpty.length && paths.length < 100; i++) {
    var p = cleanPath(nonEmpty[i])
    if (p !== "" && scanDir !== "" && p.startsWith(prefix) && p.indexOf("/", prefix.length) < 0) paths.push(p)
  }
  var ok = exitCode === 0 && paths.length > 0
  if (!ok && (message === "" || exitCode === 0)) message = "The scan did not finish"
  return { ok: ok, message: message, paths: paths, pages: paths.length }
}

function pickedPath(text) { return cleanPath(String(text || "").slice(0, 2048).split("\n")[0].replace(/\s+$/, "")) }
function fileUrl(p) { var c = cleanPath(p); return c === "" ? "" : "file://" + c.split("/").map(encodeURIComponent).join("/") }

function ago(at, now) {
  if (typeof at !== "number" || !isFinite(at) || at <= 0 || !isFinite(now)) return ""
  var s = Math.max(0, Math.round(now / 1000) - at)
  if (s < 90) return "just now"
  if (s < 3600) return Math.round(s / 60) + " min ago"
  if (s < 86400) return Math.round(s / 3600) + " h ago"
  return Math.round(s / 86400) + " d ago"
}

function headline(status, scan, ready, lowAt) {
  var name = status.name || "Printer"
  if (scan && scan.running) return { title: scanTitle(scan.source, status), meta: name, tone: "scan" }
  if (!ready) return { title: "Looking for the printer" + ELLIPSIS, meta: "", tone: "wait" }
  if (!status.cupsRunning) return { title: "Printing is switched off", meta: "The print service (CUPS) is not running", tone: "none" }
  if (status.queue === "") return { title: "No printer set up", meta: "Add one and it shows up here", tone: "none" }
  if (!status.online) return { title: "Offline", meta: name + " is not answering. Is it switched on?", tone: "offline" }
  var found = problems(status), paper = mediaLine(status), base = paper !== "" ? name + DOT + paper : name
  if (found.length > 0 && found[0].error) return { title: found[0].text, meta: base, tone: "error" }
  if (printing(status)) {
    var current = jobRows(status).find(function(r) { return r.state === "processing" })
    return { title: "Printing" + ELLIPSIS, meta: current ? plain(current.title, 100) : base, tone: "print" }
  }
  if (found.length > 0) return { title: found[0].text, meta: base, tone: "warn" }
  var low = lowInks(status, lowAt)
  if (low.length > 0) return { title: low[0].name + (low[0].empty ? " ink is empty" : " ink is low"), meta: base, tone: "warn" }
  if (status.jobs.length > 0) return { title: status.jobs.length === 1 ? "1 job waiting" : status.jobs.length + " jobs waiting", meta: base, tone: "idle" }
  return { title: "Ready", meta: base, tone: "idle" }
}

function look(status, scan, ready, lowAt) {
  var h = headline(status, scan, ready, lowAt), lines = [h.title]
  if (h.meta !== "") lines.push(h.meta)
  var inks = inkLine(status)
  if (inks !== "") lines.push(inks)
  return {
    glyph: h.tone === "scan" ? GLYPH.scanner : (h.tone === "error" || h.tone === "warn" ? GLYPH.alert : GLYPH.printer),
    active: h.tone === "scan" || h.tone === "print", urgent: h.tone === "error", warn: h.tone === "warn",
    dimmed: h.tone === "offline" || h.tone === "none" || h.tone === "wait",
    count: status.jobs.length, tooltip: lines.map(function(l) { return plain(l, 200) }).join("\n")
  }
}

function alerts(seen, status, lowAt, primed) {
  var next = {}, list = []
  if (!status.ok || !status.online) return { seen: seen || {}, list: list }
  var name = status.name || "Printer", low = lowInks(status, lowAt)
  for (var i = 0; i < low.length; i++) {
    var key = "ink:" + low[i].name
    next[key] = true
    if (primed && !(seen && seen[key])) list.push({
      key: key, urgency: low[i].empty ? "critical" : "normal",
      title: low[i].name + (low[i].empty ? " ink is empty" : " ink is low"), body: name + DOT + low[i].text + " left"
    })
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

function withWatcher(watchers, key, on) {
  var next = {}
  for (var k in watchers) if (k !== key) next[k] = true
  if (on) next[key] = true
  return next
}
function anyWatcher(watchers) { for (var k in watchers) return true; return false }
function pollInterval(status, watching, ready) {
  if (!ready) return 3000
  if (watching || status.jobs.length > 0 || printing(status)) return 4000
  return status.online ? 45000 : 60000
}
function ipcStatus(status, scan, ready, lowAt) {
  var h = headline(status, scan, ready, lowAt)
  return {
    ready: ready, printer: status.name, online: status.online, state: h.tone, headline: h.title,
    problems: problems(status).map(function(p) { return p.text }),
    inks: inkRows(status, lowAt).map(function(r) { return { name: r.name, level: r.known ? r.level : null, low: r.low } }),
    paper: status.media.map(mediaName), feeder: status.scanner ? status.scanner.adf : null,
    jobs: jobRows(status).map(function(r) { return { id: r.id, name: r.title, state: r.state } }),
    scanning: !!(scan && scan.running), lastScan: status.lastScan ? status.lastScan.path : null
  }
}
