import { connectionPath, gathered, post } from "./live-camera.js"

// Replay, footage and Sentry video for viewers away from the comma, over a WebRTC data channel instead of the Galaxy tunnel.
const NO_RELAY = "Away from the comma's network, video goes through your Cloudflare relay. Set it up on the Live Camera page."
export const RELAY_ALLOWANCE_USED = "This month's free relay allowance is used. Route video works again on the 1st, or on the comma's network."

const FOOTAGE_TIMEOUT = 30000

async function footageBatch(channel, segment, camera, offset, signal, timeout) {
  const batch = new AbortController()
  const abort = () => batch.abort()
  signal?.addEventListener("abort", abort, { once: true })
  const timer = setTimeout(abort, timeout)
  try {
    return await channel.footage(segment, camera, offset, batch.signal)
  } catch (error) {
    if (batch.signal.aborted && !signal?.aborted) throw new Error("Footage stopped arriving. Try again.")
    throw error
  } finally { clearTimeout(timer); signal?.removeEventListener("abort", abort) }
}

export async function loadFootage(channel, segment, camera, { signal, progress = () => {}, timeout = FOOTAGE_TIMEOUT,
  later = ms => new Promise(resolve => setTimeout(resolve, ms)) } = {}) {
  const parts = []
  let offset = 0, size = null, retries = 0
  while (size == null || offset < size) {
    const response = await footageBatch(channel, segment, camera, offset, signal, timeout)
    if (response.status === 503 && retries++ < 10) { await later(1000); continue }
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw Object.assign(new Error(body.error || "Footage could not load. Try again."), { status: response.status })
    }
    const total = Number(response.headers.get("X-Footage-Size"))
    if (size != null && total !== size) throw new Error("The recording changed. Refresh the route.")
    size = total
    const part = await response.arrayBuffer()
    if (!part.byteLength) throw new Error("Footage could not load. Try again.")
    parts.push(part)
    offset += part.byteLength
    retries = 0
    progress(offset, size, part)
  }
  return new Blob(parts, { type: "video/mp4" })
}
const CONNECT_TIMEOUT = 15000
const PROBE_TIMEOUT = 1500

const jsonResponse = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })

