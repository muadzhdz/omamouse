const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const assert = require("node:assert/strict")
const Model = require("../Model.js")

test("normalizeVolume clamps and falls back cleanly", () => {
  assert.equal(Model.normalizeVolume(80), 80)
  assert.equal(Model.normalizeVolume(-10), 0)
  assert.equal(Model.normalizeVolume(140), 100)
  assert.equal(Model.normalizeVolume("bad", 55), 55)
  assert.equal(Model.normalizeVolume(NaN, 50), 50)
})

test("parsePacks orders bundled mice cleanly and deduplicates user overrides", () => {
  const input = [
    "/plugin/soundpacks/razer-orochi-v2/config.json",
    "/plugin/soundpacks/logitech-mx-master-3/config.json",
    "/user/soundpacks/logitech-mx-master-3/config.json",
    "/user/soundpacks/my-custom-mouse/config.json"
  ].join("\n")
  const packs = Model.parsePacks(input)
  assert.equal(packs.length, 3)
  assert.equal(packs[0].slug, "logitech-mx-master-3")
  assert.equal(packs[0].dir, "/user/soundpacks/logitech-mx-master-3")
  assert.equal(packs[1].slug, "razer-orochi-v2")
  assert.equal(packs[2].slug, "my-custom-mouse")
  assert.equal(packs[2].label, "My Custom Mouse")
})

test("normalizePackConfig rejects traversal paths and keeps valid entries", () => {
  const parsed = Model.normalizePackConfig(JSON.stringify({
    name: "Test Pack",
    sounds: {
      left_down: ["ok.wav", "../escape.wav", "/abs.wav"],
      scroll_up: "tick.wav"
    }
  }))
  assert.equal(parsed.ok, true)
  assert.deepEqual(parsed.sounds.left_down, ["ok.wav"])
  assert.deepEqual(parsed.sounds.scroll_up, ["tick.wav"])
})

test("findEntry extracts plugin bar settings from shell.json", () => {
  const shellJson = JSON.stringify({
    bar: {
      layout: {
        right: [
          { id: "omarchy.clock" },
          { id: "io.github.muadzhdz.omamouse", enabled: true, clickVolume: 75, scrollVolume: 50 }
        ]
      }
    }
  })
  const entry = Model.findEntry(shellJson, "io.github.muadzhdz.omamouse")
  assert.equal(entry.clickVolume, 75)
  assert.equal(entry.scrollVolume, 50)
})

test("all 50 Omarchy i18n catalogs are complete and preserve placeholders", () => {
  const i18nDir = path.join(__dirname, "..", "i18n")
  const files = fs.readdirSync(i18nDir).filter((f) => f.endsWith(".json")).sort()
  assert.equal(files.length, 50)

  const en = JSON.parse(fs.readFileSync(path.join(i18nDir, "en.json"), "utf8"))
  const enKeys = Object.keys(en).sort()

  for (const file of files) {
    const data = JSON.parse(fs.readFileSync(path.join(i18nDir, file), "utf8"))
    assert.deepEqual(Object.keys(data).sort(), enKeys, `key mismatch in ${file}`)
    for (const key of enKeys) {
      assert.equal(typeof data[key], "string", `${file}:${key} must be string`)
      assert.ok(data[key].trim().length > 0, `${file}:${key} must not be empty`)
      if (en[key].includes("%1")) {
        assert.ok(data[key].includes("%1"), `${file}:${key} missing %1 placeholder`)
      }
    }
  }

  const omarchyLocales = "/usr/share/omarchy/default/i18n/locales.json"
  if (fs.existsSync(omarchyLocales)) {
    const registry = Object.keys(JSON.parse(fs.readFileSync(omarchyLocales, "utf8"))).sort()
    const bundled = files.map((f) => f.replace(/\.json$/, "")).sort()
    assert.deepEqual(bundled, registry)
  }
})
