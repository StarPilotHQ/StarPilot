import { WikiHelp } from "./wiki-help.js"
import { GxNotice } from "./notice.js"
import { BluetoothNotice, bluetoothConnection } from "./bluetooth-notice.js"

const PRIVATE = [/^10\./, /^192\.168\./, /^172\.(1[6-9]|2\d|3[01])\./, /^169\.254\./, /^f[cd][0-9a-f]{2}:/i, /^fe80:/i]
export const privateAddress = (address) => PRIVATE.some((pattern) => pattern.test(address || ""))

export const relayUsageLabel = ({ bytes, cap }) => {
  const gb = bytes / 1e9
  return `${gb < 10 ? gb.toFixed(2) : Math.round(gb)} of ${Math.round(cap / 1e9)} GB`
}

export const PATH_LABELS = { lan: "On your network", direct: "Direct over the internet", relay: "Through your Cloudflare relay" }

export async function connectionPath(peer) {
  const stats = await peer.getStats()
  let pair = null
  stats.forEach((entry) => { if (entry.type === "transport" && entry.selectedCandidatePairId) pair = stats.get(entry.selectedCandidatePairId) })
  if (!pair) stats.forEach((entry) => { if (entry.type === "candidate-pair" && (entry.selected || entry.nominated && entry.state === "succeeded")) pair = entry })
  if (!pair) return ""
  const local = stats.get(pair.localCandidateId), remote = stats.get(pair.remoteCandidateId)
  if (local?.candidateType === "relay" || remote?.candidateType === "relay") return "relay"
  return privateAddress(remote?.address || remote?.ip) ? "lan" : "direct"
}

