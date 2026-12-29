import { reactive } from "../vendor/vue/vue.esm-browser.js"

// Home shortcuts are saved per browser, like the theme and the pinned menu.
const PINS_KEY = "galaxy-home-pins"
const BAR_KEY = "galaxy-bar-pins"
const FIXED_KEY = "galaxy-bar-fixed"
export const BAR_DEFAULTS = Object.freeze(["/settings", "/system", "/controls/category/models", "/navigation", "/zerog"])
const DEFAULT_PINS = Object.freeze(["/system", "/navigation", "/recordings"])
const USAGE_KEY = "galaxy-home-usage"
export const HOME_SHORTCUTS = 6
// A visit counts half as much after this long, so suggestions follow recent habits.
const HALF_LIFE_MS = 10 * 24 * 3600 * 1000
const USAGE_LIMIT = 40
export const DEFAULT_SHORTCUTS = Object.freeze(["/cameras/live", "/starport", "/controls/category/models", "/theme_maker",
  "/navigation", "/system", "/logs/help", "/galaxy"])
// Home tiles are small, so long tool names get a short label there.
const SHORT_NAMES = {
  "/theme_maker": "Theme Maker", "/tuning": "Tuning", "/tuning/plots": "Live Plots", "/cameras/live": "Live Camera",
  "/logs/help": "Get Help", "/logs/monitor": "Monitor", "/logs/crashes": "Crashes",
  "/cameras/events": "Sentry", "/controls/page/favorites": "Quick Select", "/controls/page/data": "Data",
  "/driving/longitudinal-curves": "Curves", "/device-preferences": "Drive State", "/settings/recovery": "Changed Settings",
  "/navigation": "Navigation", "/navigation/setup": "Nav Setup", "/controls/page/torque": "Torque", "/controls/page/starport_options": "StarPort Options",
}
export function shortName(item) {
  if (SHORT_NAMES[item.path]) return SHORT_NAMES[item.path]
  const name = item.name || ""
  if (name.length <= 14) return name
  const words = name.split(/[\s,&·]+/).filter(Boolean)
  let short = words[0] || name
  for (const word of words.slice(1)) {
    if ((short + " " + word).length > 14) break
    short += " " + word
  }
  return short
}

// Destinations whose own subpages still belong to them in visit counts.
const PREFIX = new Set(["/recordings", "/cameras/events", "/logs/crashes", "/theme_maker", "/tuning"])

const read = (key, fallback) => {
  try {
    const value = JSON.parse(localStorage.getItem(key))
    return value ?? fallback
  } catch { return fallback }
}
const save = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)) } catch {} }
const shortcutPath = path => path === "/controls/category/zerog" || path.startsWith("/controls/category/zerog/") ? "/zerog" : path
const paths = (value) => Array.isArray(value) ? [...new Set(value.filter(path => typeof path === "string" && path.startsWith("/")).map(shortcutPath))] : []

const savedBar = read(BAR_KEY, null)
export const shortcuts = reactive({
  bar: paths(savedBar ?? BAR_DEFAULTS).filter(path => path !== "/"),
  fixed: savedBar === null ? BAR_DEFAULTS[0] : read(FIXED_KEY, null),
  pins: paths(read(PINS_KEY, DEFAULT_PINS)).slice(0, HOME_SHORTCUTS),
  usage: read(USAGE_KEY, {}) || {},
})

// Don't overwrite a saved destination while the tool catalog is still loading.
export function barItems(destinations, saved = shortcuts.bar) {
  const known = new Map(destinations.map(item => [item.path, item]))
  return saved.map(path => known.get(path)).filter(Boolean)
}

export function setBarPins(pins, fixed = null) {
  shortcuts.bar = paths(pins).filter(path => path !== "/")
  shortcuts.fixed = shortcuts.bar.includes(fixed) ? fixed : null
  save(BAR_KEY, shortcuts.bar)
  save(FIXED_KEY, shortcuts.fixed)
}

// Every place a shortcut can open, deduplicated by path.
export function buildDestinations({ nav = [], categories = [], tools = [], categoryTools = () => [] }) {
  const found = new Map()
  const add = (item, group) => {
    if (!item?.path || item.path === "/" && found.has("/") || found.has(item.path)) return
    const name = item.name || item.label
    found.set(item.path, { path: item.path, name, short: shortName({ path: item.path, name }), icon: item.icon || "bi-circle", description: item.description || "", group })
  }
  const listed = categories.flatMap(category => categoryTools(category).map(tool => [tool, category.label]))
  // A page that a category lists keeps the name it has there.
  for (const item of nav) if (!listed.some(([tool]) => tool.path === item.path)) add(item, "Main")
  for (const category of categories) add({ path: "/controls/category/" + category.id, name: category.label, icon: category.icon }, "Settings")
  for (const [tool, label] of listed) add(tool, label)
  for (const tool of tools) {
    add(tool, "Tools")
    for (const child of tool.children || []) add(child, tool.name)
  }
  return [...found.values()]
}

// The destination a route belongs to: itself, or the item that owns its subpages.
export function destinationFor(path, destinations) {
  if (!path || path === "/") return null
  path = shortcutPath(path)
  const exact = destinations.find(item => item.path === path)
  if (exact) return exact
  return destinations.filter(item => PREFIX.has(item.path) && path.startsWith(item.path + "/"))
    .sort((a, b) => b.path.length - a.path.length)[0] || null
}

export function decayedScore(entry, now) {
  if (!entry || !(entry.score > 0)) return 0
  return entry.score * Math.pow(0.5, Math.max(0, now - (entry.at || 0)) / HALF_LIFE_MS)
}

export function recordVisit(usage, path, now) {
  const next = { ...usage, [path]: { score: decayedScore(usage[path], now) + 1, at: now } }
  const kept = Object.entries(next).sort((a, b) => decayedScore(b[1], now) - decayedScore(a[1], now)).slice(0, USAGE_LIMIT)
  return Object.fromEntries(kept)
}

// Pins come first; the most visited places and first-run picks fill the remaining slots.
export function homeShortcuts({ destinations, pins = [], usage = {}, now = Date.now(), limit = HOME_SHORTCUTS, defaults = DEFAULT_SHORTCUTS }) {
  const known = new Map(destinations.map(item => [item.path, item]))
  const items = pins.map(path => known.get(path)).filter(Boolean).slice(0, limit)
  const pinned = items.length > 0
  const skip = new Set(["/", "/settings"])
  const visited = Object.entries(usage).map(([path, entry]) => ({ path, score: decayedScore(entry, now) }))
    .filter(entry => entry.score > 0.05 && known.has(entry.path) && !skip.has(entry.path) && !items.some(item => item.path === entry.path))
    .sort((a, b) => b.score - a.score).map(entry => ({ ...known.get(entry.path), suggested: true }))
  items.push(...visited.slice(0, limit - items.length))
  for (const path of defaults) {
    if (items.length >= limit) break
    if (known.has(path) && !skip.has(path) && !items.some(item => item.path === path)) items.push(known.get(path))
  }
  return { pinned, items }
}

export function trackVisit(path, destinations, now = Date.now()) {
  const target = destinationFor(path, destinations)
  if (!target) return
  shortcuts.usage = recordVisit(shortcuts.usage, target.path, now)
  save(USAGE_KEY, shortcuts.usage)
}

export function setPins(pins) {
  shortcuts.pins = paths(pins).slice(0, HOME_SHORTCUTS)
  save(PINS_KEY, shortcuts.pins)
}
