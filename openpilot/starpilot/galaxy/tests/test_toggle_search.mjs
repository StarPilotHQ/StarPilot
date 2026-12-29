import assert from "node:assert/strict"
import { test } from "node:test"
import { readFileSync } from "node:fs"
import { SettingsSearchIndex, searchSettings, toolSearchEntries, controlSearchEntries, ToggleSearch } from "../web/js/toggle-search.js"
import { SETTINGS_SECTIONS } from "../web/js/settings.js"

const response = (page, rows, title = page) => ({ ok: true, status: 200, json: async () => ({ page, title, rows }) })
const catalogTools = JSON.parse(readFileSync(new URL("../web/data/catalog.json", import.meta.url), "utf8")).tools

test("global search reads every current settings section and nested page, then routes to its owner", async () => {
  const pages = new Map()
  for (const section of SETTINGS_SECTIONS) for (const page of section.pages) {
    if (["ui_layout", "appearance", "favorites", "browser_preferences"].includes(page)) continue
    pages.set(page, response(page, [{ label: `Saved ${page} setting`, value: "Off", available: true }]))
  }
  pages.set("tuning", response("tuning", [{ label: "Saved tuning setting", value: "Off", available: true }]))
  pages.set("vehicle", response("vehicle", [{ label: "Pedal", page: "vehicle/pedal" }]))
  pages.set("vehicle/pedal", response("vehicle/pedal", [{ label: "Remember manual choice", reason: "Saved choice", unit: "drives" }], "Pedal"))
  pages.set("profiles", response("profiles", [{ label: "Custom settings", page: "profiles/custom" }], "Profiles"))
  pages.set("profiles/custom", response("profiles/custom", [{ label: "Custom profile preference", reason: "Saved choice" }], "Custom"))
  const requested = []
  let state
  const index = new SettingsSearchIndex({
    fetcher: async (url, options) => {
      assert.equal(options.credentials, "same-origin")
      assert.equal(options.cache, "no-store")
      requested.push(decodeURIComponent(url.split("/").at(-1)))
      const page = pages.get(decodeURIComponent(url.split("/").at(-1)))
      assert.ok(page, `unexpected settings page ${url}`)
      return page
    },
    publish: (update) => { state = update },
  })
  await index.load()
  assert.equal(state.status, "ready")
  assert.deepEqual(new Set(requested), new Set(pages.keys()))
  assert.deepEqual(searchSettings(state.entries, "manual choice").map(({ page, label, section }) => ({ page, label, section })),
    [{ page: "vehicle/pedal", label: "Remember manual choice", section: "Vehicle" }])
  assert.equal(searchSettings(state.entries, "saved drives")[0].page, "vehicle/pedal")
  assert.equal(searchSettings(state.entries, "custom profile preference")[0].page, "profiles/custom")
  assert.equal(searchSettings(state.entries, "torque")[0].page, "torque")
  const opened = []
  ToggleSearch.methods.choose.call({ index: { stop() {} }, state: { query: "manual", open: true }, openPage: (hit) => opened.push(hit.page) },
    searchSettings(state.entries, "manual")[0])
  assert.deepEqual(opened, ["vehicle/pedal"])
  index.stop()
  assert.deepEqual(state.entries, [])
})

test("closing search clears cached settings so the next search reflects the current vehicle", () => {
  let stopped = 0
  const search = { index: { stop() { stopped++ } }, state: { query: 'lane', open: true, active: 1, rect: {} } }
  ToggleSearch.methods.close.call(search)
  assert.equal(stopped, 1)
  assert.equal(search.state.query, '')
  assert.equal(search.state.open, false)
})

test("search clears on access loss and removes viewport listeners on unmount", (t) => {
  const listeners = new EventTarget()
  t.mock.method(listeners, "addEventListener")
  t.mock.method(listeners, "removeEventListener")
  for (const [property, value] of Object.entries({
    window: listeners,
    document: listeners,
    addEventListener: listeners.addEventListener.bind(listeners),
    removeEventListener: listeners.removeEventListener.bind(listeners),
  })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, property)
    Object.defineProperty(globalThis, property, { configurable: true, value })
    t.after(() => original ? Object.defineProperty(globalThis, property, original) : delete globalThis[property])
  }
  const index = { stop: t.mock.fn(), load: t.mock.fn() }
  const search = { state: { open: true }, measure: t.mock.fn(), close: t.mock.fn(), onOutsidePointer() {}, index }
  ToggleSearch.mounted.call(search)
  listeners.dispatchEvent(new Event("resize"))
  assert.equal(search.measure.mock.callCount(), 1)
  ToggleSearch.watch.settingsEnabled.call(search, false)
  assert.equal(index.stop.mock.callCount(), 1)
  ToggleSearch.watch.enabled.call(search, false)
  assert.equal(index.stop.mock.callCount(), 2)
  assert.equal(search.close.mock.callCount(), 1)
  search.state.open = false
  listeners.dispatchEvent(new Event("scroll"))
  assert.equal(search.measure.mock.callCount(), 1)
  ToggleSearch.beforeUnmount.call(search)
  search.state.open = true
  listeners.dispatchEvent(new Event("resize"))
  assert.equal(search.measure.mock.callCount(), 1)
  assert.equal(index.stop.mock.callCount(), 3)
  assert.equal(index.load.mock.callCount(), 0)
})