export async function post(fetcher, path, body, timeout) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  try {
    const response = await fetcher(path, { method: "POST", credentials: "same-origin", cache: "no-store", signal: controller.signal,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    const data = await response.json().catch(() => ({}))
    return { status: response.status, ok: response.ok, data }
  } catch (error) {
    if (controller.signal.aborted) return { status: 0, ok: false, data: { error: "The comma took too long to answer. Try again." } }
    throw error
  } finally { clearTimeout(timer) }
}

function gathered(peer, timeout) {
  if (peer.iceGatheringState === "complete") return Promise.resolve()
  return new Promise((resolve) => {
    const done = () => { if (peer.iceGatheringState === "complete") { clearTimeout(timer); peer.removeEventListener("icegatheringstatechange", done); resolve() } }
    const timer = setTimeout(() => { peer.removeEventListener("icegatheringstatechange", done); resolve() }, timeout)
    peer.addEventListener("icegatheringstatechange", done)
  })
}

export class LiveCameraStream {
  constructor({ publish, unauthorized, fetcher = (...args) => fetch(...args), createPeer = (config) => new RTCPeerConnection(config) }) {
    Object.assign(this, { publish, unauthorized, fetcher, createPeer })
    this.peer = null
    this.generation = 0
  }
  stop(state = { status: "idle", path: "", error: "" }) {
    this.generation++
    this.wasLive = false
    clearInterval(this.pathTimer)
    clearTimeout(this.dropTimer)
    this.peer?.close()
    this.peer = null
    this.publish({ stream: null, ...state })
  }
  async start({ relayOnly = false, camera = "driver" } = {}) {
    this.stop({ status: "starting", path: "", error: "" })
    const generation = this.generation
    const current = () => generation === this.generation
    const fail = (error) => { if (current()) this.stop({ status: "idle", path: "", error }) }
    try {
      const ice = await post(this.fetcher, "./api/cameras/live/ice", relayOnly ? { relay: true } : {}, 15000)
      if (!current()) return
      if (ice.status === 401) { this.stop(); this.unauthorized(); return }
      if (!ice.ok) return fail(ice.data.error || "The live camera is unavailable.")
      const relay = !!ice.data.relay
      if (relayOnly && !relay) return fail(ice.data.relayError || "Save a working Cloudflare relay first.")
      const peer = this.peer = this.createPeer({ iceServers: ice.data.iceServers, iceTransportPolicy: relayOnly ? "relay" : "all" })
      peer.addTransceiver("video", { direction: "recvonly" })
      peer.ontrack = (event) => { if (current()) this.publish({ stream: event.streams?.[0] || new MediaStream([event.track]) }) }
      peer.onconnectionstatechange = () => {
        if (!current()) return
        const state = peer.connectionState
        if (state === "connected") {
          this.wasLive = true
          clearTimeout(this.dropTimer)
          clearInterval(this.pathTimer)
          this.publish({ status: "live", error: "" })
          const update = () => connectionPath(peer).then((path) => { if (current()) this.publish({ path }) }, () => {})
          update()
          this.pathTimer = setInterval(update, 5000)
        } else if (state === "disconnected") {
          clearTimeout(this.dropTimer)
          this.dropTimer = setTimeout(() => { if (current() && peer.connectionState === "disconnected") this.stop({ status: "ended", path: "", error: "" }) }, 4000)
        } else if (state === "failed" && this.wasLive) {
          this.stop({ status: "ended", path: "", error: "" })
        } else if (state === "failed") {
          fail(relay ? "The video couldn't connect through the relay. Check that the comma has internet and try again." :
            "The video couldn't connect on the comma's network. Try again.")
        } else if (state === "closed") {
          this.stop({ status: "ended", path: "", error: "" })
        }
      }
      await peer.setLocalDescription(await peer.createOffer())
      await gathered(peer, relay ? 5000 : 3000)
      if (!current()) return
      const answer = await post(this.fetcher, "./api/cameras/live/offer", { sdp: peer.localDescription.sdp, camera }, 45000)
      if (!current()) return
      if (answer.status === 401) { this.stop(); this.unauthorized(); return }
      if (!answer.ok) return fail(answer.data.error || "The camera stream could not start. Try again.")
      this.publish({ status: "connecting", relayError: ice.data.relayError || "" })
      await peer.setRemoteDescription({ type: "answer", sdp: answer.data.sdp })
    } catch (error) {
      fail(error?.message ? "The live camera could not start: " + error.message : "The live camera could not start.")
    }
  }
}

export const CAMERAS = [{ id: "driver", label: "Cabin", icon: "bi-person-video" }, { id: "road", label: "Road", icon: "bi-car-front" },
  { id: "wideRoad", label: "Wide", icon: "bi-arrows-angle-expand" }]

export const LiveCameraPage = {
  name: "LiveCameraPage",
  components: { WikiHelp, GxNotice, BluetoothNotice },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  data: () => ({ bluetooth: bluetoothConnection(), cameras: CAMERAS, camera: "driver", info: null, loadError: "", status: "idle", path: "", error: "", relayError: "",
    relayOnly: false, replacing: false, keyId: "", token: "", relayBusy: "", relayMessage: "", relayTone: "success" }),
  computed: {
    usage() { return this.info?.usage || { bytes: 0, cap: 0 } },
    usageLabel() { return relayUsageLabel(this.usage) },
    usageNote() {
      return this.usage.cap && this.usage.bytes >= this.usage.cap ? "Free allowance used. Viewing away from home is off until the 1st; the comma's network still works." : "Resets on the 1st. The relay stops before Cloudflare would bill."
    },
    statusLabel() { return this.path ? "Live · " + PATH_LABELS[this.path] : "Live" },
    busy() { return this.status === "starting" || this.status === "connecting" },
    active() { return this.busy || this.status === "live" },
    cameraLabel() { return CAMERAS.find((option) => option.id === this.camera)?.label.toLowerCase() || "" },
    placeholder() {
      if (this.busy) return this.status === "starting" ? "Starting the camera…" : "Connecting…"
      return this.status === "ended" ? "Stream ended" : "Press Watch live to start"
    },
    canWatch() { return this.mode === "local" && !this.bluetooth && !!this.info?.parked },
  },
  created() {
    this.live = new LiveCameraStream({ unauthorized: this.unauthorized, publish: (state) => {
      const video = this.$refs.video
      if ("stream" in state && video) {
        video.muted = true
        video.srcObject = state.stream
        if (state.stream) video.play?.()?.catch?.(() => {})
      }
      const { stream, ...rest } = state
      Object.assign(this.$data, rest)
      if (rest.status === "ended" && this.info?.relay) setTimeout(() => this.refresh(), 1500)
    } })
  },
  mounted() {
    this.refresh()
    this.visibility = () => { if (document.hidden) this.live.stop() }
    document.addEventListener("visibilitychange", this.visibility)
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.live.stop() },
  methods: {
    async refresh() {
      if (this.mode !== "local" || this.bluetooth) return
      try {
        const response = await this.live.fetcher("./api/cameras/live", { credentials: "same-origin", cache: "no-store" })
        if (response.status === 401) { this.unauthorized(); return }
        if (!response.ok) throw new Error()
        this.info = await response.json()
        if (!this.info.relay) this.relayOnly = false
        this.loadError = ""
      } catch { this.loadError = "Live camera status is unavailable. Try again shortly." }
    },
    async watch() { await this.refresh(); if (this.canWatch) this.live.start({ relayOnly: this.relayOnly, camera: this.camera }) },
    choose(camera) {
      if (camera === this.camera) return
      const watching = this.status === "live"
      this.camera = camera
      if (watching) this.watch()
    },
    async relay(body, success, busy) {
      this.relayBusy = busy
      this.relayMessage = ""
      try {
        const result = await post(this.live.fetcher, "./api/cameras/live/relay", body, 20000)
        if (result.status === 401) { this.unauthorized(); return }
        this.relayTone = result.ok ? "success" : "warn"
        this.relayMessage = result.ok ? success : result.data.error || "The relay could not be saved."
        if (result.ok && body.keyId) { this.keyId = ""; this.token = ""; this.replacing = false }
        if (result.ok) await this.refresh()
      } catch { this.relayTone = "warn"; this.relayMessage = "The comma didn't answer. Try again." }
      finally { this.relayBusy = "" }
    },
    saveRelay() { this.relay({ keyId: this.keyId.trim(), token: this.token.trim() }, "Saved. Cloudflare accepted the key and it's stored on your comma.", "save") },
    testRelay() { this.relay({ test: true }, "Cloudflare accepted the saved key.", "test") },
    removeRelay() { this.relay({ remove: true }, "Relay removed.", "remove") },
  },
  template: `
    <div class="gx-view gx-settings gx-live" aria-label="Live Camera">
      <header class="gx-settings__header gx-page-header"><div><h2>Live Camera</h2></div><WikiHelp /></header>
      <BluetoothNotice v-if="bluetooth" feature="Live camera" />
      <p v-else-if="mode !== 'local'">The live camera is available on the connected device.</p>
      <template v-else>
        <section class="gx-card gx-panel gx-stack">
          <div class="gx-tabs gx-model-mode gx-live__cameras" role="group" aria-label="Camera">
            <button v-for="option in cameras" :key="option.id" type="button" :aria-pressed="camera === option.id" :disabled="busy" @click="choose(option.id)">
              <i class="bi" :class="option.icon" aria-hidden="true"></i>{{ option.label }}</button>
          </div>
          <div class="gx-live__frame">
            <video v-show="status === 'live'" ref="video" autoplay muted playsinline :aria-label="'Live ' + cameraLabel + ' camera'"></video>
            <div v-if="status !== 'live'" class="gx-live__placeholder" role="status">
              <span v-if="busy" class="gx-spinner" aria-hidden="true"></span><i v-else class="bi bi-camera-video-off" aria-hidden="true"></i>
              <span>{{ placeholder }}</span>
            </div>
            <span v-if="status === 'live'" class="gx-starport-pill gx-starport-pill--ready gx-live__badge" role="status">{{ statusLabel }}</span>
          </div>
          <GxNotice v-if="loadError" tone="warn">{{ loadError }}</GxNotice>
          <GxNotice v-else-if="info && !info.parked" tone="warn">Turn the vehicle off to watch the cameras.</GxNotice>
          <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>
          <GxNotice v-if="relayError" tone="warn">Relay unavailable: {{ relayError }}</GxNotice>
          <div class="gx-live__actions">
            <button v-if="!active" class="gx-btn" type="button" :disabled="!canWatch" @click="watch"><i class="bi bi-play-fill" aria-hidden="true"></i> {{ status === 'ended' ? 'Watch again' : 'Watch live' }}</button>
            <button v-else class="gx-btn gx-btn--tonal" type="button" @click="live.stop()"><i class="bi bi-stop-fill" aria-hidden="true"></i> Stop</button>
          </div>
          <p class="gx-note">Works while the vehicle is off, on Wi-Fi, LAN or cellular. Streams stop after five minutes.</p>
          <div v-if="info?.relay" class="gx-row">
            <div class="gx-row__info"><span class="gx-row__label">Always use the relay</span><span class="gx-row__desc">For testing the Cloudflare relay from home.</span></div>
            <label class="gx-switch"><input type="checkbox" role="switch" aria-label="Always use the relay" v-model="relayOnly" :disabled="active"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label>
          </div>
          <details class="gx-starport-wiki"><summary>Where the video goes</summary>
            <p>Galaxy's remote link only carries the small setup message. The video itself is encrypted end to end between the comma and this browser.</p>
            <p>On the same Wi-Fi or the Galaxy hotspot it stays on your network. Away from home it never connects directly over the internet: it stays on the comma's network when this browser is on it, and otherwise passes through your own Cloudflare relay, which only sees encrypted video. The comma and this browser never see each other's internet address.</p>
            <p>The relay runs on your own Cloudflare account, never through the Galaxy tunnel or a StarPilot server. Nobody else, including StarPilot, can watch or reach your cameras through it.</p>
          </details>
        </section>

        <section class="gx-card gx-panel gx-stack">
          <div class="gx-section__header"><i class="bi bi-cloud" aria-hidden="true"></i><span class="gx-section__title">Cloudflare relay</span>
            <span class="gx-starport-pill gx-live__pill" :class="info?.relay ? 'gx-starport-pill--ready' : ''" role="status">{{ info?.relay ? 'Saved' : 'Needed away from home' }}</span></div>
          <p>The comma stops at 99.8% of Cloudflare's free allowance.</p>
          <GxNotice v-if="info?.relayError" tone="warn">{{ info.relayError }}</GxNotice>
          <template v-if="info?.relay && !replacing">
            <p class="gx-note" role="status"><i class="bi bi-check-circle" aria-hidden="true"></i> Saved on this comma · key {{ info.keyId }}</p>
            <div v-if="info.usage" class="gx-live__usage">
              <div class="gx-live__usage-label"><span>Relayed this month</span><strong>{{ usageLabel }}</strong></div>
              <progress :value="info.usage.bytes" :max="info.usage.cap" aria-label="Relay data used this month"></progress>
              <p class="gx-note">{{ usageNote }}</p>
            </div>
            <div class="gx-live__actions">
              <button type="button" class="gx-btn gx-btn--tonal" :disabled="!!relayBusy" @click="testRelay">{{ relayBusy === 'test' ? 'Checking…' : 'Test' }}</button>
              <button type="button" class="gx-btn gx-btn--tonal" :disabled="!!relayBusy" @click="replacing = true; relayMessage = ''">Replace</button>
              <button type="button" class="gx-btn gx-btn--tonal" :disabled="!!relayBusy" @click="removeRelay">{{ relayBusy === 'remove' ? 'Removing…' : 'Remove' }}</button>
            </div>
          </template>
          <template v-else>
            <details class="gx-starport-wiki gx-navigation__guide" :open="!info?.relay"><summary>Set up your Cloudflare relay</summary>
              <ol><li><strong>Create an account.</strong> Sign up free at <a href="https://dash.cloudflare.com/sign-up" target="_blank" rel="noopener noreferrer">Cloudflare ↗</a>, or sign in if you already have one. No website or domain is needed.</li>
                <li><strong>Open TURN Server.</strong> Go to <a href="https://dash.cloudflare.com/?to=/:account/realtime/turn" target="_blank" rel="noopener noreferrer">Realtime → TURN Server ↗</a>. If Cloudflare asks which account to use, pick yours.</li>
                <li><strong>Activate Realtime if asked.</strong> The first time, Cloudflare shows <strong>Activate Cloudflare Realtime</strong>. It's a $0 plan: finish it, then press <strong>Continue to Realtime</strong>. Galaxy stops the relay before the free allowance runs out, so you won't be billed. Closing that window after it says <strong>Purchase complete</strong> is fine.</li>
                <li><strong>Create a TURN key.</strong> Give it any name, such as comma. Cloudflare then shows the <strong>TURN key ID</strong> and the <strong>API token</strong>.</li>
                <li><strong>Copy both now.</strong> The API token is shown only once. If you lose it, create a new key.</li>
                <li><strong>Paste and save.</strong> Paste both below and press <strong>Check and save</strong>. The card then shows <strong>Saved</strong>.</li></ol>
            </details>
            <form @submit.prevent="saveRelay" class="gx-stack">
              <label class="gx-live__field">TURN key ID
                <input class="gx-field gx-field--full" type="text" autocomplete="off" spellcheck="false" v-model="keyId" maxlength="128" required :disabled="!!relayBusy"></label>
              <label class="gx-live__field">API token
                <input class="gx-field gx-field--full" type="password" autocomplete="off" v-model="token" maxlength="512" required :disabled="!!relayBusy"></label>
              <div class="gx-live__actions">
                <button class="gx-btn" type="submit" :disabled="!!relayBusy || !keyId.trim() || !token.trim()">{{ relayBusy === 'save' ? 'Checking with Cloudflare…' : 'Check and save' }}</button>
                <button v-if="info?.relay" type="button" class="gx-btn gx-btn--tonal" :disabled="!!relayBusy" @click="replacing = false; keyId = ''; token = ''">Cancel</button>
              </div>
            </form>
          </template>
          <GxNotice v-if="relayMessage" :tone="relayTone">{{ relayMessage }}
            <a v-if="relayTone !== 'success'" href="https://dash.cloudflare.com/?to=/:account/realtime/turn" target="_blank" rel="noopener noreferrer">Open TURN Server in Cloudflare</a></GxNotice>
          <details class="gx-starport-wiki"><summary>About the relay and its cost</summary>
            <p>Galaxy keeps the API token on your comma and never shows it again. Each stream gets its own short-lived relay login.</p>
            <p>Everything you watch away from the comma's network goes through the relay: live video, route footage and replays. Cloudflare's Realtime plan costs $0 and includes 1,000 GB of relayed data each month. Only data past that is billed, at about $0.05 per GB.</p>
            <p>Galaxy counts what this comma sends through the relay, with a little extra for Cloudflare's overhead, and stops relaying at 998 GB until the 1st of next month (UTC). Live video, route footage and replays share this count. Viewing on the comma's network never counts. An hour of live video is roughly 1 GB; replays use a little more, and a minute of full-quality footage is about 37 MB.</p>
            <p>The count is for this comma only. If you use the same Cloudflare account for anything else, give this comma its own account or watch Cloudflare's usage page.</p>
          </details>
        </section>
      </template>
    </div>`,
}
