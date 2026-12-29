import assert from "node:assert/strict"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"
import { ExperimentalNavigationPanel, navModels, validSetup } from "../web/js/experimental-navigation.js"
import { NavigationPage } from "../web/js/navigation.js"

const setup = (extra = {}) => ({ enabled: false, parked: true, supported: true, blindSpot: true, ...extra })
const model = (value, extra = {}) => ({ value, label: value, navAware: true, requiresGpu: true, navRecommended: false, installed: false, downloadAvailable: true, artifactSize: 1, ...extra })
const manager = (extra = {}) => ({ gpuAvailable: true, activeBigModel: "other", downloading: false, refreshing: false, jobId: "j", capabilities: { download: true },
  models: [model("n16-nav"), model("hairpin", { navRecommended: true }), model("other", { navAware: false })], ...extra })

assert.equal(validSetup(setup()), true)
assert.equal(validSetup(setup({ supported: null, blindSpot: null })), true)
for (const bad of [null, {}, setup({ enabled: 1 }), setup({ parked: null }), setup({ blindSpot: "yes" })]) assert.equal(validSetup(bad), false)
assert.deepEqual(navModels(manager()).map((item) => item.value), ["hairpin", "n16-nav"])

const { computed } = ExperimentalNavigationPanel
const chosen = manager({ activeBigModel: "hairpin", models: [model("hairpin", { installed: true })] })
assert.equal(computed.selected.call({ models: navModels(chosen), manager: chosen }).value, "hairpin")
const missing = manager({ activeBigModel: "hairpin" })
assert.equal(computed.selected.call({ models: navModels(missing), manager: missing }), null, "a selected model still needs its download")
assert.equal(computed.left.call({ enabled: true, gpu: true, selected: null, mapReady: false }), 2)
assert.equal(computed.left.call({ enabled: true, gpu: true, selected: {}, mapReady: true }), 0)

const sent = [], answers = {}
globalThis.fetch = async (url, options = {}) => {
  sent.push([url, options.body ? JSON.parse(options.body) : null])
  const { status = 200, body = {} } = answers[url] || {}
  return { ok: status === 200, status, json: async () => body }
}
const last = (end) => sent.findLast(([url]) => url.endsWith(end))[1]
let signedOut = 0
const panel = { ...ExperimentalNavigationPanel.data(), ...ExperimentalNavigationPanel.methods, gpu: true, active: true, poller: { start() { }, stop() { } }, unauthorized: () => signedOut++ }
answers["./api/navigation/experimental"] = { body: setup() }
answers["./api/models/manager"] = { body: manager() }
await panel.load()
assert.equal(panel.setup.enabled, false)

answers["./api/settings/pages/vehicle"] = { body: { view: "v", rows: [{ id: "x" }, { id: "NavAutoDrive", available: true, value: "Off" }] } }
answers["./api/settings/preview"] = { body: { intent: "i" } }
answers["./api/settings/confirm"] = { body: { saved: true } }
await panel.save(true)
assert.deepEqual(last("/preview"), { view: "v", row: 1, value: "On" })
assert.deepEqual(last("/confirm"), { intent: "i", confirmed: true })
assert.equal(panel.error, "")

answers["./api/settings/pages/vehicle"].body.rows[1].available = false
const before = sent.length
await panel.save(true)
assert.equal(sent.slice(before).some(([url]) => url.endsWith("/preview")), false, "a locked row is never saved")

await panel.download({ value: "hairpin" })
assert.deepEqual(last("/download"), { model: "hairpin" })
panel.gpu = false
await panel.download({ value: "hairpin" })
assert.deepEqual(last("/download"), { model: "hairpin", allowGpuWithoutGpu: true })
answers["./api/models/active"] = { status: 409, body: { error: "Turn Model Randomizer off before choosing a model" } }
await panel.use({ value: "hairpin" })
assert.deepEqual(last("/active"), { profile: "big", model: "hairpin" })
assert.equal(panel.modelError, "Turn Model Randomizer off before choosing a model")
answers["./api/models/manager"] = { status: 401 }
await panel.load()
assert.equal(signedOut, 1)

const { SettingsPage } = await import("../web/js/settings.js")
globalThis.location = { hash: "#/settings/vehicle", pathname: "/", search: "" }
globalThis.window = { addEventListener() { }, scrollTo() { } }
const go = (state, _, url) => { history.state = state; location.hash = url.slice(url.indexOf("#")) }
globalThis.history = { state: null, pushState: go, replaceState: go }
const { route, navigate, startRouter } = await import("../web/js/router.js")
startRouter()
const page = (id, value) => {
  const state = { data: { rows: [{ id, value }] } }
  return { state, feed: { active: true, async previewValue(index, next) { if (page.saves) state.data = { rows: [{ id, value: next }] } } } }
}
const opened = async (id, value, next, saves = true) => {
  page.saves = saves
  navigate("/settings/vehicle")
  await SettingsPage.methods.saveRow.call(page(id, value), 0, next)
  return route.path === "/navigation/experimental"
}
assert.equal(await opened("NavAutoDrive", "Off", "On"), true, "turning it on opens the setup")
assert.equal(await opened("NavAutoDrive", "On", "Off"), false)
assert.equal(await opened("NavAutoDrive", "Off", "On", false), false, "an unsaved change stays put")
assert.equal(await opened("SNGHack", "Off", "On"), false)

const decodeEntities = (value) => value.replaceAll("&amp;", "&")
compile(ExperimentalNavigationPanel.template, { decodeEntities })
compile(NavigationPage.template, { decodeEntities })
assert.ok(NavigationPage.components.ExperimentalNavigationPanel)
process.exit(0)
