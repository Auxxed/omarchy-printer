import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Ui
import qs.Commons
import qs.Commons as Commons
import "Printer.js" as P

// The printer in the bar: one icon that lights while something prints or
// scans and changes when the printer needs you (paper, a jam, ink). The
// panel shows the ink, scans a page straight into Pictures/Scanned, prints
// a file or photocopies what is on the scanner, and lists what is waiting
// to print.
//
// The polling, the scans and the cancels live in Service.qml, once for
// every monitor.
Panel {
  id: root
  moduleName: "auxxed.printer"
  // One IPC handler for all bars, registered by the leader below.
  ipcTarget: ""
  manageIpc: false

  readonly property var service: (bar && bar.shell && typeof bar.shell.serviceFor === "function")
    ? bar.shell.serviceFor(moduleName) : null
  readonly property bool leader: service ? service.owner === root : false

  function claim() {
    if (service && !service.owner) service.owner = root
  }

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string version: service && service.manifest && service.manifest.version
    ? String(service.manifest.version) : "1.0.2"

  // -------------------------------------------------------------- settings

  readonly property bool alertsOn: setting("alerts", true) !== false
  readonly property int lowInk: Math.round(Math.max(1, Math.min(50, Number(setting("lowInk", 15)) || 15)))
  readonly property string queue: String(setting("queue", "") || "")
  readonly property bool gray: setting("gray", false) === true
  readonly property bool duplex: setting("duplex", false) === true

  function persist(values) {
    var entry = { id: moduleName }
    var src = settings || {}
    for (var key in src) if (key !== "id") entry[key] = src[key]
    for (var name in values) entry[name] = values[name]
    settings = entry
    if (bar && bar.shell && typeof bar.shell.updateEntryInline === "function")
      bar.shell.updateEntryInline(moduleName, entry)
  }

  // The service runs on the leader's copy of the settings.
  function pushSettings() {
    if (!leader || !service) return
    service.alertsOn = alertsOn
    service.lowInk = lowInk
    service.queue = queue
    service.gray = gray
    service.duplex = duplex
  }

  onLeaderChanged: pushSettings()
  onAlertsOnChanged: pushSettings()
  onLowInkChanged: pushSettings()
  onQueueChanged: pushSettings()
  onGrayChanged: pushSettings()
  onDuplexChanged: pushSettings()

  // ----------------------------------------------------------------- state

  readonly property var st: service ? service.status : P.empty()
  readonly property bool ready: service ? service.ready : false
  readonly property bool scanning: service ? service.scanning : false
  readonly property var scanState: ({ running: scanning, source: service ? service.scanSource : "" })
  readonly property var head: P.headline(st, scanState, ready, lowInk)
  readonly property var look: P.look(st, scanState, ready, lowInk)
  readonly property var inks: P.inkRows(st, lowInk)
  readonly property var jobs: P.jobRows(st)
  readonly property var issues: P.problems(st)
  readonly property bool canScan: ready && st.online && st.scanner !== null && !scanning
  readonly property bool printBusy: service ? service.printBusy : false
  readonly property bool canPrint: ready && st.queue !== "" && !printBusy && !(service && service.picking)
  readonly property bool canCopy: canScan && canPrint
  property double tickNow: Date.now()

  function scan(source) {
    if (!service || !canScan) return false
    return service.scan(source)
  }

  function refresh() {
    if (service) service.refresh()
  }

  // Scan what is on the scanner and print it.
  function copy() {
    if (!service || !canCopy) return false
    return service.copy("auto")
  }

  function printFile() {
    if (!service || !canPrint) return false
    return service.pickAndPrint()
  }

  function printLast() {
    if (!service || !canPrint || !st.lastScan) return false
    return service.printFile(st.lastScan.path, true)
  }

  function openLast() {
    if (service && st.lastScan) service.openScan(st.lastScan.path)
  }

  function openFolder() {
    if (service) service.openFolder()
  }

  // ------------------------------------------------------ shell plumbing

  // The shell's own summon/hide/toggle pick the focused monitor's copy.
  function viaShell(action) {
    var sh = bar ? bar.shell : null
    if (!sh || typeof sh[action] !== "function") return false
    if (action === "hide") sh.hide(moduleName)
    else sh[action](moduleName, "{}")
    return true
  }

  onServiceChanged: {
    claim()
    pushSettings()
  }
  onOpenedChanged: {
    if (service) service.setWatching(root, opened)
    if (opened) {
      tickNow = Date.now()
      if (panelFlick) panelFlick.contentY = 0
      Qt.callLater(function() { if (root && root.opened && keyCatcher) keyCatcher.forceActiveFocus() })
    }
  }
  Component.onCompleted: {
    claim()
    pushSettings()
  }
  Component.onDestruction: {
    if (service) {
      service.setWatching(root, false)
      if (service.owner === root) service.owner = null
    }
  }

  Connections {
    target: root.service
    ignoreUnknownSignals: true
    // Deferred so a leader leaving during shell teardown never builds a new
    // IpcHandler mid-destruction.
    function onOwnerChanged() { Qt.callLater(function() { if (root) root.claim() }) }
    function onStatusAtChanged() { if (root.opened) root.tickNow = Date.now() }
  }

  Loader {
    active: root.leader
    sourceComponent: IpcHandler {
      target: "printer"

      function open(): void { if (!root.viaShell("summon")) root.open() }
      function close(): void { if (!root.viaShell("hide")) root.close() }
      function toggle(): void { if (!root.viaShell("toggle")) root.toggle() }
      function refresh(): void { root.refresh() }
      // What the icon is showing, for scripts.
      function status(): string {
        return JSON.stringify(P.ipcStatus(root.st, root.scanState, root.ready, root.lowInk))
      }
      // auto, glass or feeder. Saves into Pictures/Scanned.
      function scan(source: string): string {
        var s = P.validSource(source === "" ? "auto" : source)
        if (s === "") return "unknown source: use auto, glass or feeder"
        if (root.scanning) return "already scanning"
        if (!root.canScan) return "the scanner is not available"
        return root.scan(s) ? "scanning" : "could not start"
      }
      // Scan what is on the scanner and print it.
      function copy(): string {
        if (!root.canCopy) return "the printer or the scanner is busy or not available"
        return root.copy() ? "copying" : "could not start"
      }
      // Print one PDF, picture or text file, by absolute path.
      function printFile(path: string): string {
        if (!root.canPrint) return "the printer is busy or not set up"
        return root.service.printFile(path, false) ? "sending" : "that file cannot be printed from here"
      }
    }
  }

  // ------------------------------------------------------------- bar button

  implicitWidth: button.implicitWidth
  implicitHeight: bar ? bar.barSize : 26

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    // The number of jobs rides next to the icon only while there are some.
    text: root.look.count > 0 && !(root.bar && root.bar.vertical) ? root.look.glyph + " " + root.look.count : root.look.glyph
    tooltipText: root.look.tooltip
    useActiveColor: true
    activeColor: root.look.urgent ? root.urgent : Commons.Color.accent
    active: root.look.active || root.look.urgent || root.look.warn
    dimmed: root.look.dimmed
    onPressed: function(b) {
      // Middle click scans without opening anything.
      if (b === Qt.MiddleButton) root.scan("auto")
      else root.toggle()
    }
  }

  // ------------------------------------------------------------------ panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(360))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(720))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onMoveRequested: function(dx, dy) {
        if (dy !== 0 && panelFlick.interactive)
          panelFlick.contentY = Math.max(0, Math.min(panelFlick.contentHeight - panelFlick.height, panelFlick.contentY + dy * Style.space(60)))
      }
      onActivateRequested: root.openLast()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        var k = t.toLowerCase()
        if (k === "s") root.scan("auto")
        else if (k === "g") root.scan("glass")
        else if (k === "f") root.scan("feeder")
        else if (k === "o") root.openFolder()
        else if (k === "p") root.printFile()
        else if (k === "c") root.copy()
        else if (k === "r") root.refresh()
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: column
          width: panelFlick.width
          spacing: Style.space(10)

          PanelHero {
            width: parent.width
            foreground: root.fg
            fontFamily: root.fontFamily
            title: P.plain(root.head.title, 60)
            meta: P.plain(root.head.meta, 100)
            iconComponent: Component {
              Text {
                text: root.look.glyph
                textFormat: Text.PlainText
                color: root.look.urgent ? root.urgent : (root.look.active || root.look.warn ? Commons.Color.accent : root.fg)
                opacity: root.look.dimmed ? 0.5 : 1
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
              }
            }
          }

          // Everything that is wrong, when it is more than the headline says.
          Column {
            visible: root.issues.length > 1 || (root.issues.length === 1 && root.issues[0].text !== root.head.title)
            width: parent.width
            spacing: Style.space(2)

            Repeater {
              model: root.issues
              delegate: Text {
                required property var modelData
                width: parent ? parent.width : 0
                text: modelData.text
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: modelData.error ? root.urgent : root.fg
                opacity: modelData.error ? 1 : 0.8
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }
            }
          }

          // ---------------------------------------------------- ink
          PanelSeparator { width: parent.width; visible: root.inks.length > 0 }

          Column {
            visible: root.inks.length > 0
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: root.st.online ? "Ink" : "Ink, as of the last print"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Repeater {
              model: root.inks
              delegate: InkRow {
                required property var modelData
                width: parent ? parent.width : 0
                ink: modelData
              }
            }
          }

          // --------------------------------------------------- scan
          PanelSeparator { width: parent.width; visible: root.st.scanner !== null || root.st.lastScan !== null }

          Column {
            visible: root.st.scanner !== null || root.st.lastScan !== null
            width: parent.width
            spacing: Style.space(8)

            PanelSectionHeader {
              text: "Scan"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Row {
              visible: root.st.scanner !== null
              spacing: Style.space(6)

              ScanButton {
                text: "Scan"
                source: "auto"
                tooltipText: "The feeder if it holds paper, otherwise the glass (S)"
              }
              ScanButton {
                text: "Glass"
                source: "glass"
                tooltipText: "Scan what is face down on the glass (G)"
              }
              ScanButton {
                text: "Feeder"
                source: "feeder"
                tooltipText: "Scan every page in the top feeder, printed side up (F)"
              }
            }

            Text {
              visible: text !== ""
              width: parent.width
              text: {
                if (root.scanning && root.service && root.service.copyAfterScan) return "Scanning, then printing the copy"
                if (root.scanning) return "Saving into Pictures/Scanned when it finishes"
                if (root.service && root.service.scanMessage !== "") return root.service.scanMessage
                return P.feederText(root.st)
              }
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              maximumLineCount: 3
              elide: Text.ElideRight
              color: !root.scanning && root.service && root.service.scanFailed && root.service.scanMessage !== "" ? root.urgent : root.fg
              opacity: !root.scanning && root.service && root.service.scanFailed && root.service.scanMessage !== "" ? 1 : 0.7
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            // The newest file in Pictures/Scanned.
            Item {
              id: lastRow
              visible: root.st.lastScan !== null
              width: parent.width
              implicitHeight: Style.space(64)

              readonly property var last: root.st.lastScan
              readonly property bool isImage: last ? /\.(jpe?g|png)$/i.test(last.name) : false

              Rectangle {
                id: thumb
                width: Style.space(64)
                height: Style.space(64)
                radius: Math.min(Style.cornerRadius, Style.space(6))
                color: Qt.rgba(root.fg.r, root.fg.g, root.fg.b, 0.08)
                clip: true

                Image {
                  anchors.fill: parent
                  anchors.margins: 1
                  visible: lastRow.isImage
                  // Only loaded while the panel is open, and never upscaled.
                  source: root.opened && lastRow.isImage && lastRow.last ? P.fileUrl(lastRow.last.path) : ""
                  sourceSize.width: Style.space(128)
                  sourceSize.height: Style.space(128)
                  fillMode: Image.PreserveAspectCrop
                  asynchronous: true
                  cache: false
                }

                Text {
                  anchors.centerIn: parent
                  visible: !lastRow.isImage
                  text: P.GLYPH.image
                  textFormat: Text.PlainText
                  color: root.fg
                  opacity: 0.5
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.openLast()
                }
              }

              Column {
                anchors.left: thumb.right
                anchors.leftMargin: Style.space(10)
                anchors.right: lastButtons.left
                anchors.rightMargin: Style.space(6)
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                Text {
                  width: parent.width
                  text: lastRow.last ? lastRow.last.name : ""
                  textFormat: Text.PlainText
                  elide: Text.ElideMiddle
                  color: root.fg
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }

                Text {
                  width: parent.width
                  text: lastRow.last ? "Last scan" + P.DOT + P.ago(lastRow.last.at, root.tickNow) : ""
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  color: root.fg
                  opacity: 0.6
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                }
              }

              Row {
                id: lastButtons
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(2)

                PanelActionButton {
                  iconText: P.GLYPH.printer
                  tooltipText: "Print this scan at its real size"
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  opacity: root.canPrint ? 1 : 0.4
                  onClicked: root.printLast()
                }
                PanelActionButton {
                  iconText: P.GLYPH.open
                  tooltipText: "Open it (Enter)"
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  onClicked: root.openLast()
                }
                PanelActionButton {
                  iconText: P.GLYPH.folder
                  tooltipText: "Open Pictures/Scanned (O)"
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  onClicked: root.openFolder()
                }
              }
            }
          }

          // -------------------------------------------------- queue
          PanelSeparator { width: parent.width; visible: root.st.queue !== "" }

          Column {
            visible: root.st.queue !== ""
            width: parent.width
            spacing: Style.space(4)

            PanelSectionHeader {
              text: "Print"
              foreground: root.fg
              fontFamily: root.fontFamily
            }

            Row {
              id: printButtons
              spacing: Style.space(6)

              PrintButton {
                text: "Print a file" + P.ELLIPSIS
                iconText: P.GLYPH.printer
                tooltipText: "Pick a PDF, picture or text file and print it (P)"
                usable: root.canPrint
                onClicked: root.printFile()
              }
              PrintButton {
                text: "Copy"
                iconText: P.GLYPH.copy
                tooltipText: "Scan what is on the scanner and print it (C)"
                usable: root.canCopy
                active: root.scanning && !!root.service && root.service.copyAfterScan
                onClicked: root.copy()
              }
            }

            Item {
              width: parent.width
              implicitHeight: Math.max(inkPicker.implicitHeight, sidesPicker.implicitHeight) + Style.space(4)

              ButtonGroup {
                id: inkPicker
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                options: [
                  { value: "color", label: "Colour", tooltip: "Print in colour" },
                  { value: "gray", label: "B&W", tooltip: "Print in black and white, which saves the colour ink" }
                ]
                value: root.gray ? "gray" : "color"
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                focusable: false
                onChanged: function(value) { root.persist({ gray: value === "gray" }) }
              }

              ButtonGroup {
                id: sidesPicker
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                options: [
                  { value: "one", label: "1-sided", tooltip: "Print on one side of the paper" },
                  { value: "two", label: "2-sided", tooltip: "Print on both sides of the paper" }
                ]
                value: root.duplex ? "two" : "one"
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                focusable: false
                onChanged: function(value) { root.persist({ duplex: value === "two" }) }
              }
            }

            Repeater {
              model: root.jobs
              delegate: Item {
                id: jobItem
                required property var modelData
                width: parent ? parent.width : 0
                implicitHeight: Math.max(jobText.implicitHeight, jobCancel.implicitHeight)

                Column {
                  id: jobText
                  anchors.left: parent.left
                  anchors.right: jobCancel.left
                  anchors.rightMargin: Style.space(6)
                  anchors.verticalCenter: parent.verticalCenter

                  Text {
                    width: parent.width
                    text: jobItem.modelData.title
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    color: root.fg
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.body
                  }

                  Text {
                    width: parent.width
                    text: jobItem.modelData.stateText
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    color: jobItem.modelData.state === "processing" ? Commons.Color.accent : root.fg
                    opacity: jobItem.modelData.state === "processing" ? 1 : 0.6
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.bodySmall
                  }
                }

                PanelActionButton {
                  id: jobCancel
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  iconText: P.GLYPH.close
                  tooltipText: "Cancel this job"
                  foreground: root.fg
                  hoverColor: root.urgent
                  fontFamily: root.fontFamily
                  opacity: root.service && root.service.cancelling === jobItem.modelData.id ? 0.4 : 1
                  onClicked: if (root.service) root.service.cancelJob(jobItem.modelData.id)
                }
              }
            }

            Text {
              visible: root.jobs.length === 0
              width: parent.width
              text: "Nothing waiting to print"
              textFormat: Text.PlainText
              color: root.fg
              opacity: 0.5
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              visible: !!root.service && root.service.notice !== ""
              width: parent.width
              text: root.service ? root.service.notice : ""
              textFormat: Text.PlainText
              wrapMode: Text.WordWrap
              color: root.service && root.service.noticeFailed ? root.urgent : root.fg
              opacity: 0.8
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }
          }

          PanelSeparator { width: parent.width }

          Toggle {
            width: parent.width
            label: "Alerts"
            description: "A notification when ink runs low, paper runs out or something jams"
            checked: root.alertsOn
            foreground: root.fg
            accent: Commons.Color.accent
            fontFamily: root.fontFamily
            titleSize: Style.font.body
            onClicked: root.persist({ alerts: !root.alertsOn })
          }

          Text {
            width: parent.width
            text: "Printer " + root.version + P.DOT + "S scan" + P.DOT + "G glass" + P.DOT + "F feeder" + P.DOT + "P print" + P.DOT + "C copy" + P.DOT + "O folder" + P.DOT + "R refresh"
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            opacity: 0.45
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }
      }
    }
  }

  // ------------------------------------------------------------- components

  component ScanButton: Button {
    property string source: "auto"
    readonly property bool mine: root.scanning && root.service && root.service.scanSource === source
    iconText: P.GLYPH.scanner
    iconSpinning: false
    bordered: true
    active: mine
    foreground: root.fg
    accent: Commons.Color.accent
    fontFamily: root.fontFamily
    fontSize: Style.font.bodySmall
    enabled: root.canScan
    opacity: root.canScan || mine ? 1 : 0.45
    onClicked: root.scan(source)
  }

  component PrintButton: Button {
    property bool usable: true
    bordered: true
    foreground: root.fg
    accent: Commons.Color.accent
    fontFamily: root.fontFamily
    fontSize: Style.font.bodySmall
    enabled: usable
    opacity: usable || active ? 1 : 0.45
  }

  // One cartridge: its name, a level bar in its own colours, the figure.
  component InkRow: Item {
    id: inkItem
    property var ink: ({ name: "", level: 0, known: false, low: false, empty: false, colors: [], text: "" })
    implicitHeight: Math.max(inkName.implicitHeight, Style.space(14))

    // Black ink would vanish on a dark panel, so it is drawn in the text colour.
    function shade(hex) {
      return String(hex).toLowerCase() === "#000000" ? root.fg : hex
    }

    Text {
      id: inkName
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      width: Style.space(64)
      text: inkItem.ink.name
      textFormat: Text.PlainText
      elide: Text.ElideRight
      color: root.fg
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }

    Rectangle {
      id: track
      anchors.left: inkName.right
      anchors.leftMargin: Style.space(8)
      anchors.right: inkValue.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      height: Style.space(8)
      radius: Math.min(Style.cornerRadius, height / 2)
      color: Qt.rgba(root.fg.r, root.fg.g, root.fg.b, 0.12)
      clip: true

      Rectangle {
        id: fill
        width: Math.round(track.width * (inkItem.ink.known ? inkItem.ink.level : 0) / 100)
        height: parent.height
        radius: track.radius
        opacity: inkItem.ink.low ? 1 : 0.9
        color: inkItem.ink.low ? root.urgent : (inkItem.ink.colors.length === 1 ? inkItem.shade(inkItem.ink.colors[0]) : Commons.Color.accent)
        Behavior on width {
          NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
        }

        // A tri-colour cartridge shows its three inks side by side.
        Row {
          anchors.fill: parent
          visible: !inkItem.ink.low && inkItem.ink.colors.length > 1
          Repeater {
            model: inkItem.ink.colors.length > 1 ? inkItem.ink.colors : []
            delegate: Rectangle {
              required property var modelData
              width: fill.width / inkItem.ink.colors.length
              height: fill.height
              color: inkItem.shade(modelData)
            }
          }
        }
      }
    }

    Text {
      id: inkValue
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      width: Style.space(40)
      horizontalAlignment: Text.AlignRight
      text: inkItem.ink.text
      textFormat: Text.PlainText
      color: inkItem.ink.low ? root.urgent : root.fg
      opacity: inkItem.ink.low ? 1 : 0.8
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }
  }
}
