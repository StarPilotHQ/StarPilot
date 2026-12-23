import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { LiveCameraStream, LiveCameraPage, connectionPath, gathered, privateAddress } from "../web/js/live-camera.js"

assert.ok(privateAddress("192.168.1.4") && privateAddress("172.31.254.9") && privateAddress("fd12:3456::1"))
assert.ok(!privateAddress("8.8.8.8") && !privateAddress("2607:f8b0::1") && !privateAddress(""))

const stats = (local, remote) => {
  const map = new Map([["t", { type: "transport", selectedCandidatePairId: "p" }], ["p", { type: "candidate-pair", localCandidateId: "l", remoteCandidateId: "r" }],
    ["l", { type: "local-candidate", ...local }], ["r", { type: "remote-candidate", ...remote }]])
  return { getStats: async () => map }
}
assert.equal(await connectionPath(stats({ candidateType: "relay" }, { candidateType: "host", address: "192.168.1.4" })), "relay")
assert.equal(await connectionPath(stats({ candidateType: "host" }, { candidateType: "host", address: "192.168.1.4" })), "lan")
assert.equal(await connectionPath(stats({ candidateType: "host" }, { candidateType: "host", address: "2607:f8b0::1" })), "direct")
assert.equal(await connectionPath(stats({ candidateType: "srflx" }, { candidateType: "prflx", address: "100.64.1.1" })), "direct")

