import assert from "node:assert/strict"
import { CarplayGuidance, MAX_FILE, base64, connectionLog, validCarplay } from "../web/js/carplay-guidance.js"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"

assert.equal(typeof compile(CarplayGuidance.template, { decodeEntities: raw => raw }), "function")
const status = { enabled: false, running: false, files: "missing", filesError: "", hotspot: "off", now: null, lastConnection: null }
assert(validCarplay(status))
assert(!validCarplay({ ...status, files: "maybe" }))
assert(!validCarplay({ ...status, now: { state: "connected" } }))
assert.equal(base64(new Uint8Array([0, 255, 16])), "AP8Q")

const live = { state: "connected", detail: "", stages: [[0, "bluetooth connected"]], refused: [{ link: "bluetooth", parameters: ["24.3"] }],
  sourceApp: "Maps", sourceSupportsGuidance: true }
assert.equal(connectionLog(live), "Result: connected\nApp: Maps\nApp sends turns: yes\n0s  bluetooth connected\nRefused on bluetooth: 24.3")
assert.equal(connectionLog(null), "")

const calls = [], events = []
let reply = status
globalThis.fetch = async (url, options) => {
  calls.push({ url, ...options })
  return { ok: !reply.error, status: reply.error ? 400 : 200, json: async () => reply }
}
const page = Object.assign(CarplayGuidance.data(), { mode: "local", unauthorized() {}, phoneDirections: false, data: status, available: true,
  $emit: name => events.push(name) }, CarplayGuidance.methods)
const file = (name, bytes) => ({ target: { files: [{ name, size: bytes.length, arrayBuffer: async () => new Uint8Array(bytes).buffer }], value: name } })

await page.choose(file("big.key", new Uint8Array(MAX_FILE + 1)), "key")
assert.match(page.error, /too big/)
await page.choose(file("a.key", [1, 2]), "key")
await page.save()
assert.equal(calls.length, 0)
await page.choose(file("a.p7b", [3]), "certificate")
reply = { error: "The certificate does not belong to the key" }
await page.save()
assert.equal(page.error, reply.error)
assert.equal(page.key.name, "a.key")
reply = { ...status, files: "saved" }
await page.save()
assert.deepEqual(JSON.parse(calls.at(-1).body), { action: "save", key: "AQI=", certificate: "Aw==" })
assert.equal(page.key, null)
assert.equal(page.saved, true)
reply = { ...reply, enabled: true }
await page.toggle({ target: {} })
assert.deepEqual(events, ["use-phone"])
reply = { ...reply, enabled: false }
await page.toggle({ target: {} })
assert.deepEqual(events, ["use-phone"])
console.log("CarPlay setup: status validation, file checks, write-only save, enable and connection details passed")