test("search revokes cached labels on unauthorized response and ignores late reads", async () => {
  let finish
  const late = new Promise((resolve) => { finish = resolve })
  const published = []
  let unauthorized = 0
  const index = new SettingsSearchIndex({
    fetcher: (url) => url.endsWith("/aol") ? Promise.resolve({ ok: false, status: 401 }) : late,
    publish: (update) => published.push(update),
    unauthorized: () => { unauthorized++ },
  })
  const loading = index.load()
  finish(response("lane", [{ label: "Private setting" }]))
  await loading
  assert.equal(unauthorized, 1)
  assert.equal(index.status, "idle")
  assert.deepEqual(index.entries, [])
  assert.deepEqual(published.at(-1).entries, [])
})

test("keyboard selection and Escape are bounded to visible results", () => {
  const chosen = []
  let focused = false
  const context = { state: { query: "lane", open: true, active: 0 }, showResults: true,
    $nextTick: fn => fn(), $refs: { toggle: { getClientRects: () => [1], focus: () => { focused = true } } },
    results: [{ page: "lane" }, { page: "lane_change" }], choose(hit) { chosen.push(hit.page) } }
  const event = (key) => ({ key, prevented: false, preventDefault() { this.prevented = true } })
  ToggleSearch.methods.onKey.call(context, event("ArrowDown"))
  assert.equal(context.state.active, 1)
  ToggleSearch.methods.onKey.call(context, event("Enter"))
  assert.deepEqual(chosen, ["lane_change"])
  ToggleSearch.methods.onKey.call(context, event("Escape"))
  assert.equal(context.state.query, "")
  assert.equal(context.state.open, false)
  assert.equal(focused, true, "Escape restores focus to the compact search button")
})

test("global search finds visible tool tiles by title and description", () => {
  const tools = [{ name: "Navigation & Maps", path: "/navigation", description: "Plan routes and download maps" },
    { name: "Model Manager", path: "/manage_models", description: "Manage models" }]
  const entries = toolSearchEntries(tools)
  assert.equal(searchSettings(entries, "navigation and maps")[0].path, "/navigation")
  assert.equal(searchSettings(entries, "navigation & maps")[0].path, "/navigation")
  assert.equal(searchSettings(entries, "download maps")[0].path, "/navigation")
  assert.deepEqual(searchSettings(entries, "model manager").map(hit => hit.path), ["/manage_models"])
  assert.ok(entries.every(hit => hit.kind === "Tool"))
  assert.equal(entries[0].context, "")
})

test("nested camera tools appear as direct results with a useful location", () => {
  const entries = toolSearchEntries(catalogTools.filter(tool => tool.path === "/controls/category/cameras"))
  const hits = searchSettings(entries, "V-ASM")
  assert.equal(hits[0].path, "/cameras/vasm")
  assert.equal(hits[0].kind, "Tool")
  assert.equal(hits[0].context, "Cameras")
  assert.equal(hits[1].path, "/controls/category/cameras")
})

test("tool search walks every depth and indexes other tool sections", () => {
  const tools = catalogTools.filter(tool => ["/controls/category/system", "/navigation"].includes(tool.path))
  const entries = toolSearchEntries(tools)
  assert.equal(searchSettings(entries, "crash reports")[0].path, "/logs/crashes")
  assert.equal(searchSettings(entries, "offline maps")[0].path, "/navigation/maps")
  assert.equal(searchSettings(entries, "destination")[0].label, "Destination")
  const nested = toolSearchEntries([{ name: "Parent", path: "/parent", children: [
    { name: "Child", path: "/parent/child", children: [{ name: "Grandchild", path: "/parent/child/grandchild" }] },
  ] }])
  assert.deepEqual(nested.map(hit => hit.path), ["/parent", "/parent/child", "/parent/child/grandchild"])
  assert.equal(nested[2].context, "Parent · Child")
})

