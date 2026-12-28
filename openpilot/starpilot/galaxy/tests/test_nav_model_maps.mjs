import assert from "node:assert/strict"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"
import { NavModelMapsPanel, jobLabel, validNavMaps } from "../web/js/nav-model-maps.js"
import { NavigationPage } from "../web/js/navigation.js"

const row = (id, name, country, extra = {}) => ({ id, name, country, size: 117e6, installed: false, update: false, ...extra })
const job = { id: "ca-on", name: "Ontario", state: "downloading", received: 50, total: 200, error: "" }
const snapshot = (extra = {}) => ({ supported: true, parked: true, loading: false, error: "", job: null,
  regions: [row("ca-on", "Ontario", "Canada", { installed: true }), row("ca-qc", "Quebec", "Canada"), row("us-mi", "Michigan", "United States")], ...extra })

assert.equal(validNavMaps(snapshot()), true)
assert.equal(validNavMaps(snapshot({ job })), true)
for (const bad of [{ regions: {} }, { supported: 1 }, { job: { ...job, state: "exploded" } }, { regions: [row("../x", "X", "Y")] }, { regions: [row("ca-on", "Ontario", "Canada", { size: -1 })] }])
  assert.equal(validNavMaps(snapshot(bad)), false, JSON.stringify(bad))

assert.equal(jobLabel(job), "Downloading Ontario · 25%")
assert.equal(jobLabel({ ...job, state: "complete" }), "Ontario is ready for your next drive.")
assert.equal(jobLabel({ ...job, state: "failed", error: "Not enough storage on the comma for this map." }), "Ontario: Not enough storage on the comma for this map.")

const { computed } = NavModelMapsPanel
assert.deepEqual(computed.saved.call({ data: snapshot() }).map((item) => item.id), ["ca-on"])
assert.deepEqual(computed.groups.call({ data: snapshot(), search: "" }).map((group) => [group.country, group.rows.length]), [["Canada", 1], ["United States", 1]])
assert.deepEqual(computed.groups.call({ data: snapshot(), search: " mich" }).map((group) => group.country), ["United States"])
assert.equal(computed.locked.call({ busy: false, running: false, data: snapshot({ parked: false }) }), true)
assert.equal(computed.locked.call({ busy: false, running: false, data: snapshot() }), false)

// Requests: one call per tap, errors stay on screen, a signed-out answer hands back to sign-in.
let answer = { status: 200, body: snapshot() }, sent = []
globalThis.fetch = async (url, options) => { sent.push([url, options.body]); return { ok: answer.status === 200, status: answer.status, json: async () => answer.body } }
let signedOut = 0
const panel = { ...NavModelMapsPanel.data(), ...NavModelMapsPanel.methods, mode: "local", active: true, generation: 0, poller: { start() { }, stop() { } }, unauthorized: () => signedOut++ }
await panel.load()
assert.equal(panel.data.regions.length, 3)
answer = { status: 200, body: snapshot({ job }) }
await panel.act("download", "us-mi")
assert.deepEqual(sent.at(-1), ["./api/navigation/model-maps", JSON.stringify({ action: "download", id: "us-mi" })])
assert.equal(panel.data.job.state, "downloading")
await panel.act("cancel")
assert.equal(sent.at(-1)[1], JSON.stringify({ action: "cancel" }))
answer = { status: 409, body: { error: "Park your car before changing maps" } }
await panel.act("delete", "ca-on")
assert.equal(panel.error, "Park your car before changing maps")
assert.equal(panel.busy, false)
answer = { status: 401, body: {} }
await panel.load()
assert.equal(signedOut, 1)

const decodeEntities = (value) => value.replaceAll("&amp;", "&")
compile(NavModelMapsPanel.template, { decodeEntities })
compile(NavigationPage.template, { decodeEntities })
assert.ok(NavigationPage.components.NavModelMapsPanel)
