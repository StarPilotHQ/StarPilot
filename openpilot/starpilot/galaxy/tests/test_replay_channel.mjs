import assert from "node:assert/strict"
import { ReplayChannel, RELAY_ALLOWANCE_USED, loadFootage } from "../web/js/replay-channel.js"
import { CameraViewer } from "../web/js/camera-viewer.js"
import { ReplayClient, ReplayViewer } from "../web/js/replay.js"
import { RouteWorkspace } from "../web/js/route-workspace.js"
import { LocalRecordingsPage } from "../web/js/record-history.js"

class Channel {
  constructor(label, options) { Object.assign(this, { label, options, readyState: "connecting", sent: [], listeners: {} }) }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener) }
  open() { this.readyState = "open"; for (const listener of this.listeners.open || []) listener() }
  send(message) { this.sent.push(JSON.parse(message)) }
  close() { this.readyState = "closed" }
  deliver(data) { this.onmessage({ data }) }
}
class Peer {
  constructor(config) { this.config = config; this.iceGatheringState = "complete"; peers.push(this) }
  createDataChannel(label, options) { return this.channel = new Channel(label, options) }
  async createOffer() { return { type: "offer", sdp: "v=0 offer" } }
  async setLocalDescription(description) { this.localDescription = description }
  async setRemoteDescription(description) { this.remoteDescription = description; queueMicrotask(() => this.channel.open()) }
  addEventListener() {}
  async getStats() { return new Map() }
  close() { this.closed = true }
}
const peers = [], requests = [], states = []
const replies = { "./api/cameras/live/ice": { iceServers: [{ urls: ["stun:x"] }, { urls: ["turn:y"], username: "u", credential: "c" }], relay: true },
  "./api/replay/channel": { sdp: "v=0 answer", type: "answer" } }
const fetcher = async (url, options) => { requests.push([url, JSON.parse(options.body)]); return { status: 200, ok: true, json: async () => replies[url] } }
const channel = new ReplayChannel({ publish: state => states.push(state), fetcher, createPeer: config => new Peer(config) })
const url = id => `./api/replay/media?sessionId=${"a".repeat(32)}&clientId=${"b".repeat(32)}&epoch=3&sequence=${id}`
const settle = () => new Promise(resolve => setTimeout(resolve))
const until = async check => { for (let i = 0; i < 100 && !check(); i++) await settle(); assert.ok(check()) }

// The video asks over the data channel, never through Galaxy's media URL.
const first = channel.fetch(url(5))
await until(() => peers[0]?.channel?.sent.length === 1)
assert.deepEqual(requests.map(([path]) => path), ["./api/cameras/live/ice", "./api/replay/channel"])
assert.deepEqual(requests[1][1], { sdp: "v=0 offer" })
assert.equal(peers[0].config.iceServers.length, 2)
assert.equal(peers[0].config.iceTransportPolicy, "relay")
assert.deepEqual(requests[0][1], { relay: true })
assert.deepEqual([peers[0].channel.label, peers[0].channel.options], ["replay", { ordered: true }])
assert.deepEqual(peers[0].channel.sent, [{ id: 1, sessionId: "a".repeat(32), clientId: "b".repeat(32), epoch: 3, sequence: 5 }])
const wire = peers[0].channel
wire.deliver(JSON.stringify({ id: 1, status: 200, epoch: 3, next: 9, length: 5 }))
wire.deliver(new Uint8Array([1, 2, 3]).buffer)
wire.deliver(new Uint8Array([4, 5]).buffer)
const response = await first
assert.equal(response.status, 200)
assert.equal(response.headers.get("Content-Type"), "video/mp4")
assert.equal(response.headers.get("Content-Length"), "5")
assert.equal(response.headers.get("X-Replay-Epoch"), "3")
assert.equal(response.headers.get("X-Replay-Next-Sequence"), "9")
assert.deepEqual([...new Uint8Array(await response.arrayBuffer())], [1, 2, 3, 4, 5])

// A request given up on still has its late bytes read and dropped, so they aren't taken for the next answer.
const controller = new AbortController()
const abandoned = channel.fetch(url(9), { signal: controller.signal })
await until(() => wire.sent.length === 2)
controller.abort()
await assert.rejects(abandoned, { name: "AbortError" })
const next = channel.fetch(url(9))
await until(() => wire.sent.length === 3)
wire.deliver(JSON.stringify({ id: 2, status: 200, epoch: 3, next: 10, length: 2 }))
wire.deliver(new Uint8Array([7, 7]).buffer)
wire.deliver(JSON.stringify({ id: 3, status: 202 }))
assert.equal((await next).status, 202)
const failed = channel.fetch(url(10))
await until(() => wire.sent.length === 4)
wire.deliver(JSON.stringify({ id: 4, status: 409, error: "Replay video changed; reconnect the video", code: "media_evicted" }))
assert.deepEqual(await (await failed).json(), { error: "Replay video changed; reconnect the video", code: "media_evicted" })

