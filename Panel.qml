import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "io.github.muadzhdz.omamouse"
  manageIpc: false

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property var service: bar && bar.shell && typeof bar.shell.serviceFor === "function" ? bar.shell.serviceFor(moduleName) : null
  property var ipcState: ({})
  property bool ipcStatusKnown: false
  property bool ipcRefreshPending: false
  property string ipcProblem: ""
  property var ipcActions: []
  property var activeIpcCommand: []
  property bool shuttingDown: false

  readonly property bool soundEnabled: service ? service.soundEnabled : ipcState.enabled === true
  readonly property bool scrollEnabled: service ? service.scrollEnabled : ipcState.scrollEnabled !== false
  readonly property string soundpack: service ? service.packSlug : String(ipcState.soundpack || "")
  readonly property int clickVolume: service ? service.clickVolume
    : (ipcStatusKnown ? Model.normalizeVolume(ipcState.clickVolume, Model.DEFAULTS.clickVolume) : Model.DEFAULTS.clickVolume)
  readonly property int scrollVolume: service ? service.scrollVolume
    : (ipcStatusKnown ? Model.normalizeVolume(ipcState.scrollVolume, Model.DEFAULTS.scrollVolume) : Model.DEFAULTS.scrollVolume)
  readonly property var packSlugs: service
    ? service.packs.map(function(p) { return p.slug })
    : (ipcState.packs || [])
  readonly property string packSlugKey: packSlugs.join("\n")
  readonly property var packRows: {
    if (!packSlugKey) return []
    return packSlugKey.split("\n").map(function(slug) { return Model.packMeta(slug) })
  }

  readonly property bool permissionDenied: service ? service.permissionDenied : ipcState.permissionDenied === true
  readonly property string engineState: service ? service.engineState : String(ipcState.engine || "")
  readonly property string engineProblem: service ? service.engineProblem : String(ipcState.engineProblem || "")

  readonly property int listStart: 2
  readonly property int clickVolumeCursor: listStart + packRows.length
  readonly property int scrollVolumeCursor: scrollEnabled ? clickVolumeCursor + 1 : -1
  readonly property int previewCursor: scrollEnabled ? clickVolumeCursor + 2 : clickVolumeCursor + 1
  property int cursor: 2
  property int keyboardClickVolume: -1
  property int keyboardScrollVolume: -1

  readonly property string problem:
    !service && !ipcStatusKnown ? (ipcProblem || strings.t("error.connecting"))
    : permissionDenied ? strings.t("error.permission")
    : engineProblem !== "" ? strings.t("error.engine").arg(engineProblem)
    : engineState === "starting" ? strings.t("error.starting")
    : packSlugs.length === 0 ? strings.t("error.nopacks")
    : ""

  readonly property color contentForeground: bar ? bar.foreground : Commons.Color.foreground
  readonly property string contentFontFamily: bar ? bar.fontFamily : Style.font.family

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onOpenedChanged: {
    if (opened) refreshPacks()
    else {
      keyboardClickVolume = -1
      keyboardScrollVolume = -1
      cancelPreview()
    }
  }

  onPackRowsChanged: {
    Qt.callLater(function() {
      root.cursor = Math.max(0, Math.min(root.previewCursor, root.cursor))
    })
  }

  onScrollEnabledChanged: {
    Qt.callLater(function() {
      root.cursor = Math.max(0, Math.min(root.previewCursor, root.cursor))
    })
  }

  function moveCursor(dx, dy) {
    if (dx !== 0 && cursor === clickVolumeCursor) {
      keyboardClickVolume = Model.normalizeVolume(
        (keyboardClickVolume < 0 ? clickVolume : keyboardClickVolume) + dx * 5,
        Model.DEFAULTS.clickVolume
      )
      return
    }
    if (dx !== 0 && scrollEnabled && cursor === scrollVolumeCursor) {
      keyboardScrollVolume = Model.normalizeVolume(
        (keyboardScrollVolume < 0 ? scrollVolume : keyboardScrollVolume) + dx * 5,
        Model.DEFAULTS.scrollVolume
      )
      return
    }
    if (dy === 0) return
    cursor = Math.max(0, Math.min(previewCursor, cursor + dy))
    if (cursor >= listStart && cursor < clickVolumeCursor)
      packList.positionViewAtIndex(cursor - listStart, ListView.Contain)
  }

  function activateCursor() {
    if (cursor === 0) setEnabled(!soundEnabled)
    else if (cursor === 1) setScrollEnabled(!scrollEnabled)
    else if (cursor >= listStart && cursor < clickVolumeCursor) activatePack(cursor - listStart)
    else if (cursor === previewCursor) preview()
  }

  function activatePack(index) {
    var row = packRows[index]
    if (!row) return
    if (row.slug === soundpack) preview()
    else setSoundpack(row.slug)
  }

  function requestIpcStatus() {
    if (service) return
    if (statusProc.running) {
      ipcRefreshPending = true
      return
    }
    statusProc.running = true
  }

  function callIpc(method, argument) {
    var command = ["omarchy-shell", "omamouse", method]
    if (argument !== undefined) command.push(String(argument))
    if (method === "soundpack")
      ipcActions = ipcActions.filter(function(action) { return action[2] !== "soundpack" })
    ipcActions.push(command)
    startIpcAction()
  }

  function startIpcAction() {
    if (shuttingDown || actionProc.running || ipcActions.length === 0) return
    activeIpcCommand = ipcActions.shift()
    actionProc.running = true
  }

  function setEnabled(on) {
    if (service) service.setEnabled(on)
    else callIpc(on ? "enable" : "disable")
  }

  function setScrollEnabled(on) {
    if (service) service.setScrollEnabled(on)
    else callIpc("setScroll", on ? "true" : "false")
  }

  function setSoundpack(slug) {
    if (service) service.setSoundpack(slug)
    else callIpc("soundpack", slug)
  }

  function refreshPacks() {
    if (service) service.refreshPacks()
    else callIpc("refresh")
  }

  function preview() {
    if (service) service.preview("full")
    else callIpc("preview")
  }

  function previewClickVolume(percent) {
    if (service) service.previewClickVolume(percent)
    else callIpc("previewClickVolume", percent)
  }

  function previewScrollVolume(percent) {
    if (service) service.previewScrollVolume(percent)
    else callIpc("previewScrollVolume", percent)
  }

  function cancelPreview() {
    if (service) service.cancelPreview()
    else callIpc("cancelPreview")
  }

  Component.onCompleted: Qt.callLater(requestIpcStatus)
  Component.onDestruction: {
    shuttingDown = true
    ipcActions = []
    if (service) service.cancelPreview()
    else Quickshell.execDetached(["omarchy-shell", "omamouse", "cancelPreview"])
  }
  onServiceChanged: if (!service) Qt.callLater(requestIpcStatus)

  Process {
    id: actionProc
    command: root.activeIpcCommand
    onExited: {
      root.requestIpcStatus()
      Qt.callLater(root.startIpcAction)
    }
  }

  FileView {
    path: root.service ? "" : Quickshell.env("HOME") + "/.config/omarchy/shell.json"
    watchChanges: true
    printErrors: false

    onFileChanged: reload()
    onLoaded: root.requestIpcStatus()
  }

  Process {
    id: statusProc
    command: ["omarchy-shell", "omamouse", "status"]

    stdout: StdioCollector {
      waitForEnd: true

      onStreamFinished: {
        try {
          root.ipcState = JSON.parse(String(text || "").trim())
          root.ipcStatusKnown = true
          root.ipcProblem = ""
        } catch (e) {
          root.ipcStatusKnown = false
          root.ipcProblem = strings.t("error.service")
        }
      }
    }

    onExited: function(exitCode) {
      if (exitCode !== 0) {
        root.ipcStatusKnown = false
        root.ipcProblem = strings.t("error.service")
      }
      if (root.ipcRefreshPending) {
        root.ipcRefreshPending = false
        ipcRefreshTimer.restart()
      }
    }
  }

  Timer {
    id: ipcRefreshTimer
    interval: 200
    onTriggered: root.requestIpcStatus()
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    iconComponent: Component {
      Item {
        MouseIcon {
          anchors.centerIn: parent
          iconSize: Style.space(13)
          color: root.barForeground
        }
      }
    }
    dimmed: !root.soundEnabled
    tooltipText: root.soundEnabled ? strings.t("tooltip.on") : strings.t("tooltip.off")

    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton) root.setEnabled(!root.soundEnabled)
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(264))
    contentHeight: panel.fittedContentHeight(content.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent

      onCloseRequested: root.close()
      onMoveRequested: function(dx, dy) { root.moveCursor(dx, dy) }
      onActivateRequested: root.activateCursor()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      Keys.onReleased: function(event) {
        if (event.key !== Qt.Key_Left && event.key !== Qt.Key_Right
            && event.key !== Qt.Key_H && event.key !== Qt.Key_L) return
        if (root.keyboardClickVolume >= 0) {
          root.previewClickVolume(root.keyboardClickVolume)
          root.keyboardClickVolume = -1
        } else if (root.keyboardScrollVolume >= 0) {
          root.previewScrollVolume(root.keyboardScrollVolume)
          root.keyboardScrollVolume = -1
        }
      }

      Column {
        id: content
        readonly property real fixedHeight: heading.height + enabledToggle.height + scrollToggle.height
          + clickVolumeCaption.height + clickSlider.height
          + (root.scrollEnabled ? scrollVolumeCaption.height + scrollSlider.height : 0)
          + previewButton.height
          + (problemLabel.visible ? problemLabel.height : 0)
          + spacing * (6 + (root.scrollEnabled ? 2 : 0) + (problemLabel.visible ? 1 : 0))
        width: parent.width
        spacing: Style.space(8)

        PanelSectionHeader {
          id: heading
          text: strings.t("panel.title")
          foreground: root.contentForeground
          fontFamily: root.contentFontFamily
        }

        Toggle {
          id: enabledToggle
          width: parent.width
          label: strings.t("toggle.label")
          checked: root.soundEnabled
          hasCursor: root.cursor === 0
          foreground: root.contentForeground
          fontFamily: root.contentFontFamily

          onClicked: root.setEnabled(!root.soundEnabled)
        }

        Toggle {
          id: scrollToggle
          width: parent.width
          label: strings.t("toggle.scroll")
          checked: !root.scrollEnabled
          hasCursor: root.cursor === 1
          foreground: root.contentForeground
          fontFamily: root.contentFontFamily

          onClicked: root.setScrollEnabled(!root.scrollEnabled)
        }

        ListView {
          id: packList
          width: parent.width
          readonly property real desiredHeight: Math.min(7, count) * (Style.spacing.popupRowHeight + spacing) - (count ? spacing : 0)
          height: Math.max(0, Math.min(desiredHeight,
            panel.fittedContentHeight(content.fixedHeight + desiredHeight)
              - panel.fittedContentHeight(0) - content.fixedHeight))
          clip: true
          model: root.packRows
          boundsBehavior: Flickable.StopAtBounds
          spacing: Style.spacing.xxs
          Accessible.role: Accessible.List
          Accessible.name: "Soundpacks"

          delegate: Item {
            id: packRow
            required property var modelData
            required property int index
            readonly property bool chosen: modelData.slug === root.soundpack
            width: packList.width
            height: Style.spacing.popupRowHeight
            Accessible.role: Accessible.ListItem
            Accessible.name: modelData.label
            Accessible.checkable: true
            Accessible.checked: chosen
            Accessible.onPressAction: root.activatePack(index)

            CursorSurface {
              anchors.fill: parent
              hasCursor: root.cursor === root.listStart + packRow.index || rowMouse.containsMouse
              current: packRow.chosen
              foreground: root.contentForeground
            }

            Text {
              anchors.left: parent.left
              anchors.right: rowMark.left
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.spacing.rowPaddingX
              textFormat: Text.PlainText
              text: packRow.modelData.label
              color: root.contentForeground
              font.family: root.contentFontFamily
              font.pixelSize: Style.font.body
              elide: Text.ElideRight
            }

            Text {
              id: rowMark
              anchors.right: parent.right
              anchors.rightMargin: Style.spacing.rowPaddingX
              anchors.verticalCenter: parent.verticalCenter
              textFormat: Text.PlainText
              text: packRow.chosen ? "✓" : ""
              color: root.contentForeground
              font.family: root.contentFontFamily
              font.pixelSize: Style.font.body
            }

            MouseArea {
              id: rowMouse
              anchors.fill: parent
              hoverEnabled: true
              onClicked: {
                root.cursor = root.listStart + packRow.index
                root.activatePack(packRow.index)
              }
            }
          }
        }

        Text {
          id: clickVolumeCaption
          textFormat: Text.PlainText
          text: strings.t("volume.click").arg(Commons.I18n.formatNumber(Math.round(clickSlider.liveValue)))
          color: root.cursor === root.clickVolumeCursor ? Commons.Color.accent : Qt.darker(root.contentForeground, 1.4)
          font.family: root.contentFontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        PanelSlider {
          id: clickSlider
          width: parent.width
          bar: root.bar
          minimum: 0
          maximum: 100
          step: 5
          integer: true
          value: root.keyboardClickVolume < 0 ? root.clickVolume : root.keyboardClickVolume
          Accessible.name: strings.t("volume.click").arg(Math.round(liveValue))

          onReleased: function(value) {
            root.previewClickVolume(value)
          }
        }

        Text {
          id: scrollVolumeCaption
          visible: root.scrollEnabled
          textFormat: Text.PlainText
          text: strings.t("volume.scroll").arg(Commons.I18n.formatNumber(Math.round(scrollSlider.liveValue)))
          color: root.cursor === root.scrollVolumeCursor ? Commons.Color.accent : Qt.darker(root.contentForeground, 1.4)
          font.family: root.contentFontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        PanelSlider {
          id: scrollSlider
          visible: root.scrollEnabled
          width: parent.width
          bar: root.bar
          minimum: 0
          maximum: 100
          step: 5
          integer: true
          value: root.keyboardScrollVolume < 0 ? root.scrollVolume : root.keyboardScrollVolume
          Accessible.name: strings.t("volume.scroll").arg(Math.round(liveValue))

          onReleased: function(value) {
            root.previewScrollVolume(value)
          }
        }

        Button {
          id: previewButton
          width: parent.width
          text: strings.t("button.preview")
          hasCursor: root.cursor === root.previewCursor
          foreground: root.contentForeground
          fontFamily: root.contentFontFamily
          Accessible.role: Accessible.Button
          Accessible.name: strings.t("button.preview")
          onClicked: {
            root.cursor = root.previewCursor
            root.preview()
          }
        }

        Text {
          id: problemLabel
          textFormat: Text.PlainText
          visible: root.problem !== ""
          width: parent.width
          text: root.problem
          color: root.bar ? root.bar.urgent : Commons.Color.urgent
          font.family: root.contentFontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
        }
      }
    }
  }
}