class Peer {
  constructor(config) { this.config = config; this.iceGatheringState = "complete"; this.connectionState = "new"; peers.push(this) }
  addTransceiver(kind, options) { this.transceiver = [kind, options] }
  async createOffer() { return { type: "offer", sdp: "v=0 offer" } }
  async setLocalDescription(description) { this.localDescription = description }
  async setRemoteDescription(description) { this.remoteDescription = description }
  addEventListener() {}
  removeEventListener() {}
  close() { this.closed = true }
}
const peers = [], requests = [], states = []
const replies = { "./api/cameras/live/ice": { iceServers: [{ urls: ["stun:x"] }], relay: false }, "./api/cameras/live/offer": { sdp: "v=0 answer", type: "answer" } }
const fetcher = async (url, options) => { requests.push([url, JSON.parse(options.body)]); return { status: 200, ok: true, json: async () => replies[url] } }
const live = new LiveCameraStream({ publish: (state) => states.push(state), unauthorized: () => states.push("unauthorized"), fetcher, createPeer: (config) => new Peer(config) })
await live.start()
assert.deepEqual(requests.map(([url]) => url), ["./api/cameras/live/ice", "./api/cameras/live/offer"])
assert.deepEqual(requests[1][1], { sdp: "v=0 offer", camera: "driver" })
assert.deepEqual(peers[0].transceiver, ["video", { direction: "recvonly" }])
assert.equal(peers[0].config.iceTransportPolicy, "all")
assert.deepEqual(peers[0].remoteDescription, { type: "answer", sdp: "v=0 answer" })
peers[0].getStats = stats({ candidateType: "relay" }, { candidateType: "host" }).getStats
peers[0].connectionState = "connected"
peers[0].onconnectionstatechange()
await new Promise((resolve) => setTimeout(resolve))
assert.equal(states.at(-1).path, "relay")
peers[0].getStats = async () => new Map()
peers[0].onconnectionstatechange()
await new Promise((resolve) => setTimeout(resolve))
assert.equal(states.at(-1).path, "")
live.wasLive = false
peers[0].connectionState = "failed"
peers[0].onconnectionstatechange()
assert.match(states.at(-1).error, /on the comma's network/)
assert.ok(peers[0].closed)

requests.length = 0
await live.start({ relayOnly: true })
assert.equal(requests.length, 1)
assert.deepEqual(requests[0][1], { relay: true })
assert.match(states.at(-1).error, /Cloudflare relay first/)

assert.deepEqual(LiveCameraPage.data().cameras.map((option) => option.id), ["driver", "road", "wideRoad"])
assert.match(LiveCameraPage.template, /dash\.cloudflare\.com\/sign-up/)
assert.match(LiveCameraPage.template, /your own Cloudflare account, never through the Galaxy tunnel/)
assert.match(LiveCameraPage.template, /dash\.cloudflare\.com\/\?to=\/:account\/realtime\/turn/)
const app = readFileSync(new URL("../web/js/app.js", import.meta.url), "utf8")
assert.match(app, /LiveCameraPage v-else-if="route\.path === '\/cameras\/live'"/)
const catalog = JSON.parse(readFileSync(new URL("../web/data/catalog.json", import.meta.url), "utf8"))
assert.ok(catalog.tools.find((tool) => tool.path === "/controls/category/cameras").children.some((tool) => tool.path === "/cameras/live"))
const page = { ...LiveCameraPage.methods, mode: "local", bluetooth: null, relayOnly: true, unauthorized() {},
  live: { checkLan: async () => false, fetcher: async () => ({ status: 200, ok: true, json: async () => ({ relay: false, parked: true, directLocal: false }) }) } }
await LiveCameraPage.methods.refresh.call(page)
assert.equal(page.relayOnly, false)
assert.equal(LiveCameraPage.computed.statusLabel.call({ path: "" }), "Live")
assert.match(LiveCameraPage.template, /gx-live__badge gx-video-path/)
const canWatch = () => LiveCameraPage.computed.canWatch.call(page)
assert.equal(canWatch(), false)
assert.match(page.loadError, /Join your comma/)
assert.doesNotMatch(LiveCameraPage.computed.placeholder.call(page), /Press Watch/)
const info = { parked: true, directLocal: true, relay: false }
const checks = []
let sdp = "v=0", nearby = false
page.live = new LiveCameraStream({
  fetcher: async (url, options) => {
    checks.push(url)
    if (url === "./api/cameras/live") return Response.json(info)
    if (url === "./api/replay/channel") return nearby ? Response.json({ sdp: "answer" }) : Response.json({}, { status: 409 })
    if (url === "./api/cameras/live/offer") return Response.json({ sdp: "video answer" })
    assert.equal(url, "./api/cameras/live/ice")
    return Response.json({ relay: true, iceServers: [] })
  },
  createPeer: config => {
    const peer = new Peer(config)
    peer.createOffer = async () => ({ type: "offer", sdp })
    peer.createDataChannel = () => ({ readyState: "open", close() {} })
    return peer
  },
})
await page.refresh()
assert.equal(canWatch(), true)
info.parked = false
await page.refresh()
assert.equal(canWatch(), false)
assert.match(LiveCameraPage.computed.placeholder.call(page), /vehicle off/)
assert.deepEqual(checks, ["./api/cameras/live", "./api/cameras/live"])
Object.assign(info, { parked: true, directLocal: false, relay: true })
const pending = page.refresh()
assert.equal(canWatch(), false)
assert.match(LiveCameraPage.computed.placeholder.call(page), /Checking video connection/)
await pending
assert.equal(canWatch(), false)
assert.match(page.loadError, /Couldn't reach/)
assert.equal(peers.at(-1).closed, true)
sdp = "v=0\r\na=candidate:1 1 udp 1 203.0.113.1 1234 typ relay\r\n"
await page.refresh()
assert.equal(canWatch(), true)
assert.equal(peers.at(-1).config.iceTransportPolicy, "relay")
assert.equal(peers.at(-1).closed, true)
assert.ok(!checks.includes("./api/cameras/live/offer"))
page.live.publish = state => states.push(state)
await page.live.start()
assert.equal(peers.at(-1).config.iceTransportPolicy, "relay")
assert.equal(states.at(-1).status, "connecting")
assert.equal(checks.at(-1), "./api/cameras/live/offer")
page.live.stop()
sdp = "v=0"
checks.length = 0
await page.live.start()
assert.deepEqual(checks, ["./api/cameras/live/ice"])
assert.match(states.at(-1).error, /Couldn't reach the Cloudflare relay/)
nearby = true
info.relay = false
checks.length = 0
await page.refresh()
assert.equal(canWatch(), true)
assert.equal(page.lan, true)
assert.deepEqual(checks, ["./api/cameras/live", "./api/replay/channel"])
assert.ok(peers.at(-1).closed)
page.live.publish = () => {}
await page.live.start({ lan: page.lan })
assert.deepEqual(checks, ["./api/cameras/live", "./api/replay/channel", "./api/cameras/live/offer"])
assert.deepEqual(peers.at(-1).config.iceServers, [])
page.live.stop()
for (const path of ["lan", "direct"]) assert.equal(LiveCameraPage.computed.statusLabel.call({ path }), "Live · Direct over the network")
page.live.fetcher = async () => Response.json({}, { status: 503 })
await page.refresh()
assert.equal(canWatch(), false)
{
  const listeners = new Map()
  const peer = { iceGatheringState: "gathering", localDescription: { sdp: "v=0" },
    addEventListener: (name, fn) => listeners.set(name, fn), removeEventListener: name => listeners.delete(name) }
  const ready = gathered(peer, 5000, true)
  peer.localDescription.sdp += "\r\na=candidate:1 1 udp 1 203.0.113.1 1234 typ relay\r\n"
  listeners.get("icecandidate")()
  assert.equal(listeners.size, 0)
  await ready
}
console.log("live camera ok")