// The comma ends relayed video once this month's allowance is used.
const pending = channel.fetch(url(10))
await until(() => wire.sent.length === 5)
wire.deliver(JSON.stringify({ type: "disconnect", reason: "relay_allowance" }))
await assert.rejects(pending, { message: RELAY_ALLOWANCE_USED })
assert.equal(states.at(-1).videoPath, "")
assert.ok(states.some(state => state.relayError === RELAY_ALLOWANCE_USED))
assert.ok(peers[0].closed)

// A signed-out viewer gets the same 401 the HTTP path gives.
const signedOut = new ReplayChannel({ fetcher: async () => ({ status: 401, ok: false, json: async () => ({}) }), createPeer: config => new Peer(config) })
assert.equal((await signedOut.fetch(url(0))).status, 401)

// The replay client takes its video from the channel when one is given.
const media = { calls: [], async fetch(path) { this.calls.push(path); return new Response(null, { status: 202 }) } }
const client = new ReplayClient({ publish: () => {}, unauthorized: () => {}, video: () => null, media, mediaTimeout: 20000,
  fetcher: () => { throw new Error("video must not use the Galaxy fetch") }, later: () => 0, cancelTimer: () => {} })
Object.assign(client, { active: true, mediaGeneration: 1, sequence: 0, buffer: { buffered: { length: 0 } }, source: { readyState: "open" } })
client.bufferAhead = () => 0
await client.loadMedia(1, "a".repeat(32), 3)
assert.equal(media.calls.length, 1)
assert.match(media.calls[0], /^\.\/api\/replay\/media\?sessionId=a{32}&clientId=[a-f0-9]{32}&epoch=3&sequence=0$/)

for (const viewer of [CameraViewer, ReplayViewer]) {
  for (const videoPath of ["lan", "direct"]) assert.equal(viewer.computed.pathLabel.call({ videoPath }), "Direct over the network")
}

// Away from home: footage and replay, no file downloads, and a link to set up the relay.
assert.equal(RouteWorkspace.data.call({ remote: true, initialMode: "footage" }).viewMode, "footage")
assert.equal(RouteWorkspace.data.call({ remote: true, initialMode: "footage" }).camera, "qcamera")
assert.match(RouteWorkspace.template, /v-else-if="viewMode === 'replay' \|\| cameras.length"/)
assert.match(LocalRecordingsPage.template, /go\('\/cameras\/live'\)"><i class="bi bi-cloud" aria-hidden="true"><\/i>Set up relay/)
const page = { relay: { usage: { bytes: 2.5e9, cap: 998e9 } } }
assert.deepEqual(LocalRecordingsPage.computed.relayUsage.call(page), { used: false, label: "2.50 of 998 GB" })
page.relay.usage.bytes = 998e9
assert.equal(LocalRecordingsPage.computed.relayUsage.call(page).used, true)

// Footage away from home loads in batches over the channel and resumes after a busy answer.
{
  const file = new Uint8Array(2500).map((_, i) => i % 251)
  const asked = [], progress = []
  let busy = 1
  const fake = { footage: async (segment, camera, offset) => {
    asked.push([segment, camera, offset])
    if (busy-- > 0) return new Response(JSON.stringify({ error: "busy" }), { status: 503 })
    const part = file.slice(offset, offset + 1000)
    return new Response(part, { status: 200, headers: { "X-Footage-Size": String(file.length) } })
  } }
  const blob = await loadFootage(fake, "route--0", "fcamera", { progress: (received, size) => progress.push([received, size]), later: async () => {} })
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), file)
  assert.equal(blob.type, "video/mp4")
  assert.deepEqual(asked.map(row => row[2]), [0, 0, 1000, 2000])
  assert.deepEqual(progress, [[1000, 2500], [2000, 2500], [2500, 2500]])
  const missing = { footage: async () => new Response(JSON.stringify({ error: "This camera is not saved for this segment." }), { status: 404 }) }
  await assert.rejects(loadFootage(missing, "route--0", "fcamera"), /not saved/)
  let size = 2000
  const changed = { footage: async () => new Response(new Uint8Array(1000), { status: 200, headers: { "X-Footage-Size": String(size++) } }) }
  await assert.rejects(loadFootage(changed, "route--0", "fcamera"), /recording changed/)
  let stalled
  const silent = { footage: (segment, camera, offset, signal) => new Promise((_, reject) => { stalled = signal; signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))) }) }
  await assert.rejects(loadFootage(silent, "route--0", "fcamera", { timeout: 5 }), /stopped arriving/)
  assert.equal(stalled.aborted, true)
  const outer = new AbortController()
  const leaving = loadFootage(silent, "route--0", "fcamera", { signal: outer.signal })
  outer.abort()
  await assert.rejects(leaving, { name: "AbortError" })
}

