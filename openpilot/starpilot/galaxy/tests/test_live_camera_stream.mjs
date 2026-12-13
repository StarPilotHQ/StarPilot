import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { LiveCameraStream, LiveCameraPage, connectionPath, privateAddress } from "../web/js/live-camera.js"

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
assert.ok(catalog.tools.find((tool) => tool.path === "/cameras").children.some((tool) => tool.path === "/cameras/live"))
const page = { mode: "local", bluetooth: null, relayOnly: true, unauthorized() {},
  live: { fetcher: async () => ({ status: 200, ok: true, json: async () => ({ relay: false, parked: true }) }) } }
await LiveCameraPage.methods.refresh.call(page)
assert.equal(page.relayOnly, false)
assert.equal(LiveCameraPage.computed.statusLabel.call({ path: "" }), "Live")
console.log("live camera ok")
