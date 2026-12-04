import QtQuick
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import "Model.js" as Model
import "Audition.js" as Audition

Item {
  id: root

  property var shell: null
  property var manifest: null

  property var packs: []
  property var sounds: ({})
  property string soundsDir: ""
  property string packConfigDir: ""
  property bool packConfigPending: false

  property bool engineWanted: false
  property bool engineReady: false
  property bool engineFailed: false
  property int engineAttempts: 0
  property string engineStderr: ""
  property double engineLastTick: 0
  property int deviceCount: 0
  property var deviceNames: []
  property bool permissionDenied: false

  readonly property string engineState: engineFailed ? "failed" : engineReady ? "ready" : "starting"
  readonly property string engineProblem: engineFailed ? (engineStderr || "see the shell log") : ""

  property var settings: ({})
  property bool locked: false
  property bool lockKnown: false
  property int lockEpoch: 0
  property int lockProbeEpoch: 0
  property int engineLockGen: -1
  property int lockProbeGen: -1
  property int verifiedUnlockGen: -1
  property bool lockProbeQueued: false

  property var auditionCallback: null
  property var audition: Audition.create({
    schedule: function(callback, delay) {
      root.auditionCallback = callback
      auditionTimer.interval = delay
      auditionTimer.restart()
      return function() {
        auditionTimer.stop()
        root.auditionCallback = null
      }
    },
    allowed: function() { return root.soundEnabled && root.lockKnown && !root.locked },
    play: function(eventName) { root.send({ cmd: "audition", event: eventName }) },
    cancel: function() { root.send({ cmd: "cancelPreview" }) }
  })

  readonly property string manifestId: manifest && manifest.id ? manifest.id : "io.github.muadzhdz.omamouse"
  readonly property string pluginDir: Model.dirFromUrl(Qt.resolvedUrl("."))
  readonly property string bundledRoot: pluginDir + "/soundpacks"
  readonly property string userRoot: (Quickshell.env("XDG_DATA_HOME") || Quickshell.env("HOME") + "/.local/share") + "/omamouse/soundpacks"

  readonly property bool soundEnabled: Model.setting(settings, "enabled") !== false
  readonly property bool scrollEnabled: Model.setting(settings, "scrollEnabled") !== false
  readonly property string soundpack: String(Model.setting(settings, "soundpack"))
  readonly property int clickVolume: Model.normalizeVolume(Model.setting(settings, "clickVolume"), Model.DEFAULTS.clickVolume)
  readonly property int scrollVolume: Model.normalizeVolume(Model.setting(settings, "scrollVolume"), Model.DEFAULTS.scrollVolume)
  readonly property int effectiveScrollVolume: scrollEnabled ? scrollVolume : 0

  readonly property var pack: {
    for (var i = 0; i < packs.length; i++) if (packs[i].slug === soundpack) return packs[i]
    return packs.length > 0 ? packs[0] : null
  }
  readonly property string packSlug: pack ? pack.slug : ""
  readonly property bool shouldPause: !soundEnabled || !lockKnown || locked || engineLockGen < 0 || verifiedUnlockGen !== engineLockGen

  function send(msg) {
    if (engineProc.running) engineProc.write(JSON.stringify(msg) + "\n")
  }

  function sendPause() {
    if (!engineReady) return
    if (shouldPause) {
      send({ cmd: "pause", value: true })
    } else if (verifiedUnlockGen >= 0 && verifiedUnlockGen === engineLockGen) {
      send({ cmd: "pause", value: false, lockGen: verifiedUnlockGen })
    }
  }

  function revokeLeaseOnly() {
    lockEpoch += 1
    send({ cmd: "lease", unlocked: false, locked: false })
  }

  function revokeLease(markLocked) {
    lockEpoch += 1
    verifiedUnlockGen = -1
    if (markLocked === true) {
      locked = true
      lockKnown = true
    } else {
      lockKnown = false
    }
    send({ cmd: "lease", unlocked: false, locked: markLocked === true })
  }

  function startLockProbe() {
    if (!soundEnabled || lockProc.running || engineLockGen < 0) return
    lockProbeQueued = false
    lockProbeEpoch = lockEpoch
    lockProbeGen = engineLockGen
    lockProc.running = true
  }

  function requestFreshLockCheck(revokeMode) {
    if (revokeMode === "locked") revokeLease(true)
    else if (revokeMode === "unknown") revokeLease(false)
    else if (revokeMode === "lease") revokeLeaseOnly()
    else lockEpoch += 1
    if (!soundEnabled || engineLockGen < 0) return
    if (lockProc.running) {
      lockProbeQueued = true
      return
    }
    lockProbeQueued = false
    lockProbeEpoch = lockEpoch
    lockProbeGen = engineLockGen
    lockProc.running = true
  }

  function sendLoad() {
    if (!pack || soundsDir !== pack.dir || !engineReady) return
    var request = audition.beginLoad(pack.dir)
    send({
      cmd: "load",
      dir: pack.dir,
      sounds: sounds,
      clickVolume: clickVolume,
      scrollVolume: effectiveScrollVolume,
      request: request
    })
  }

  function onEngineLine(line) {
    var msg
    try { msg = JSON.parse(String(line)) } catch (e) { return }
    if (!msg || typeof msg !== "object") return
    if (msg.evt === "tick") {
      engineLastTick = Date.now()
    } else if (msg.evt === "ready") {
      engineReady = true
      engineLockGen = typeof msg.lockGen === "number" ? msg.lockGen : 0
      verifiedUnlockGen = -1
      engineLastTick = Date.now()
      engineStable.restart()
      sendPause()
      sendLoad()
      send({ cmd: "volumes", click: clickVolume, scroll: effectiveScrollVolume })
      requestFreshLockCheck("unknown")
    } else if (msg.evt === "relayConnected") {
      if (typeof msg.lockGen === "number" && msg.lockGen > engineLockGen) {
        engineLockGen = msg.lockGen
        verifiedUnlockGen = -1
      }
      requestFreshLockCheck("fresh")
    } else if (msg.evt === "lockGen") {
      if (typeof msg.lockGen === "number" && msg.lockGen > engineLockGen) {
        engineLockGen = msg.lockGen
        verifiedUnlockGen = -1
        requestFreshLockCheck("unknown")
      }
    } else if (msg.evt === "shellLock") {
      if (typeof msg.lockGen === "number" && msg.lockGen > engineLockGen) {
        engineLockGen = msg.lockGen
        verifiedUnlockGen = -1
      }
      if (msg.locked === true) {
        lockEpoch += 1
        verifiedUnlockGen = -1
        locked = true
        lockKnown = true
      } else {
        requestFreshLockCheck("unknown")
      }
    } else if (msg.evt === "loaded") {
      audition.loaded(msg)
      if (msg.failed && msg.failed.length > 0)
        console.warn("omamouse: failed takes:", msg.failed.join("; "))
    } else if (msg.evt === "devices") {
      deviceCount = Number(msg.count || 0)
      deviceNames = Array.isArray(msg.names) ? msg.names : []
      permissionDenied = msg.permissionDenied === true
    } else if (msg.evt === "error") {
      console.warn("omamouse: engine:", msg.msg)
    }
  }

  function restartEngine() {
    engineFailed = false
    engineAttempts = 0
    engineWanted = soundEnabled
  }

  function persist(values) {
    var entry = { id: manifestId }
    for (var existing in settings) if (existing !== "id") entry[existing] = settings[existing]
    for (var key in values) entry[key] = values[key]
    settings = entry
    if (shell && typeof shell.updateEntryInline === "function")
      shell.updateEntryInline(manifestId, entry)
    else
      console.warn("omamouse: shell has no updateEntryInline")
  }

  function setEnabled(on) {
    persist({ enabled: on === true })
  }

  function setScrollEnabled(on) {
    var next = on === true
    cancelPreview()
    persist({ scrollEnabled: next })
    if (next) preview("scroll")
  }

  function setSoundpack(slug) {
    if (slug === soundpack) return
    for (var i = 0; i < packs.length; i++) {
      if (packs[i].slug !== slug) continue
      audition.select(packs[i].dir)
      soundsDir = ""
      sounds = ({})
      persist({ soundpack: slug })
      preview("full")
      return
    }
  }

  function setClickVolume(percent) {
    cancelPreview()
    persist({ clickVolume: Model.normalizeVolume(percent, Model.DEFAULTS.clickVolume) })
  }

  function setScrollVolume(percent) {
    cancelPreview()
    persist({ scrollVolume: Model.normalizeVolume(percent, Model.DEFAULTS.scrollVolume) })
  }

  function preview(mode) {
    var resolved = mode || "full"
    if (resolved === "full" && !scrollEnabled) resolved = "click"
    audition.select(pack ? pack.dir : "")
    audition.request(resolved)
  }

  function previewClickVolume(percent) {
    setClickVolume(percent)
    preview("click")
  }

  function previewScrollVolume(percent) {
    setScrollVolume(percent)
    preview("scroll")
  }

  function cancelPreview() {
    audition.cancel()
  }

  function loadPackConfig() {
    if (!pack || !pack.dir) {
      packConfigDir = ""
      packConfigPending = false
      soundsDir = ""
      sounds = ({})
      return
    }
    if (packConfigProc.running) {
      packConfigPending = true
      return
    }
    packConfigPending = false
    packConfigDir = pack.dir
    packConfigProc.command = ["timeout", "2", "head", "-c", String(Model.MAX_CONFIG_BYTES + 1), "--", pack.dir + "/config.json"]
    packConfigProc.running = true
  }

  function refreshPacks() {
    restartEngine()
    if (engineReady) send({ cmd: "rescan" })
    if (findProc.running) return
    findProc.running = true
  }

  Component.onCompleted: {
    refreshPacks()
    engineWanted = soundEnabled
  }

  onSoundEnabledChanged: {
    revokeLease(false)
    restartEngine()
  }

  onShouldPauseChanged: {
    if (shouldPause) cancelPreview()
    sendPause()
  }

  onPackChanged: {
    audition.select(pack ? pack.dir : "")
    if (!pack || soundsDir !== pack.dir) {
      soundsDir = ""
      sounds = ({})
    }
    loadPackConfig()
  }

  onClickVolumeChanged: {
    cancelPreview()
    send({ cmd: "volumes", click: clickVolume, scroll: effectiveScrollVolume })
  }

  onEffectiveScrollVolumeChanged: {
    cancelPreview()
    send({ cmd: "volumes", click: clickVolume, scroll: effectiveScrollVolume })
  }

  Component.onDestruction: {
    cancelPreview()
    packConfigPending = false
    packConfigProc.running = false
    lockProc.running = false
    logindMonitorRestart.stop()
    logindMonitorProc.running = false
    engineProc.running = false
  }

  FileView {
    id: shellConfig
    path: Quickshell.env("HOME") + "/.config/omarchy/shell.json"
    watchChanges: true
    printErrors: false

    onFileChanged: reload()
    onLoaded: {
      var raw = String(text() || "").trim()
      if (!raw) return
      try { JSON.parse(raw) } catch (e) { return }
      root.settings = Model.findEntry(raw, root.manifestId)
    }
  }

  Process {
    id: packConfigProc

    stdout: StdioCollector {
      waitForEnd: true

      onStreamFinished: {
        var dir = root.packConfigDir
        if (!root.pack || root.pack.dir !== dir) return
        var parsed = Model.normalizePackConfig(text)
        if (!parsed.ok) console.warn("omamouse: unreadable or oversized soundpack config:", dir + "/config.json")
        root.sounds = parsed.sounds
        root.soundsDir = dir
        root.sendLoad()
      }
    }

    onExited: {
      if (root.packConfigPending) {
        root.packConfigPending = false
        Qt.callLater(root.loadPackConfig)
      }
    }
  }

  Process {
    id: findProc
    command: ["timeout", "2", "python3", "-I", "-u", root.pluginDir + "/engine.py", "--list-packs", root.bundledRoot, root.userRoot]

    stdout: StdioCollector {
      waitForEnd: true

      onStreamFinished: root.packs = Model.parsePacks(text)
    }
  }

  Process {
    id: engineProc
    command: ["python3", "-I", "-u", root.pluginDir + "/engine.py"]
    running: root.engineWanted
    stdinEnabled: true

    stdout: SplitParser {
      onRead: function(line) { root.onEngineLine(line) }
    }

    stderr: SplitParser {
      onRead: function(line) { root.engineStderr = String(line).trim() }
    }

    onStarted: {
      root.engineAttempts += 1
      root.engineStderr = ""
    }

    onExited: function(exitCode) {
      root.audition.reset()
      root.engineReady = false
      root.engineWanted = false
      root.engineLockGen = -1
      root.verifiedUnlockGen = -1
      root.lockKnown = false
      engineStable.stop()
      if (!root.soundEnabled) return
      if (root.engineAttempts >= 5) {
        root.engineFailed = true
        return
      }
      engineRestart.restart()
    }
  }

  Timer {
    id: auditionTimer
    repeat: false

    onTriggered: {
      var callback = root.auditionCallback
      root.auditionCallback = null
      if (callback) callback()
    }
  }

  Timer {
    id: engineRestart
    interval: 1500

    onTriggered: root.engineWanted = root.soundEnabled && !root.engineFailed
  }

  Timer {
    id: engineStable
    interval: 30000

    onTriggered: root.engineAttempts = 0
  }

  Timer {
    id: engineWatchdog
    interval: 3000
    repeat: true
    running: engineProc.running && root.engineReady

    onTriggered: if (Date.now() - root.engineLastTick > 6000) engineProc.signal(9)
  }

  Process {
    id: lockProc
    command: ["timeout", "2", "python3", "-I", "-u", root.pluginDir + "/engine.py", "--check-lock"]

    onExited: function(exitCode) {
      var stale = root.lockProbeEpoch !== root.lockEpoch || root.lockProbeGen !== root.engineLockGen || root.engineLockGen < 0
      var queued = root.lockProbeQueued
      root.lockProbeQueued = false
      if (exitCode === 0) {
        root.verifiedUnlockGen = -1
        root.locked = true
        root.lockKnown = true
        root.send({ cmd: "lease", unlocked: false, locked: true })
      } else if (exitCode === 1 && !stale && root.soundEnabled) {
        var wasPaused = root.shouldPause
        root.verifiedUnlockGen = root.lockProbeGen
        root.locked = false
        root.lockKnown = true
        if (wasPaused && !root.shouldPause) {
          root.send({ cmd: "pause", value: false, lockGen: root.lockProbeGen })
        }
        root.send({ cmd: "lease", unlocked: true, lockGen: root.lockProbeGen })
      } else {
        root.verifiedUnlockGen = -1
        root.lockKnown = false
        root.send({ cmd: "lease", unlocked: false, locked: false })
        if (stale && root.soundEnabled) queued = true
      }
      if (queued && root.soundEnabled) Qt.callLater(function() { root.startLockProbe() })
    }
  }

  Timer {
    id: lockPoll
    interval: 400
    repeat: true
    running: root.soundEnabled
    triggeredOnStart: true

    onTriggered: root.startLockProbe()
  }

  Connections {
    target: Hyprland

    function onRawEvent(event) {
      if (!root.soundEnabled || !event || !event.name) return
      var name = String(event.name)
      var data = String(event.data || "").trim()
      if ((name === "activewindowv2" && data === "") || (name === "activewindow" && data === ",") || name === "activelayout") {
        root.requestFreshLockCheck("lease")
      } else if (name === "openlayer" || name === "closelayer" || name === "focusedmon" || name === "focusedmonv2" || name === "monitorremoved" || name === "configreloaded") {
        root.requestFreshLockCheck("fresh")
      }
    }
  }

  Process {
    id: logindMonitorProc
    command: ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1"]
    running: root.soundEnabled

    stdout: SplitParser {
      onRead: function(line) {
        var text = String(line || "")
        if (text.indexOf("PrepareForSleep (true") !== -1 || text.indexOf(".Session.Lock (") !== -1 || text.indexOf("'LockedHint': <true>") !== -1) {
          root.revokeLease(true)
        } else if (text.indexOf("PrepareForSleep (false") !== -1 || text.indexOf(".Session.Unlock (") !== -1 || text.indexOf("'LockedHint': <false>") !== -1) {
          root.requestFreshLockCheck("unknown")
        }
      }
    }

    onExited: {
      if (root.soundEnabled) logindMonitorRestart.restart()
    }
  }

  Timer {
    id: logindMonitorRestart
    interval: 5000
    repeat: false

    onTriggered: if (root.soundEnabled && !logindMonitorProc.running) logindMonitorProc.running = true
  }

  IpcHandler {
    target: "omamouse"

    function ping(): string {
      return "ok"
    }

    function status(): string {
      return JSON.stringify({
        enabled: root.soundEnabled,
        scrollEnabled: root.scrollEnabled,
        soundpack: root.packSlug,
        clickVolume: root.clickVolume,
        scrollVolume: root.scrollVolume,
        locked: root.locked,
        engine: root.engineState,
        engineProblem: root.engineProblem,
        deviceCount: root.deviceCount,
        deviceNames: root.deviceNames,
        permissionDenied: root.permissionDenied,
        packs: root.packs.map(function(p) { return p.slug })
      })
    }

    function toggle(): string {
      root.setEnabled(!root.soundEnabled)
      return "ok"
    }

    function toggleScroll(): string {
      root.setScrollEnabled(!root.scrollEnabled)
      return "ok"
    }

    function setScroll(on: bool): string {
      root.setScrollEnabled(on)
      return "ok"
    }

    function enable(): string {
      root.setEnabled(true)
      return "ok"
    }

    function disable(): string {
      root.setEnabled(false)
      return "ok"
    }

    function soundpack(slug: string): string {
      for (var i = 0; i < root.packs.length; i++) {
        if (root.packs[i].slug === slug) {
          root.setSoundpack(slug)
          return "ok"
        }
      }
      return "unknown"
    }

    function clickVolume(percent: int): string {
      root.setClickVolume(percent)
      return "ok"
    }

    function scrollVolume(percent: int): string {
      root.setScrollVolume(percent)
      return "ok"
    }

    function previewClickVolume(percent: int): string {
      root.previewClickVolume(percent)
      return "ok"
    }

    function previewScrollVolume(percent: int): string {
      root.previewScrollVolume(percent)
      return "ok"
    }

    function preview(): string {
      root.preview("full")
      return "ok"
    }

    function cancelPreview(): string {
      root.cancelPreview()
      return "ok"
    }

    function refresh(): string {
      root.refreshPacks()
      return "ok"
    }
  }
}
