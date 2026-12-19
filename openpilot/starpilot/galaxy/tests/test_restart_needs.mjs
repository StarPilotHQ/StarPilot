import assert from "node:assert/strict"
import { restartNeeds, refreshRestartNeeds, RestartNeeds, restartLines } from "../web/js/restart-needs.js"

const car = { key: "TeslaCoopSteering", kind: "car", label: "Co-op steering" }
const comma = { key: "TeslaWakeOnCAN", kind: "comma", label: "Wake comma with Tesla" }
const both = [comma, car]
assert.deepEqual(restartLines(both, true).map(line => line.kind), ["car", "comma"])
assert.deepEqual(restartLines(both, false).map(line => line.kind), ["comma"])

const alpha = { key: "AlphaLongitudinalEnabled", kind: "car", label: "Alpha Longitudinal" }
assert.deepEqual(restartLines([car, alpha], true)[0].items, [car, alpha])
for (const state of [false, null]) {
  const lines = restartLines([car, alpha, comma], state)
  assert.deepEqual(lines[0], { kind: "car", title: "Applies at the next car start", items: [alpha] })
  assert.deepEqual(lines[1].items, [comma])
}

const requests = []
const reply = data => ({ ok: true, json: async () => data })
globalThis.fetch = (url, options) => new Promise(resolve => requests.push({ url, options, resolve }))
const first = refreshRestartNeeds()
const second = refreshRestartNeeds()
requests[0].resolve(reply({ items: [car], carOn: true }))
await new Promise(resolve => setImmediate(resolve))
assert.equal(requests.length, 2)
assert.equal(restartNeeds.items.length, 0, "skip superseded reads")
requests[1].resolve(reply({ items: both, carOn: false }))
await Promise.all([first, second])
const vm = RestartNeeds.data()
for (const [key, get] of Object.entries(RestartNeeds.computed)) Object.defineProperty(vm, key, { get: get.bind(vm) })
const restart = RestartNeeds.methods.restart.bind(vm)
assert.equal(vm.canRestart, true)
await restart()
assert.equal(requests.length, 2, "no POST without confirmation")
vm.confirming = true
for (const flag of [true, undefined, "false"]) {
  const request = refreshRestartNeeds()
  requests.at(-1).resolve(reply({ items: both, carOn: flag }))
  await request
  assert.equal(vm.canRestart, false)
  await restart()
  assert.equal(requests.at(-1).url, "./api/settings/restart-needs")
}
RestartNeeds.watch.canRestart.call(vm, false)
assert.equal(vm.confirming, false)
restartNeeds.carOn = false
vm.confirming = true
const pending = restart()
await restart()
assert.equal(requests.filter(r => r.options.method === "POST").length, 1)
assert.equal(requests.at(-1).url, "./api/software/action")
assert.deepEqual(JSON.parse(requests.at(-1).options.body), { action: "restart", confirmed: true })
requests.at(-1).resolve(reply({ restartRequested: true }))
// Run the check for a comma that never restarted at once, instead of after its real wait.
const realTimeout = globalThis.setTimeout
let check = null
globalThis.setTimeout = fn => { check = fn; return 0 }
await pending
assert.equal(vm.restartState, "requested")
const unreachable = check()
requests.at(-1).resolve({ ok: false, status: 503, json: async () => ({}) })
await unreachable
assert.equal(vm.restartState, "requested", "keep waiting while the comma cannot be reached")
const stillOn = check()
globalThis.setTimeout = realTimeout
requests.at(-1).resolve(reply({ items: both, carOn: false }))
await stillOn
assert.equal(vm.restartState, "")
assert.match(vm.error, /has not restarted/)
assert.equal(vm.canRestart, true, "offer the restart again")
vm.restartState = "requested"
restartNeeds.items = [car]
RestartNeeds.watch.hasComma.call(vm, vm.hasComma)
assert.equal(vm.restartState, "")
restartNeeds.items = [comma]
assert.equal(vm.canRestart, true, "a later reminder has its own confirmation")
const offline = refreshRestartNeeds()
requests.at(-1).resolve({ ok: false, status: 503, json: async () => ({}) })
await offline
assert.equal(vm.canRestart, false)
assert.equal(vm.hasComma, true)