export class ReplayChannel {
  constructor({ lan = false, publish = () => {}, fetcher = (...args) => fetch(...args), createPeer = (config) => new RTCPeerConnection(config),
    later = (fn, ms) => setTimeout(fn, ms), cancelTimer = id => clearTimeout(id) } = {}) {
    Object.assign(this, { lan, publish, fetcher, createPeer, later, cancelTimer })
    this.peer = this.channel = this.opening = null
    this.nextId = 1
    this.waiting = []
    this.incoming = null
  }
  connect() {
    if (this.channel?.readyState === "open") return Promise.resolve(this.channel)
    if (!this.opening) this.opening = this.open().finally(() => { this.opening = null })
    return this.opening
  }
  async open() {
    this.close()
    if (this.lan) {
      try { return await this.openPeer([]) }
      catch (error) { this.close(); throw error }
    }
    const ice = await post(this.fetcher, "./api/cameras/live/ice", { relay: true }, 15000)
    if (ice.status === 401) throw Object.assign(new Error("Sign in to Galaxy"), { status: 401 })
    if (!ice.ok && ice.status !== 409) throw new Error(ice.data.error || "Video is unavailable.")
    const relayError = ice.ok && ice.data.relay ? "" : ice.data.relayError || ice.data.error || NO_RELAY
    this.publish({ relayError: "" })
    try {
      return await this.openPeer(relayError ? [] : ice.data.iceServers)
    } catch (error) {
      this.close()
      if (relayError && error.status !== 401) this.publish({ relayError })
      throw error
    }
  }
  async openPeer(iceServers, { probe = false } = {}) {
    const relay = iceServers.length > 0
    const peer = this.peer = this.createPeer({ iceServers, iceTransportPolicy: relay ? "relay" : "all" })
    const channel = this.channel = peer.createDataChannel("replay", { ordered: true })
    channel.binaryType = "arraybuffer"
    channel.onmessage = event => this.receive(event.data)
    channel.onclose = () => { if (this.channel === channel) this.close(new Error("Replay video disconnected. Retry the video.")) }
    await peer.setLocalDescription(await peer.createOffer())
    await gathered(peer, 5000, relay)
    if (this.peer !== peer) throw new Error("Replay video disconnected. Retry the video.")
    const answer = await post(this.fetcher, "./api/replay/channel", { sdp: peer.localDescription.sdp }, probe ? 4000 : 45000)
    if (answer.status === 401) throw Object.assign(new Error("Sign in to Galaxy"), { status: 401 })
    if (!answer.ok) throw new Error(answer.data.error || "Replay video could not connect. Try again.")
    if (this.peer !== peer) throw new Error("Replay video disconnected. Retry the video.")
    await peer.setRemoteDescription({ type: "answer", sdp: answer.data.sdp })
    if (channel.readyState !== "open") await new Promise((resolve, reject) => {
      const timer = this.later(() => reject(new Error("Video couldn't connect. Join the comma's network or check your relay settings.")), probe ? PROBE_TIMEOUT : CONNECT_TIMEOUT)
      channel.addEventListener("open", () => { this.cancelTimer(timer); resolve() }, { once: true })
    })
    if (this.peer !== peer) throw new Error("Replay video disconnected. Retry the video.")
    if (probe) return
    const update = () => connectionPath(peer).then(path => { if (this.peer === peer) this.publish({ videoPath: path }) }, () => {})
    update()
    this.pathTimer = setInterval(update, 5000)
    return channel
  }
  receive(data) {
    if (typeof data === "string") {
      let message
      try { message = JSON.parse(data) } catch { return this.close(new Error("Replay video sent an invalid message.")) }
      if (message.type === "disconnect") {
        if (message.reason === "relay_allowance") this.publish({ relayError: RELAY_ALLOWANCE_USED })
        return this.close(new Error(message.reason === "relay_allowance" ? RELAY_ALLOWANCE_USED : "Replay video disconnected. Retry the video."))
      }
      const request = this.waiting.find(row => row.id === message.id)
      if (!request) return
      if (message.status === 200) {
        this.incoming = { request, header: message, parts: [], received: 0 }
        if (message.length === 0) this.finish()
        return
      }
      this.settle(request, message.status === 202 ? new Response(null, { status: 202 }) : jsonResponse(message.status, { error: message.error, code: message.code }))
      return
    }
    const incoming = this.incoming
    if (!incoming) return
    incoming.parts.push(new Uint8Array(data))
    incoming.received += data.byteLength
    if (incoming.received >= incoming.header.length) this.finish()
  }
  finish() {
    const { request, header, parts } = this.incoming
    this.incoming = null
    const headers = { "Content-Type": "video/mp4", "Content-Length": String(header.length) }
    if (header.size != null) headers["X-Footage-Size"] = String(header.size)
    else Object.assign(headers, { "X-Replay-Epoch": String(header.epoch), "X-Replay-Next-Sequence": String(header.next) })
    this.settle(request, new Response(new Blob(parts), { status: 200, headers }))
  }
  settle(request, response) {
    this.waiting = this.waiting.filter(row => row !== request)
    request.resolve(response)
  }
  fetch(url, { signal } = {}) {
    const query = new URL(url, "http://replay.invalid").searchParams
    return this.request({ sessionId: query.get("sessionId"), clientId: query.get("clientId"), epoch: Number(query.get("epoch")), sequence: Number(query.get("sequence")) }, signal)
  }
  footage(segment, camera, offset, signal) {
    return this.request({ type: "footage", segment, camera, offset }, signal)
  }
  sentry(event, camera, offset, signal) {
    return this.request({ type: "sentry", event, camera, offset }, signal)
  }
  async request(body, signal) {
    try { await this.connect() } catch (error) {
      if (error.status === 401) return jsonResponse(401, { error: error.message })
      throw error
    }
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError")
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      // An aborted request keeps its slot so its late bytes are read and dropped, not taken for the next answer.
      const request = { id, resolve, reject }
      this.waiting.push(request)
      signal?.addEventListener("abort", () => { request.resolve = request.reject = () => {}; reject(new DOMException("Aborted", "AbortError")) }, { once: true })
      try { this.channel.send(JSON.stringify({ id, ...body })) } catch (error) { this.waiting = this.waiting.filter(row => row !== request); reject(error) }
    })
  }
  close(error = null) {
    clearInterval(this.pathTimer)
    const waiting = this.waiting
    this.waiting = []; this.incoming = null
    const channel = this.channel, peer = this.peer
    this.channel = this.peer = null
    if (channel) { channel.onclose = channel.onmessage = null; channel.close() }
    peer?.close()
    for (const request of waiting) request.reject(error || new Error("Replay video closed."))
    if (peer) this.publish({ videoPath: "" })
  }
}
