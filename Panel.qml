import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "StateModel.js" as StateModel

Panel {
  id: root
  moduleName: "toastdevv.agent-desktop-control"
  ipcTarget: "toastdevv.agent-desktop-control"
  manageIpc: false

  property string agentState: "armed"
  property string lastDetail: ""
  property string activeMonitor: ""
  property bool runtimeReady: true
  property bool refreshPending: false

  readonly property string stopScript: StateModel.urlToLocalPath(Qt.resolvedUrl("scripts/stop_agent.sh"))
  readonly property string resetScript: StateModel.urlToLocalPath(Qt.resolvedUrl("scripts/reset_agent.sh"))
  readonly property real openPanelIndicatorWidth: button.labelText !== "" && !button.vertical
    ? button.paintedContentWidth : 0

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  function broadcast(method) {
    var items = bar && typeof bar.moduleWidgets === "function"
      ? bar.moduleWidgets(moduleName) : [root]
    for (var i = 0; i < items.length; i++) {
      if (items[i] && typeof items[i][method] === "function") items[i][method]()
    }
  }

  function refreshState() {
    if (root.moduleName === "preview") return
    if (stateProc.running) {
      refreshPending = true
      return
    }
    refreshPending = false
    stateProc.running = true
  }

  function applyRawState(raw) {
    var parsed = StateModel.parseStateOutput(raw)
    root.agentState = parsed.agentState
    root.runtimeReady = parsed.runtimeReady
    root.lastDetail = parsed.lastDetail
    root.activeMonitor = parsed.activeMonitor
  }

  function runStop() {
    if (actionProc.running) return
    actionProc.command = [root.stopScript]
    actionProc.running = true
  }

  function runReset() {
    if (actionProc.running) return
    actionProc.command = [root.resetScript]
    actionProc.running = true
  }

  function statusLabel() {
    if (root.agentState === "halted") return strings.t("status.halted")
    if (root.agentState === "active") return strings.t("status.active")
    return strings.t("status.armed")
  }

  function statusColor() {
    if (root.agentState === "halted") return Commons.Color.urgent
    if (root.agentState === "active") return Commons.Color.accent
    return Commons.Color.foreground
  }

  function effectiveDetail() {
    if (root.lastDetail !== "") return root.lastDetail
    if (root.agentState === "halted") return strings.t("detail.halted")
    return strings.t("detail.idle")
  }

  Component.onCompleted: {
    if (root.moduleName !== "preview") refreshState()
  }
  onOpenedChanged: {
    if (opened && root.moduleName !== "preview") refreshState()
  }

  ShellIpc {
    target: "toastdevv.agent-desktop-control"

    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): void { root.broadcast("refreshState") }
  }

  Process {
    id: stateProc
    command: [
      "/bin/sh",
      "-c",
      "dir=\"${AGENT_CONTROL_RUNTIME_DIR:-${XDG_RUNTIME_DIR:-/tmp}/agent-control}\"; venv_py=\"${AGENT_CONTROL_VENV_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/toastdevv.agent-desktop-control/venv}/bin/python\"; if [ -e \"$dir/stop\" ]; then printf 'HALTED\\n'; else printf 'OK\\n'; fi; if [ -x \"$venv_py\" ]; then printf 'READY\\n'; else printf 'UNCONFIGURED\\n'; fi; if [ -f \"$dir/state.json\" ]; then head -c 4096 \"$dir/state.json\"; fi"
    ]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.applyRawState(text)
    }
    onExited: {
      if (root.refreshPending) Qt.callLater(root.refreshState)
    }
  }

  Process {
    id: actionProc
    onExited: root.broadcast("refreshState")
  }

  Timer {
    id: pollTimer
    interval: 2500
    running: root.moduleName !== "preview" && (root.agentState === "active" || root.opened)
    repeat: true
    onTriggered: root.refreshState()
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.agentState === "halted" ? "󰓛" : "󰚩"
    labelText: !root.vertical
      ? (root.agentState === "halted" ? strings.t("badge.halted") : (root.agentState === "active" ? strings.t("badge.active") : ""))
      : ""
    active: root.agentState !== "armed"
    useActiveColor: true
    activeColor: root.agentState === "halted" ? Commons.Color.urgent : Commons.Color.accent
    dimmed: root.agentState === "armed"
    tooltipText: StateModel.neutralizeMarkup(
      root.agentState === "halted"
        ? strings.t("tooltip.halted")
        : (root.agentState === "active" ? strings.t("tooltip.active") : strings.t("tooltip.armed"))
    )

    onPressed: function(b) {
      if (b === Qt.RightButton) {
        if (root.agentState === "halted") root.runReset()
        else root.runStop()
      } else {
        root.toggle()
      }
    }
  }

  PopupCard {
    id: popup
    anchorItem: button
    bar: root.bar
    owner: root
    open: root.opened
    contentWidth: popup.fittedContentWidth(Style.space(300))
    contentHeight: popup.fittedContentHeight(contentCol.implicitHeight)

    Column {
      id: contentCol
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      spacing: Style.spacing.md

      Row {
        id: headerRow
        width: parent.width
        spacing: Style.spacing.controlGap

        Text {
          id: headerIcon
          textFormat: Text.PlainText
          text: root.agentState === "halted" ? "󰓛" : "󰚩"
          color: root.statusColor()
          font.family: Style.font.family
          font.pixelSize: Style.font.iconLarge
          anchors.verticalCenter: parent.verticalCenter
        }

        Text {
          id: headerTitle
          textFormat: Text.PlainText
          text: strings.t("title")
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.title
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }

        Item {
          width: Math.max(0, headerRow.width - headerIcon.implicitWidth - headerTitle.implicitWidth - statusBadge.implicitWidth - headerRow.spacing * 3)
          height: 1
        }

        Text {
          id: statusBadge
          textFormat: Text.PlainText
          text: root.statusLabel()
          color: root.statusColor()
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PanelSeparator {}

      Column {
        width: parent.width
        spacing: Style.spacing.xs

        PanelSectionHeader {
          text: strings.t("section.status")
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          text: root.activeMonitor !== ""
            ? strings.t("detail.withMonitor").arg(root.effectiveDetail()).arg(root.activeMonitor)
            : root.effectiveDetail()
          color: Commons.Color.popups.text
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
          wrapMode: Text.Wrap
          maximumLineCount: 2
          elide: Text.ElideRight
        }

        Text {
          visible: !root.runtimeReady
          textFormat: Text.PlainText
          width: parent.width
          text: strings.t("setup.missing")
          color: Commons.Color.urgent
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          text: strings.t("shortcuts")
          color: Qt.darker(Commons.Color.popups.text, 1.4)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      PanelSeparator {}

      Column {
        width: parent.width
        spacing: Style.spacing.sm

        PanelSectionHeader {
          text: strings.t("section.controls")
        }

        Button {
          width: parent.width
          bordered: true
          iconText: "󰓛"
          text: strings.t("button.stop")
          accent: Commons.Color.urgent
          foreground: root.agentState === "halted" ? Commons.Color.muted : Commons.Color.urgent
          enabled: root.agentState !== "halted"
          opacity: enabled ? 1.0 : 0.5
          onClicked: root.runStop()
        }

        Button {
          width: parent.width
          bordered: true
          iconText: "󰚩"
          text: strings.t("button.reset")
          accent: Commons.Color.accent
          foreground: root.agentState === "halted" ? Commons.Color.foreground : Commons.Color.muted
          enabled: root.agentState === "halted"
          opacity: enabled ? 1.0 : 0.45
          onClicked: root.runReset()
        }
      }
    }
  }
}
