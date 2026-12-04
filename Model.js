var DEFAULTS = {
  enabled: true,
  scrollEnabled: true,
  soundpack: "logitech-mx-master-3",
  clickVolume: 80,
  scrollVolume: 65
}

var PACK_ORDER = [
  "logitech-mx-master-3",
  "logitech-mx-ergo",
  "logitech-mx-620",
  "logitech-g305",
  "razer-orochi-v2",
  "steelseries-rival-3",
  "compact-microswitch",
  "asus-standard",
  "classic-office",
  "budget-generic",
  "silent-mouse"
]

var PACK_LABELS = {
  "logitech-mx-master-3": "Logitech MX Master 3",
  "logitech-mx-ergo": "Logitech MX Ergo",
  "logitech-mx-620": "Logitech MX 620",
  "logitech-g305": "Logitech G305",
  "razer-orochi-v2": "Razer Orochi V2",
  "steelseries-rival-3": "SteelSeries Rival 3",
  "compact-microswitch": "Compact Microswitch",
  "asus-standard": "ASUS Standard",
  "classic-office": "Classic Office",
  "budget-generic": "Budget Generic",
  "silent-mouse": "Silent Mouse"
}

function dirFromUrl(url) {
  return decodeURIComponent(String(url || "")).replace(/^file:\/\//, "").replace(/\/+$/, "")
}

function sanitizeText(value) {
  return String(value === undefined || value === null ? "" : value).replace(/[\r\n\t]+/g, " ").trim()
}

function normalizeVolume(value, fallback) {
  var defaultValue = fallback === undefined ? 80 : fallback
  var n = Number(value)
  if (isNaN(n) || !isFinite(n)) return defaultValue
  return Math.max(0, Math.min(100, Math.round(n)))
}

function setting(entry, key) {
  if (entry && Object.prototype.hasOwnProperty.call(entry, key) && entry[key] !== undefined)
    return entry[key]
  return DEFAULTS[key]
}

function findEntry(shellJsonText, pluginId) {
  var data
  try {
    data = JSON.parse(String(shellJsonText || "{}"))
  } catch (e) {
    return {}
  }
  if (!data || typeof data !== "object") return {}
  var layout = data.bar && data.bar.layout ? data.bar.layout : null
  if (!layout || typeof layout !== "object") return {}
  var sections = Object.keys(layout)
  for (var i = 0; i < sections.length; i++) {
    var list = layout[sections[i]]
    if (!Array.isArray(list)) continue
    for (var j = 0; j < list.length; j++) {
      var item = list[j]
      if (item && typeof item === "object" && item.id === pluginId) return item
    }
  }
  return {}
}

function titleFromSlug(slug) {
  return String(slug || "")
    .replace(/[-_]+/g, " ")
    .replace(/\b\w/g, function(ch) { return ch.toUpperCase() })
    .trim()
}

function packLabel(slug) {
  return PACK_LABELS[slug] || titleFromSlug(slug)
}

function packMeta(slug) {
  return {
    slug: slug,
    label: packLabel(slug)
  }
}

var MAX_PACKS = 128
var MAX_PACK_LINES = 256
var MAX_PACK_OUTPUT_BYTES = 32768

function parsePacks(findOutput) {
  var raw = String(findOutput || "")
  if (raw.length > MAX_PACK_OUTPUT_BYTES) raw = raw.slice(0, MAX_PACK_OUTPUT_BYTES)
  var lines = raw.split(/\r?\n/)
  var limit = Math.min(lines.length, MAX_PACK_LINES)
  var bySlug = {}
  for (var i = 0; i < limit; i++) {
    var line = lines[i].trim()
    if (!line) continue
    var dir = line.replace(/\/config\.json$/, "")
    var slash = dir.lastIndexOf("/")
    if (slash < 0) continue
    var slug = dir.slice(slash + 1)
    if (!slug || slug.indexOf("..") >= 0) continue
    bySlug[slug] = {
      slug: slug,
      dir: dir,
      label: packLabel(slug)
    }
  }
  var list = Object.keys(bySlug).map(function(k) { return bySlug[k] })
  list.sort(function(a, b) {
    var ia = PACK_ORDER.indexOf(a.slug)
    var ib = PACK_ORDER.indexOf(b.slug)
    if (ia >= 0 && ib >= 0) return ia - ib
    if (ia >= 0) return -1
    if (ib >= 0) return 1
    return a.label < b.label ? -1 : a.label > b.label ? 1 : 0
  })
  return list.slice(0, MAX_PACKS)
}

var MAX_CONFIG_BYTES = 65536
var MAX_CONFIG_KEYS = 64
var MAX_TAKES_PER_EVENT = 32
var MAX_TOTAL_TAKES = 128
var MAX_FILENAME_LENGTH = 255
var ALLOWED_AUDIO_EXT_RE = /\.(wav|ogg|opus|flac|mp3)$/i
var ALLOWED_SOUND_EVENTS = {
  left_down: true,
  left_up: true,
  right_down: true,
  right_up: true,
  middle_down: true,
  middle_up: true,
  side_down: true,
  side_up: true,
  scroll_up: true,
  scroll_down: true
}

function isSafeFilename(name) {
  return typeof name === "string"
    && name.length > 0
    && name.length <= MAX_FILENAME_LENGTH
    && name[0] !== "/"
    && name.indexOf("..") < 0
    && name.indexOf("\\") < 0
    && name.indexOf(":") < 0
    && name.indexOf("\0") < 0
    && ALLOWED_AUDIO_EXT_RE.test(name)
}

function normalizePackConfig(jsonText) {
  var raw = String(jsonText || "")
  if (raw.length === 0 || raw.length > MAX_CONFIG_BYTES) {
    return { ok: false, sounds: {}, name: "" }
  }
  var data
  try {
    data = JSON.parse(raw)
  } catch (e) {
    return { ok: false, sounds: {}, name: "" }
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    return { ok: false, sounds: {}, name: "" }
  }
  var rawSounds = data.sounds && typeof data.sounds === "object" && !Array.isArray(data.sounds) ? data.sounds : null
  if (!rawSounds) {
    return { ok: false, sounds: {}, name: "" }
  }
  var keys = Object.keys(rawSounds)
  if (keys.length > MAX_CONFIG_KEYS) {
    return { ok: false, sounds: {}, name: "" }
  }
  var sounds = {}
  var total = 0
  for (var i = 0; i < keys.length; i++) {
    var key = keys[i]
    if (!Object.prototype.hasOwnProperty.call(ALLOWED_SOUND_EVENTS, key)) continue
    var val = rawSounds[key]
    var arr = Array.isArray(val) ? val : (typeof val === "string" ? [val] : [])
    var valid = []
    for (var j = 0; j < arr.length && valid.length < MAX_TAKES_PER_EVENT && total < MAX_TOTAL_TAKES; j++) {
      if (isSafeFilename(arr[j])) {
        valid.push(arr[j])
        total += 1
      }
    }
    if (valid.length > 0) {
      sounds[key] = valid
    }
    if (total >= MAX_TOTAL_TAKES) break
  }
  return {
    ok: total > 0,
    sounds: sounds,
    name: sanitizeText(data.name || "").slice(0, 128)
  }
}

if (typeof module !== "undefined") {
  module.exports = {
    DEFAULTS: DEFAULTS,
    PACK_LABELS: PACK_LABELS,
    MAX_PACKS: MAX_PACKS,
    MAX_PACK_OUTPUT_BYTES: MAX_PACK_OUTPUT_BYTES,
    MAX_CONFIG_BYTES: MAX_CONFIG_BYTES,
    MAX_CONFIG_KEYS: MAX_CONFIG_KEYS,
    MAX_TAKES_PER_EVENT: MAX_TAKES_PER_EVENT,
    MAX_TOTAL_TAKES: MAX_TOTAL_TAKES,
    ALLOWED_SOUND_EVENTS: ALLOWED_SOUND_EVENTS,
    dirFromUrl: dirFromUrl,
    normalizeVolume: normalizeVolume,
    setting: setting,
    findEntry: findEntry,
    packMeta: packMeta,
    packLabel: packLabel,
    parsePacks: parsePacks,
    normalizePackConfig: normalizePackConfig
  }
}
