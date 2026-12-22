import assert from "node:assert/strict"

const focused = [], classes = new Map()
const row = id => {
  classes.set(id, new Set())
  return {
    id, offsetParent: {}, offsetWidth: 1, getClientRects: () => [1], closest: () => null, querySelector: () => null,
    getBoundingClientRect: () => ({ top: 200, bottom: 260 }), hasAttribute: () => true, focus: () => focused.push(id),
    classList: { add: name => classes.get(id).add(name), remove: name => classes.get(id).delete(name) },
  }
}
const rows = { first: row("first"), second: row("second") }
globalThis.window = { innerHeight: 800, addEventListener() {}, location: { hash: "#/settings/slc", pathname: "/", search: "" } }
globalThis.location = window.location
const { route } = await import("../web/js/route-state.js")
const { goToSetting } = await import("../web/js/alpha-why.js")
globalThis.document = {
  addEventListener() {}, querySelector: () => null,
  querySelectorAll: selector => selector === ".gx-row--found" ? Object.values(rows).filter(item => classes.get(item.id).has("gx-row--found"))
    : Object.values(rows).filter(item => selector.includes(`"${item.id}"`)),
}

const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

goToSetting("first", route.path)
await wait(120)
goToSetting("second", route.path)
await wait(500)
assert.deepEqual(focused, ["first", "second"], "a newer jump replaces the one still running")
assert.deepEqual([...classes].map(([id, names]) => [id, names.size]), [["first", 0], ["second", 1]], "only the newest setting flashes")
await wait(1300)
assert.equal(classes.get("second").size, 0)
console.log("Setting jump checks passed")
