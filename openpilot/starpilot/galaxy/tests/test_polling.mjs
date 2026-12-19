import assert from "node:assert/strict"
import { PollTimer } from "../web/js/polling.js"

const timers = new Map()
let next = 0, reads = 0, finish
const poller = new PollTimer({ read: () => { reads++; return new Promise(resolve => { finish = resolve }) },
  later: fn => { timers.set(++next, fn); return next }, cancel: id => timers.delete(id) })
poller.start()
const retired = [...timers.values()][0]
poller.stop(); poller.start()
await retired()
assert.equal(reads, 0, "a retired callback must not read after restart")
const [id, tick] = [...timers.entries()][0]
timers.delete(id)
const running = tick()
assert.equal(reads, 1)
assert.equal(timers.size, 0, "polls do not overlap an outstanding read")
poller.stop(); poller.start()
finish(); await running
assert.equal(timers.size, 1, "a retired read must not create another polling loop")
poller.stop()
assert.equal(timers.size, 0)
console.log("Polling lifecycle: stale callbacks, single flight and stop/restart passed")

const { SnapshotFeed } = await import("../web/js/snapshot-feed.js")
class TestFeed extends SnapshotFeed {
  static endpoint = "./snapshot"
  static subject = "test data"
  static valid = data => data.value === 1
}
const pendingTimers = new Map(), states = []
let timerId = 0, requests = 0
const feed = new TestFeed({
  publish: state => states.push(state),
  later: (fn, delay) => { pendingTimers.set(++timerId, { fn, delay }); return timerId },
  cancelTimer: id => pendingTimers.delete(id),
  fetcher: async () => {
    requests++
    if (requests === 1) return { ok: true, json: async () => ({ value: 1 }) }
    if (requests === 2) return { ok: true, json: () => new Promise(() => {}) }
    return { ok: true, json: async () => ({ value: 1 }) }
  },
})
function fire(delay) {
  const [id, { fn }] = [...pendingTimers].find(([, value]) => value.delay === delay)
  pendingTimers.delete(id)
  return fn()
}
await feed.start()
const hungPoll = fire(10000)
await Promise.resolve()
fire(4000)
await hungPoll
assert.equal(states.at(-1).status, "unavailable")
await fire(10000)
assert.equal(states.at(-1).status, "ready", "a hung response body must not stop subsequent polls")
assert.equal(requests, 3)
feed.stop()
