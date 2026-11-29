var SEQUENCES = {
  full: [
    { event: "left_down", delay: 55 },
    { event: "left_up", delay: 135 },
    { event: "right_down", delay: 55 },
    { event: "right_up", delay: 145 },
    { event: "scroll_up", delay: 68 },
    { event: "scroll_up", delay: 75 },
    { event: "scroll_down", delay: 68 },
    { event: "scroll_down", delay: 0 }
  ],
  click: [
    { event: "left_down", delay: 55 },
    { event: "left_up", delay: 120 },
    { event: "right_down", delay: 55 },
    { event: "right_up", delay: 0 }
  ],
  scroll: [
    { event: "scroll_up", delay: 65 },
    { event: "scroll_up", delay: 70 },
    { event: "scroll_down", delay: 65 },
    { event: "scroll_down", delay: 0 }
  ]
}

function create(deps) {
  var directory = ""
  var serial = 0
  var pendingLoad = null
  var ready = false
  var wantedMode = ""
  var generation = 0
  var cancelTimer = null

  function stop() {
    generation++
    if (cancelTimer) cancelTimer()
    cancelTimer = null
    deps.cancel()
  }

  function cancel() {
    wantedMode = ""
    stop()
  }

  function select(nextDirectory) {
    if (directory === nextDirectory) return
    cancel()
    directory = nextDirectory
    pendingLoad = null
    ready = false
  }

  function start(mode) {
    wantedMode = ""
    var steps = SEQUENCES[mode] || SEQUENCES.full
    var token = generation
    var index = 0
    function advance() {
      if (token !== generation) return
      cancelTimer = null
      if (!deps.allowed()) {
        cancel()
        return
      }
      var item = steps[index]
      if (!item) return
      deps.play(item.event)
      index++
      if (index < steps.length && item.delay > 0) {
        cancelTimer = deps.schedule(advance, item.delay)
      }
    }
    advance()
  }

  function request(mode) {
    var kind = mode || "full"
    cancel()
    if (!directory || !deps.allowed()) return
    wantedMode = kind
    if (ready) start(kind)
  }

  function beginLoad(nextDirectory) {
    select(nextDirectory)
    stop()
    ready = false
    pendingLoad = { dir: nextDirectory, request: ++serial }
    return serial
  }

  function loaded(message) {
    if (!pendingLoad || message.dir !== directory || message.request !== pendingLoad.request) return false
    pendingLoad = null
    if (!(message.takes > 0)) {
      cancel()
      return false
    }
    ready = true
    if (wantedMode !== "") start(wantedMode)
    return true
  }

  function reset() {
    cancel()
    pendingLoad = null
    ready = false
  }

  return {
    select: select,
    beginLoad: beginLoad,
    loaded: loaded,
    request: request,
    cancel: cancel,
    reset: reset
  }
}

if (typeof module !== "undefined") {
  module.exports = { create: create, SEQUENCES: SEQUENCES }
}
