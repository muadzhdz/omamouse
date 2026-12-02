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

function parsePacks(findOutput) {
  var lines = String(findOutput || "").split(/\r?\n/)
  var bySlug = {}
  for (var i = 0; i < lines.length; i++) {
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
  return list
}

function isSafeFilename(name) {
  return typeof name === "string" && name.length > 0 && name[0] !== "/" && name.indexOf("..") < 0
}

function normalizePackConfig(jsonText) {
  var data
  try {
    data = JSON.parse(String(jsonText || ""))
  } catch (e) {
    return { ok: false, sounds: {}, name: "" }
  }
  if (!data || typeof data !== "object") {
    return { ok: false, sounds: {}, name: "" }
  }
  var rawSounds = data.sounds && typeof data.sounds === "object" ? data.sounds : {}
  var sounds = {}
  var keys = Object.keys(rawSounds)
  var total = 0
  for (var i = 0; i < keys.length; i++) {
    var key = keys[i]
    var val = rawSounds[key]
    var arr = Array.isArray(val) ? val : (typeof val === "string" ? [val] : [])
    var valid = []
    for (var j = 0; j < arr.length; j++) {
      if (isSafeFilename(arr[j])) valid.push(arr[j])
    }
    if (valid.length > 0) {
      sounds[key] = valid
      total += valid.length
    }
  }
  return {
    ok: total > 0,
    sounds: sounds,
    name: sanitizeText(data.name || "")
  }
}

if (typeof module !== "undefined") {
  module.exports = {
    DEFAULTS: DEFAULTS,
    PACK_LABELS: PACK_LABELS,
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