// The footage request goes over the replay channel with its own type.
{
  const footageChannel = new ReplayChannel({ publish: () => {}, fetcher, createPeer: config => new Peer(config) })
  const pending = footageChannel.footage("route--0", "qcamera", 0)
  await until(() => peers.at(-1)?.channel?.sent.length === 1)
  const sent = peers.at(-1).channel
  assert.deepEqual(sent.sent[0], { id: 1, type: "footage", segment: "route--0", camera: "qcamera", offset: 0 })
  sent.deliver(JSON.stringify({ id: 1, status: 200, size: 3, length: 3 }))
  sent.deliver(new Uint8Array([1, 2, 3]).buffer)
  const response = await pending
  assert.equal(response.headers.get("X-Footage-Size"), "3")
  assert.deepEqual([...new Uint8Array(await response.arrayBuffer())], [1, 2, 3])
  footageChannel.close()
}

// Away from home, footage waits for a tap and shows which path the video takes.
assert.ok(CameraViewer.template.includes("Footage loads from the comma"))
assert.match(CameraViewer.template, /gx-live__badge gx-video-path/)
assert.match(ReplayViewer.template, /gx-live__badge gx-video-path/)
assert.doesNotMatch(RouteWorkspace.template, /remote \|\| changingMode/)

// Hiding the page pauses remote footage but keeps the loaded file, so returning doesn't spend relay data again.
{
  const viewer = { remote: true, hidden: true, segment: { segmentName: "route--0", files: { qcamera: true } }, camera: "qcamera" }
  assert.equal(CameraViewer.computed.source.call(viewer), "route--0/qcamera")
  assert.equal(CameraViewer.computed.source.call({ ...viewer, remote: false }), null)
}

// The hosted page can still reach a nearby comma without TURN credentials.
{
  const published = []
  const noRelay = new ReplayChannel({ publish: state => published.push(state), createPeer: config => new Peer(config),
    fetcher: async (url, options) => url.endsWith("/ice") ? { status: 409, ok: false, json: async () => ({ error: "Set up relay" }) } : fetcher(url, options) })
  await noRelay.connect()
  assert.deepEqual(noRelay.peer.config.iceServers, [])
  assert.equal(published[0].relayError, "")
  noRelay.close()
  noRelay.fetcher = async () => ({ status: 409, ok: false, json: async () => ({ error: "Set up relay" }) })
  await assert.rejects(noRelay.connect(), /Set up relay/)
  assert.equal(published.at(-1).relayError, "Set up relay")
  noRelay.close()
  assert.ok(CameraViewer.template.includes('href="#/cameras/live">Relay settings'))
}

{
  const originalFetch = globalThis.fetch, originalPeer = globalThis.RTCPeerConnection
  const workspace = { ...RouteWorkspace.data.call({ remote: true }), ...RouteWorkspace.methods }
  const paths = []
  let relay = true, reachable = false
  globalThis.fetch = async path => {
    paths.push(path)
    if (path === "./api/cameras/live") return Response.json({ relay })
    assert.equal(path, "./api/replay/channel")
    return reachable ? Response.json(replies[path]) : Response.json({ error: "No LAN" }, { status: 409 })
  }
  globalThis.RTCPeerConnection = Peer
  try {
    assert.equal(workspace.videoAccess, "checking")
    await workspace.checkVideoAccess()
    assert.equal(workspace.videoAccess, "ready")
    assert.deepEqual(paths, ["./api/cameras/live", "./api/replay/channel"])
    assert.equal(workspace.videoLan, false)
    relay = false
    await workspace.checkVideoAccess()
    assert.equal(workspace.videoAccess, "unreachable")
    assert.ok(peers.at(-1).closed)
    reachable = true
    await workspace.checkVideoAccess()
    assert.equal(workspace.videoAccess, "ready")
    assert.equal(workspace.videoLan, true)
    assert.deepEqual(peers.at(-1).config.iceServers, [])
    assert.deepEqual(peers.at(-1).channel.sent, [])
    assert.ok(peers.at(-1).closed)
    assert.equal(RouteWorkspace.data.call({ remote: false }).videoAccess, "ready")
  } finally {
    globalThis.fetch = originalFetch
    globalThis.RTCPeerConnection = originalPeer
  }
}

{
  class SilentPeer extends Peer {
    async setRemoteDescription() {}
  }
  const probe = new ReplayChannel({ fetcher, createPeer: config => new SilentPeer(config),
    later: (fn, delay) => { assert.equal(delay, 1500); queueMicrotask(fn) } })
  await assert.rejects(probe.openPeer([], { probe: true }), /couldn't connect/)
  assert.deepEqual(probe.channel.sent, [])
  probe.close()
}

{
  const direct = new ReplayChannel({ lan: true, fetcher, createPeer: config => new Peer(config) })
  requests.length = 0
  await direct.connect()
  assert.deepEqual(requests.map(([path]) => path), ["./api/replay/channel"])
  assert.deepEqual(peers.at(-1).config.iceServers, [])
  direct.close()
}