test("galaxy connections children appear in global search with Galaxy context", () => {
  const entries = toolSearchEntries(catalogTools.filter(tool => tool.path === "/galaxy"))
  assert.deepEqual(
    entries.map(({ path, context }) => ({ path, context })),
    [
      { path: "/galaxy", context: "" },
      { path: "/networks", context: "Galaxy Access & App" },
      { path: "/bluetooth", context: "Galaxy Access & App" },
      { path: "/bluetooth/uniden", context: "Galaxy Access & App" },
      { path: "/bluetooth/controllers", context: "Galaxy Access & App" },
    ],
  )
  assert.equal(searchSettings(entries, "uniden")[0].path, "/bluetooth/uniden")
  assert.equal(searchSettings(entries, "controllers")[0].path, "/bluetooth/controllers")
})

test("Controls search uses the current categories and direct tool destinations", () => {
  const entries = controlSearchEntries(catalogTools)
  for (const [query, path, context] of [
    ["zerog toggles", "/zerog", "ZeroG"],
    ["adj spot camera crop", "/cameras/pip", "Cameras"],
    ["offline maps", "/navigation/maps", "Nav Settings"],
    ["crash reports", "/logs/crashes", "System"],
    ["quick select", "/controls/page/favorites", "Visual"],
    ["bluetooth", "/bluetooth", "Connections"],
    ["uniden", "/bluetooth/uniden", "Connections"],
    ["force drive state", "/device-preferences", "System"],
    ["changed settings", "/settings/recovery", "System"],
    ["backup restore", "/system", "Updates"],
  ]) {
    const hit = searchSettings(entries, query).find(item => item.path === path)
    assert.equal(hit?.context, context, query)
  }
  assert(!entries.some(item => item.path === '/tools' || item.path === '/logs' || item.path === '/cameras'))
})

test("camera and sound settings are indexed and route to their visible Controls pages", async () => {
  const fixtures = {
    pip: ['Use Adj Spot Camera', 'Show on turn signal', 'Show on blind spot warning', 'Mirror camera crop'],
    sentry: ['Sentry monitoring'], vasm: ['V-ASM warning'], sounds: ['Alert volume'],
  }
  let last
  const index = new SettingsSearchIndex({ fetcher: async url => {
    const page = decodeURIComponent(url.split('/').at(-1))
    return response(page, (fixtures[page] || []).map(label => ({ label, available: true, value: 'On' })))
  }, publish: state => { last = state } })
  await index.load()
  for (const label of fixtures.pip) {
    const hit = searchSettings(last.entries, label).find(entry => entry.label === label)
    assert.equal(hit?.path, '/controls/page/pip', label)
    assert.equal(hit?.section, 'Cameras', label)
  }
  for (const [label, path, section] of [['Sentry monitoring', '/controls/page/sentry', 'Cameras'],
    ['V-ASM warning', '/controls/page/vasm', 'Cameras'], ['Alert volume', '/controls/page/sounds', 'Sounds']]) {
    const hit = searchSettings(last.entries, label).find(entry => entry.label === label)
    assert.equal(hit?.path, path, label)
    assert.equal(hit?.section, section, label)
  }
  index.stop()
})

test("search lists advanced settings and marks them", async () => {
  let last
  const rows = [{ id: "plain", label: "Plain", levels: ["simple", "advanced"] }, { id: "expert", label: "Expert", levels: ["advanced"] }, { label: "Never shown", levels: [] }]
  const index = new SettingsSearchIndex({ fetcher: async url => {
    const page = decodeURIComponent(url.split("/").at(-1))
    return response(page, page === "sounds" ? rows : [])
  }, publish: state => { last = state } })
  await index.load()
  assert.deepEqual(last.entries.map(entry => [entry.label, entry.advanced, entry.setting]), [["Plain", false, "plain"], ["Expert", true, "expert"]])
  assert.equal(controlSearchEntries(catalogTools).find(entry => entry.label === "Camera Snapshot").setting, "camera-snapshot")
  assert.match(ToggleSearch.template, /v-if="hit\.advanced" class="gx-setting-level"/)
  index.stop()
})

test("search finds relocated settings pages", () => {
  const entries = controlSearchEntries(catalogTools)
  for (const [query, path, kind] of [['alert volume', '/controls/page/sounds', 'Setting'],
    ['data connections', '/controls/page/data', 'Tool'], ['app download reminder', '/controls/page/browser_preferences', 'Setting']]) {
    assert.equal(searchSettings(entries, query).find(entry => entry.path === path)?.kind, kind)
  }
})

test("focusing search starts indexing settings and shows a loading footer while results exist", () => {
  let loads = 0
  const context = { settingsEnabled: true, index: { load() { loads++ } }, openSearch() {} }
  ToggleSearch.methods.onFocus.call(context)
  assert.equal(loads, 1)
  context.settingsEnabled = false
  ToggleSearch.methods.onFocus.call(context)
  assert.equal(loads, 1)
  assert.match(ToggleSearch.template, /state\.status === 'loading' && results\.length[^>]*>Loading settings…/)
})
