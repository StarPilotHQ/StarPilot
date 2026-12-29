import assert from "node:assert/strict"
import { ModulePanels } from "../web/js/zerog-panels.js"

const panel = () => {
  const vm = { ...ModulePanels.data(), surface: "galaxy.home" }
  for (const [name, method] of Object.entries(ModulePanels.methods)) vm[name] = method.bind(vm)
  return vm
}

const timers = new Map()
globalThis.document = { hidden: false }
globalThis.setTimeout = (fn, ms) => { timers.set(fn, ms); return fn }
globalThis.clearTimeout = fn => timers.delete(fn)
async function tick() {
  assert.equal(timers.size, 1)
  const [fn] = timers.keys()
  timers.delete(fn)
  await fn()
}
const live = { parked: true, panels: [{ dynamic: true, views: [{ surface: "galaxy.home" }] }] }
const calls = []
let response
globalThis.fetch = async (url, options) => {
  calls.push(options.method || "GET")
  return Response.json(response || live, { status: response?.status || 200 })
}

const vm = panel()
await ModulePanels.mounted.call(vm)
assert.equal(vm.items.length, 1)
response = { status: 503 }
await tick()
assert.equal(vm.parked, false)
assert.deepEqual(vm.items, [])
document.hidden = true
await tick()
assert.equal(calls.length, 2)
document.hidden = false
response = null
await tick()
assert.equal(vm.parked, true)
assert.equal(vm.items.length, 1)
response = { status: 401 }
await tick()
assert.equal(vm.parked, false)
assert.equal(timers.size, 0)
assert.deepEqual(calls, ["GET", "GET", "GET", "GET"])

const closed = panel()
let finish
globalThis.fetch = () => new Promise(resolve => { finish = resolve })
const pending = ModulePanels.mounted.call(closed)
ModulePanels.beforeUnmount.call(closed)
finish(Response.json(live))
await pending
assert.equal(timers.size, 0)
assert.deepEqual(closed.items, [])

const fixed = panel()
globalThis.fetch = async () => Response.json({ ...live, panels: [{ dynamic: false, views: [] }] })
await ModulePanels.mounted.call(fixed)
assert.equal(timers.size, 0)

const detail = panel()
const service = { manifest: "one", views: [{ id: "details", page: "detail", action: "reset" }], dynamic: true, status: { ready: true } }
globalThis.fetch = async () => Response.json({ parked: true, panels: [service] })
await ModulePanels.mounted.call(detail)
detail.focus = "one/details"
detail.parked = true
const actions = []
detail.read = async (path, body) => {
  actions.push([path, body?.action])
  if (!body) return { revision: "now" }
  return { message: "Action queued." }
}
await detail.send(service, "reset")
assert.deepEqual(actions, [["?revision=1", undefined], ["", "serviceAction"]])
assert.equal(detail.message, "Action queued.")
detail.read = async (path, body) => {
  assert.ok(!body)
  detail.parked = false
  return { revision: "next" }
}
await detail.send(service, "reset")
assert.equal(detail.error, "")
assert.equal(detail.message, "")
detail.read = async () => ({ parked: true, panels: [] })
await detail.refresh()
assert.equal(detail.focus, "")
assert.equal(timers.size, 0)
ModulePanels.beforeUnmount.call(detail)
