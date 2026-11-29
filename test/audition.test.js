const test = require("node:test")
const assert = require("node:assert/strict")
const Audition = require("../Audition.js")

test("audition waits for load and plays full click and scroll sequence", () => {
  const played = []
  let cancelled = 0
  let scheduled = null
  const audition = Audition.create({
    schedule: (cb) => {
      scheduled = cb
      return () => { scheduled = null }
    },
    allowed: () => true,
    play: (evt) => played.push(evt),
    cancel: () => { cancelled += 1 }
  })

  const req = audition.beginLoad("/packs/studio-matte")
  audition.request("full")
  assert.equal(played.length, 0)

  assert.equal(audition.loaded({ dir: "/packs/studio-matte", request: req, takes: 28 }), true)
  while (scheduled) {
    const next = scheduled
    scheduled = null
    next()
  }
  assert.deepEqual(played, [
    "left_down", "left_up", "right_down", "right_up",
    "scroll_up", "scroll_up", "scroll_down", "scroll_down"
  ])
  assert.ok(cancelled >= 1)
})

test("audition cancel stops pending steps", () => {
  const played = []
  let scheduled = null
  const audition = Audition.create({
    schedule: (cb) => {
      scheduled = cb
      return () => { scheduled = null }
    },
    allowed: () => true,
    play: (evt) => played.push(evt),
    cancel: () => {}
  })

  const req = audition.beginLoad("/packs/camera-dial")
  audition.loaded({ dir: "/packs/camera-dial", request: req, takes: 28 })
  audition.request("click")
  assert.deepEqual(played, ["left_down"])
  audition.cancel()
  assert.equal(scheduled, null)
})
