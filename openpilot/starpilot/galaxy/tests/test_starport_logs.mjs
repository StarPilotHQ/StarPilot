import assert from "node:assert/strict"
import { StarPortLogsFeed, BUNDLE_URL, fileUrl, outcomeLabel, view3dTitle } from "../web/js/starport-logs.js"

const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve() }
function fixture() {
  const requests = [], states = []
  let unauthorized = 0
  const feed = new StarPortLogsFeed({ publish: (state) => states.push(state), unauthorized: () => { unauthorized++ },
    fetcher: (url, options) => new Promise((resolve) => requests.push({ url, signal: options.signal, resolve })) })
  const reply = async (index, body, status = 200) => {
    requests[index].resolve({ ok: status === 200, status, json: async () => body })
    await flush()
  }
  return { feed, requests, states, reply, get unauthorized() { return unauthorized } }
}

assert.equal(BUNDLE_URL, "./api/starport/logs/bundle")
assert.equal(fileUrl("session-000002-20261005-094551.jsonl"), "./api/starport/logs/file/session-000002-20261005-094551.jsonl")
assert.equal(fileUrl("a b/c"), "./api/starport/logs/file/a%20b%2Fc")
assert.equal(outcomeLabel("failed: RFCOMM: timed out"), "Failed: RFCOMM: timed out")
assert.equal(outcomeLabel(""), "Unknown")
const started = new Date(Date.UTC(2026, 11, 14, 9, 35, 12)).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })
assert.equal(view3dTitle("view3d-2026-12-14-093512.jsonl", "en-US"), `Started ${started}`)
assert.equal(view3dTitle("view3d-2026-12-14-093512-2.jsonl", "en-US"), `Started ${started}`)
assert.equal(view3dTitle("view3d.1.jsonl"), "view3d.1.jsonl")
assert.equal(view3dTitle("navmodel-2026-12-14-093512.jsonl", "en-US"), `Started ${started}`)

const listing = { schemaVersion: 1, sessions: [{ name: "session-000002-x.jsonl", size: 10, modifiedAt: 100, outcome: "projected", car: "Honda Civic" }],
  others: [{ name: "car_ui.log", size: 5, modifiedAt: 90 }], view3d: [{ name: "view3d-2026-12-14-093512.jsonl", size: 7, modifiedAt: 95 }],
  navModel: [{ name: "navmodel-2026-12-20-123600.jsonl", size: 9, modifiedAt: 96 }] }

const normal = fixture()
normal.feed.start()
assert.equal(normal.requests[0].url, "./api/starport/logs")
assert.equal(normal.states.at(-1).status, "loading")
await normal.reply(0, listing)
assert.equal(normal.states.at(-1).status, "ready")
assert.deepEqual(normal.states.at(-1).sessions, listing.sessions)
assert.deepEqual(normal.states.at(-1).others, listing.others)
assert.deepEqual(normal.states.at(-1).view3d, listing.view3d)
assert.deepEqual(normal.states.at(-1).navModel, listing.navModel)
normal.feed.load()
assert.equal(normal.requests[1].url, "./api/starport/logs")
normal.feed.stop()
assert.equal(normal.requests[1].signal.aborted, true)
assert.deepEqual(normal.states.at(-1).sessions, [])
assert.deepEqual(normal.states.at(-1).view3d, [])
assert.deepEqual(normal.states.at(-1).navModel, [])

const stale = fixture()
stale.feed.start()
stale.feed.load()
await stale.reply(1, listing)
const count = stale.states.length
await stale.reply(0, { schemaVersion: 1, sessions: [], others: [] })
assert.equal(stale.states.length, count)

const revoked = fixture()
revoked.feed.start()
await revoked.reply(0, { error: "Sign in" }, 401)
assert.equal(revoked.unauthorized, 1)
assert.deepEqual(revoked.states.at(-1).sessions, [])

const broken = fixture()
broken.feed.start()
await broken.reply(0, { error: "Android Auto logs are unavailable" }, 503)
assert.equal(broken.states.at(-1).status, "unavailable")
assert.equal(broken.unauthorized, 0)
