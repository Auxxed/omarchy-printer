import QtQuick
import Quickshell
import Quickshell.Io
import "Printer.js" as P

// One per shell, shared by the bar widget on every monitor. It asks the
// bridge (bridge/printer.py status) what the printer is doing: every few
// seconds while a panel is open or something is printing, every 45 s
// otherwise, once a minute while the printer is off. It also runs the scans
// (bin/scan-to-photos), sends files to print and cancels jobs, one at a time.
Item {
  id: root

  property var shell: null
  property var manifest: null

  // The bar widget that answers IPC and hands over the settings below.
  property var owner: null
  property bool alertsOn: true
  property int lowInk: P.LOW_INK
  property string queue: ""
  property bool gray: false
  property bool duplex: false

  function localPath(relative) {
    var url = String(Qt.resolvedUrl(relative))
    return url.indexOf("file://") === 0 ? url.slice(7) : url
  }

  readonly property string bridgePath: localPath("bridge/printer.py")
  readonly property string scanPath: localPath("bin/scan-to-photos")

  function bridge(args) {
    var base = ["/usr/bin/python3", "-I", "-S", root.bridgePath].concat(args)
    if (/^[A-Za-z0-9_.\-]{1,127}$/.test(queue)) base = base.concat(["--queue", queue])
    return base
  }

  // ---------------------------------------------------------------- state

  property bool ready: false
  property var status: P.empty()
  property double statusAt: 0
  readonly property var scanState: ({ running: scanning, source: scanSource })

  // Which bar widgets have their panel open (one widget per monitor).
  property var watchers: ({})
  readonly property bool watching: P.anyWatcher(watchers)

  function setWatching(widget, on) {
    watchers = P.withWatcher(watchers, String(widget), on)
    if (on) refresh()
  }

  readonly property int maxReply: 256 * 1024

  function parse(text) {
    var trimmed = String(text || "").replace(/^\s+|\s+$/g, "")
    if (trimmed === "" || trimmed.length > maxReply) return null
    try {
      var msg = JSON.parse(trimmed)
      return msg && typeof msg === "object" && !(msg instanceof Array) ? msg : null
    } catch (e) {
      return null
    }
  }

  // ----------------------------------------------------------------- poll

  property bool stopping: false
  property string statusBuf: ""

  function refresh() {
    // The scanner is busy during a scan; the next look happens when it ends.
    if (stopping || statusProc.running || scanning) return
    statusBuf = ""
    var args = ["status"]
    if (status.uri !== "") args = args.concat(["--uri", status.uri])
    statusProc.command = bridge(args)
    statusProc.running = true
  }

  Process {
    id: statusProc
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (root && root.statusBuf.length + chunk.length <= root.maxReply) root.statusBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      var next = P.cleanStatus(root.parse(root.statusBuf))
      root.statusBuf = ""
      if (root.stopping || !next.ok) return
      root.status = next
      root.ready = true
      root.statusAt = Date.now()
      root.checkAlerts()
    }
  }

  // A lookup that hangs (the printer just went to sleep) is given up.
  Timer {
    id: statusDeadline
    interval: 20000
    running: statusProc.running
    onTriggered: statusProc.signal(15)
  }

  Timer {
    id: pollTimer
    interval: P.pollInterval(root.status, root.watching, root.ready)
    running: !root.scanning
    repeat: true
    onTriggered: if (root) root.refresh()
  }

  // ----------------------------------------------------------------- scan

  property bool scanning: false
  property string scanSource: ""
  property string scanBuf: ""
  property string scanMessage: ""
  property bool scanFailed: false

  // source: auto (feeder if it holds paper, otherwise the glass), glass, feeder.
  function scan(source) {
    var s = P.validSource(source)
    if (s === "" || scanning || scanProc.running) return false
    scanning = true
    scanSource = s
    scanBuf = ""
    scanMessage = ""
    scanFailed = false
    scanProc.command = ["/usr/bin/timeout", "--kill-after=5", "600", "/usr/bin/bash", root.scanPath, s]
    scanProc.running = true
    return true
  }

  Process {
    id: scanProc
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (root && root.scanBuf.length + chunk.length <= 16384) root.scanBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      scanKillDeadline.stop()
      var result = P.scanResult(root.scanBuf, exitCode, root.status.scanDir)
      root.scanBuf = ""
      root.scanning = false
      if (root.stopping) return
      root.scanMessage = result.message
      root.scanFailed = !result.ok
      // A copy prints what was just scanned, page by page, at its real size.
      var copy = root.copyAfterScan
      root.copyAfterScan = false
      if (copy && result.ok) {
        root.printWaiting = root.printWaiting.concat(result.paths.map(function(p) { return { path: p, copy: true } }))
        root.printNext()
      }
      root.refresh()
    }
  }

  // A feeder full of pages at 300 dpi takes minutes; a stuck scan does not
  // hold the button forever. scanProc runs under /usr/bin/timeout in its own
  // process group so SIGTERM stops bash, scanimage and magick together, with
  // SIGKILL escalation if anything hangs.
  Timer {
    id: scanDeadline
    interval: 600000
    running: scanProc.running
    onTriggered: {
      scanProc.signal(15)
      scanKillDeadline.restart()
    }
  }

  Timer {
    id: scanKillDeadline
    interval: 10000
    onTriggered: if (scanProc.running) scanProc.signal(9)
  }

  Timer {
    id: scanMessageTimer
    interval: 20000
    running: root.scanMessage !== "" && !root.scanFailed
    onTriggered: if (root) root.scanMessage = ""
  }

  function openScan(path) {
    var p = P.cleanPath(path)
    var dir = status.scanDir
    if (p === "" || dir === "" || p.indexOf(dir + "/") !== 0) return false
    Quickshell.execDetached(["/usr/bin/xdg-open", p])
    return true
  }

  function openFolder() {
    if (status.scanDir === "") return false
    Quickshell.execDetached(["/usr/bin/xdg-open", status.scanDir])
    return true
  }

  // ---------------------------------------------------------------- print

  property bool copyAfterScan: false
  property bool picking: false
  property string pickBuf: ""
  property string printBuf: ""
  // Files waiting their turn: [{path, copy}]. One lp call at a time.
  property var printWaiting: []
  readonly property bool printBusy: printProc.running || printWaiting.length > 0

  // Scan, then print the scan: a photocopy.
  function copy(source) {
    if (scanning || printBusy || !status.online) return false
    if (!scan(source)) return false
    copyAfterScan = true
    return true
  }

  // Ask which file with the desktop file chooser, then print it.
  function pickAndPrint() {
    if (picking || printBusy || status.queue === "") return false
    picking = true
    pickBuf = ""
    pickProc.command = ["/usr/bin/omarchy-file-select", "--title", "Print a file", "--extensions", P.PRINT_EXTENSIONS]
    pickProc.running = true
    return true
  }

  Process {
    id: pickProc
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (root && root.pickBuf.length + chunk.length <= 4096) root.pickBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      var path = exitCode === 0 ? P.pickedPath(root.pickBuf) : ""
      root.pickBuf = ""
      root.picking = false
      if (root.stopping) return
      // Exit 1 is "nothing picked": a decision, not an error.
      if (path !== "") root.printFile(path, false)
      else if (exitCode !== 0 && exitCode !== 1) root.say("The file chooser did not open", true)
    }
  }

  // copy: print at the scan's real size instead of fitting it to the page.
  function printFile(path, copy) {
    var p = P.cleanPath(path)
    if (p === "") {
      say("That file name cannot be printed from here", true)
      return false
    }
    if (printWaiting.length >= 100) return false
    printWaiting = printWaiting.concat([{ path: p, copy: copy === true }])
    printNext()
    return true
  }

  function printNext() {
    if (printProc.running || printWaiting.length === 0) return
    var job = printWaiting[0]
    printWaiting = printWaiting.slice(1)
    printBuf = ""
    var args = ["print", job.path]
    if (gray) args.push("--gray")
    if (duplex) args.push("--duplex")
    if (job.copy) args.push("--copy")
    printProc.command = bridge(args)
    printProc.running = true
  }

  Process {
    id: printProc
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (root && root.printBuf.length + chunk.length <= 16384) root.printBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      var msg = root.parse(root.printBuf)
      root.printBuf = ""
      if (root.stopping) return
      var ok = !!msg && msg.ok === true
      root.say(msg ? (ok ? msg.message : msg.error) : "The bridge stopped unexpectedly", !ok)
      // The panel has usually closed behind the file chooser, so say it aloud too.
      Quickshell.execDetached([
        "/usr/bin/omarchy-notification-send",
        "-g", ok ? P.GLYPH.printer : P.GLYPH.alert,
        "-u", ok ? "low" : "normal",
        ok ? "Sent to the printer" : "Could not print",
        P.noticeText(msg ? (ok ? msg.name : msg.error) : "The bridge stopped unexpectedly", 200)
      ])
      root.refresh()
      root.printNext()
    }
  }

  Timer {
    id: printDeadline
    interval: 45000
    running: printProc.running
    onTriggered: printProc.signal(15)
  }

  function say(text, failed) {
    noticeFailed = failed === true
    notice = P.plain(text, 160)
  }

  // --------------------------------------------------------------- cancel

  property int cancelling: 0
  property string cancelBuf: ""
  property string notice: ""
  property bool noticeFailed: false

  function cancelJob(id) {
    var job = P.whole(id, 1, 2147483647, 0)
    if (job === 0 || cancelProc.running) return false
    cancelling = job
    cancelBuf = ""
    notice = ""
    cancelProc.command = bridge(["cancel", String(job)])
    cancelProc.running = true
    return true
  }

  Process {
    id: cancelProc
    stdout: SplitParser {
      splitMarker: ""
      onRead: function(chunk) {
        if (root && root.cancelBuf.length + chunk.length <= 16384) root.cancelBuf += chunk
      }
    }
    onExited: function(exitCode) {
      if (!root) return
      var msg = root.parse(root.cancelBuf)
      root.cancelBuf = ""
      root.cancelling = 0
      if (root.stopping) return
      var ok = !!msg && msg.ok === true
      root.say(msg ? (ok ? msg.message : msg.error) : "The bridge stopped unexpectedly", !ok)
      root.refresh()
    }
  }

  Timer {
    id: cancelDeadline
    interval: 15000
    running: cancelProc.running
    onTriggered: cancelProc.signal(15)
  }

  Timer {
    id: noticeTimer
    interval: 6000
    running: root.notice !== ""
    onTriggered: if (root) root.notice = ""
  }

  // --------------------------------------------------------------- alerts

  property var alertSeen: ({})
  property bool alertPrimed: false

  function checkAlerts() {
    var result = P.alerts(alertSeen, status, lowInk, alertPrimed)
    alertSeen = result.seen
    if (status.online) alertPrimed = true
    if (!alertsOn) return
    for (var i = 0; i < result.list.length; i++) {
      var a = result.list[i]
      Quickshell.execDetached([
        "/usr/bin/omarchy-notification-send",
        "-g", P.GLYPH.alert,
        "-u", a.urgency === "critical" ? "critical" : "normal",
        P.noticeText(a.title, 80),
        P.noticeText(a.body, 200)
      ])
    }
  }

  Component.onCompleted: Qt.callLater(function() { if (root) root.refresh() })

  Component.onDestruction: {
    stopping = true
    pollTimer.stop()
    statusDeadline.stop()
    scanDeadline.stop()
    scanKillDeadline.stop()
    scanMessageTimer.stop()
    printDeadline.stop()
    cancelDeadline.stop()
    noticeTimer.stop()
    if (statusProc.running) statusProc.signal(15)
    if (cancelProc.running) cancelProc.signal(15)
    if (pickProc.running) pickProc.signal(15)
    // A scan in progress is left to finish: the page is already moving.
  }
}
