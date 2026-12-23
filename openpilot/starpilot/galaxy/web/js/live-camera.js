import { requestJson } from "./startup.js"
import { WikiHelp } from "./wiki-help.js"
import { GxNotice } from "./notice.js"
import { GxConfirmDialog } from "./dialog.js"
import { BluetoothNotice, bluetoothConnection } from "./bluetooth-notice.js"

const PRIVATE = [/^10\./, /^192\.168\./, /^172\.(1[6-9]|2\d|3[01])\./, /^169\.254\./, /^f[cd][0-9a-f]{2}:/i, /^fe80:/i]
export const privateAddress = (address) => PRIVATE.some((pattern) => pattern.test(address || ""))

export const relayUsageLabel = ({ bytes, cap }) => {
  const gb = bytes / 1e9
  return `${gb < 10 ? gb.toFixed(2) : Math.round(gb)} of ${Math.round(cap / 1e9)} GB`
}

export const PATH_LABELS = { lan: "Direct over the network", direct: "Direct over the network", relay: "Through your Cloudflare relay" }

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

export function gathered(peer, timeout, relay = false) {
  const ready = () => peer.iceGatheringState === "complete" || (relay && hasRelayCandidate(peer))
  if (ready()) return Promise.resolve()
  return new Promise(resolve => {
    const finish = () => {
      clearTimeout(timer)
      peer.removeEventListener("icecandidate", check)
      peer.removeEventListener("icegatheringstatechange", check)
      resolve()
    }
    const check = () => { if (ready()) finish() }
    const timer = setTimeout(finish, timeout)
    peer.addEventListener("icecandidate", check)
    peer.addEventListener("icegatheringstatechange", check)
  })
}

const hasRelayCandidate = peer => /^a=candidate:.* typ relay\b/m.test(peer.localDescription.sdp)
const RELAY_UNREACHABLE = "Couldn't reach the Cloudflare relay. Check your connection and try again."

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
    clearTimeout(this.connectTimer)
    clearTimeout(this.dropTimer)
    this.peer?.close()
    this.peer = null
    this.publish({ stream: null, ...state })
  }
  async checkLan(signal) {
    const { ReplayChannel } = await import("./replay-channel.js")
    if (signal.aborted) return false
    const probe = new ReplayChannel({ fetcher: this.fetcher, createPeer: this.createPeer })
    const close = () => probe.close()
    signal.addEventListener("abort", close, { once: true })
    try {
      await probe.openPeer([], { probe: true })
      return true
    } catch (error) {
      if (error.status === 401) throw error
      return false
    } finally {
      signal.removeEventListener("abort", close)
      close()
    }
  }
  async checkRelay() {
    const ice = await post(this.fetcher, "./api/cameras/live/ice", { relay: true }, 15000)
    if (ice.status === 401) throw Object.assign(new Error("Sign in to Galaxy"), { status: 401 })
    if (!ice.ok || !ice.data.relay) return ice.data.error || ice.data.relayError || "The relay is unavailable."
    const peer = this.createPeer({ iceServers: ice.data.iceServers, iceTransportPolicy: "relay" })
    try {
      peer.addTransceiver("video", { direction: "recvonly" })
      await peer.setLocalDescription(await peer.createOffer())
      await gathered(peer, 5000, true)
      return hasRelayCandidate(peer) ? "" : RELAY_UNREACHABLE
    } finally { peer.close() }
  }
  async start({ relayOnly = false, lan = false, camera = "driver" } = {}) {
    this.stop({ status: "starting", path: "", error: "" })
    const generation = this.generation
    const current = () => generation === this.generation
    const fail = (error) => { if (current()) this.stop({ status: "idle", path: "", error }) }
    try {
      const ice = lan && !relayOnly ? { ok: true, data: { iceServers: [] } } :
        await post(this.fetcher, "./api/cameras/live/ice", relayOnly ? { relay: true } : {}, 15000)
      if (!current()) return
      if (ice.status === 401) { this.stop(); this.unauthorized(); return }
      if (!ice.ok) return fail(ice.data.error || "The live camera is unavailable.")
      const relay = !!ice.data.relay
      if (relayOnly && !relay) return fail(ice.data.relayError || "Save a working Cloudflare relay first.")
      const peer = this.peer = this.createPeer({ iceServers: ice.data.iceServers, iceTransportPolicy: relay ? "relay" : "all" })
      peer.addTransceiver("video", { direction: "recvonly" })
      peer.ontrack = (event) => { if (current()) this.publish({ stream: event.streams?.[0] || new MediaStream([event.track]) }) }
      peer.onconnectionstatechange = () => {
        if (!current()) return
        const state = peer.connectionState
        if (state === "connected") {
          clearTimeout(this.connectTimer)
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
      await gathered(peer, relay ? 5000 : 3000, relay)
      if (!current()) return
      if (relay && !hasRelayCandidate(peer)) return fail(RELAY_UNREACHABLE)
      const answer = await post(this.fetcher, "./api/cameras/live/offer", { sdp: peer.localDescription.sdp, camera }, 45000)
      if (!current()) return
      if (answer.status === 401) { this.stop(); this.unauthorized(); return }
      if (!answer.ok) return fail(answer.data.error || "The camera stream could not start. Try again.")
      this.publish({ status: "connecting", relayError: ice.data.relayError || "" })
      this.connectTimer = setTimeout(() => fail("The camera connection timed out. Check the comma’s network and try again."), 15000)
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
  components: { WikiHelp, GxNotice, BluetoothNotice, GxConfirmDialog },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  data: () => ({ removeRelayOpen: false, bluetooth: bluetoothConnection(), cameras: CAMERAS, camera: "driver", info: null, lan: false, checking: true, loadError: "", status: "idle", path: "", error: "", relayError: "",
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
      if (this.checking) return "Checking video connection…"
      if (this.loadError) return this.loadError
      if (!this.info?.parked) return "Turn the vehicle off to watch the cameras."
      return this.status === "ended" ? "Stream ended" : "Press Watch live to start"
    },
    canWatch() { return this.mode === "local" && !this.bluetooth && !this.checking && !this.loadError && !!this.info?.parked },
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
      if (rest.status === "ended" && this.info?.relay) this.refreshTimer = setTimeout(() => this.refresh(), 1500)
    } })
  },
  mounted() {
    this.refresh()
    this.visibility = () => {
      if (document.hidden) { this.cancelCheck(); this.live.stop() }
      else this.refresh()
    }
    document.addEventListener("visibilitychange", this.visibility)
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.cancelCheck(); this.live.stop() },
  methods: {
    cancelCheck() {
      clearTimeout(this.refreshTimer)
      this.check?.abort()
    },
    async refresh() {
      if (this.mode !== "local" || this.bluetooth) return
      this.cancelCheck()
      const check = this.check = new AbortController()
      this.lan = false
      this.checking = true
      this.loadError = this.error = this.relayError = ""
      try {
        const info = await requestJson("./api/cameras/live", { fetcher: this.live.fetcher, request: { signal: check.signal } })
        if (check.signal.aborted) return
        this.info = info
        if (!info.relay) this.relayOnly = false
        if (!info.parked || (info.directLocal && !this.relayOnly)) return
        const lan = !this.relayOnly && await this.live.checkLan(check.signal)
        if (check.signal.aborted) return
        this.lan = lan
        if (lan) return
        const error = info.relay ? await this.live.checkRelay() :
          "Join your comma’s network or set up a Cloudflare relay below to watch remotely."
        if (!check.signal.aborted) this.loadError = error
      } catch (error) {
        if (check.signal.aborted) return
        if (error.status === 401) this.unauthorized()
        this.loadError = "Couldn't check the video connection. Try again."
      } finally {
        if (!check.signal.aborted) this.checking = false
      }
    },
    watch() {
      if (!this.canWatch) return
      clearTimeout(this.refreshTimer)
      this.live.start({ relayOnly: this.relayOnly, lan: this.lan, camera: this.camera })
    },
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
        // Cloudflare can take ~15 s on some carriers
        const result = await post(this.live.fetcher, "./api/cameras/live/relay", body, 45000)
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
    removeRelay() { this.removeRelayOpen = false; this.relay({ remove: true }, "Relay removed.", "remove") },
  },
  template: `
    <div class="gx-view gx-settings gx-live" aria-label="Live Camera">
      <header class="gx-settings__header gx-page-header"><div><h1>Live Camera</h1></div><WikiHelp /></header>
      <BluetoothNotice v-if="bluetooth" feature="Live camera" />
      <p v-else-if="mode !== 'local'">The live camera is available on the connected device.</p>
      <template v-else>
        <section class="gx-card gx-panel gx-stack">
          <div class="gx-tabs gx-model-mode gx-live__cameras gx-segmented" role="group" aria-label="Camera">
            <button v-for="option in cameras" :key="option.id" type="button" :aria-pressed="camera === option.id" :disabled="busy" @click="choose(option.id)">
              <i class="bi" :class="option.icon" aria-hidden="true"></i>{{ option.label }}</button>
          </div>
          <div class="gx-live__frame">
            <video v-show="status === 'live'" ref="video" autoplay muted playsinline :aria-label="'Live ' + cameraLabel + ' camera'"></video>
            <div v-if="status !== 'live'" class="gx-live__placeholder" role="status">
              <span v-if="busy || checking" class="gx-spinner" aria-hidden="true"></span><i v-else class="bi bi-camera-video-off" aria-hidden="true"></i>
              <span>{{ placeholder }}</span>
            </div>
            <span v-if="status === 'live'" class="gx-starport-pill gx-starport-pill--ready gx-live__badge gx-video-path gx-pill gx-pill--dot" role="status">{{ statusLabel }}</span>
          </div>
          <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>
          <GxNotice v-if="relayError" tone="warn">Relay unavailable: {{ relayError }}</GxNotice>
          <div class="gx-live__actions">
            <button v-if="!active && !checking && !canWatch" class="gx-btn gx-btn--tonal" type="button" @click="refresh">Check again</button>
            <button v-else-if="!active && canWatch" class="gx-btn" type="button" @click="watch"><i class="bi bi-play-fill" aria-hidden="true"></i> {{ status === 'ended' ? 'Watch again' : 'Watch live' }}</button>
            <button v-else-if="active" class="gx-btn gx-btn--tonal" type="button" @click="live.stop()"><i class="bi bi-stop-fill" aria-hidden="true"></i> Stop</button>
          </div>
          <p class="gx-note">Streams stop after five minutes. The vehicle must be off.</p>
          <div v-if="info?.relay" class="gx-row">
            <div class="gx-row__info"><span class="gx-row__label">Always use the relay</span><span class="gx-row__desc">For testing the Cloudflare relay from home.</span></div>
            <label class="gx-switch"><input type="checkbox" role="switch" aria-label="Always use the relay" v-model="relayOnly" :disabled="active || checking" @change="refresh"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label>
          </div>
          <details class="gx-starport-wiki gx-disclosure"><summary>Where the video goes</summary>
            <p>Galaxy's remote link only carries the small setup message. The video itself is encrypted end to end between the comma and this browser.</p>
            <p>On the same network, video goes directly between your browser and the comma. Away from that network, video requires your Cloudflare relay.</p>
            <p>The relay runs on your own Cloudflare account, never through the Galaxy tunnel or a StarPilot server. Nobody else, including StarPilot, can watch or reach your cameras through it.</p>
          </details>
        </section>

        <section class="gx-card gx-panel gx-stack">
          <div class="gx-section__header"><i class="bi bi-cloud" aria-hidden="true"></i><span class="gx-section__title">Cloudflare relay</span>
            <span class="gx-starport-pill gx-live__pill gx-pill gx-pill--dot" :class="info?.relay ? 'gx-starport-pill--ready' : ''" role="status">{{ info?.relay ? 'Saved' : 'Needed away from home' }}</span></div>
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
              <button type="button" class="gx-btn gx-btn--tonal" :disabled="!!relayBusy" @click="removeRelayOpen = true">{{ relayBusy === 'remove' ? 'Removing…' : 'Remove' }}</button>
            </div>
          </template>
          <template v-else>
            <details class="gx-starport-wiki gx-navigation__guide gx-disclosure" :open="!info?.relay"><summary>Set up your Cloudflare relay</summary>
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
                <button v-if="info?.relay" type="button" class="gx-btn gx-btn--text" :disabled="!!relayBusy" @click="replacing = false; keyId = ''; token = ''">Cancel</button>
              </div>
            </form>
          </template>
          <GxNotice v-if="relayMessage" :tone="relayTone">{{ relayMessage }}
            <a v-if="relayTone !== 'success'" href="https://dash.cloudflare.com/?to=/:account/realtime/turn" target="_blank" rel="noopener noreferrer">Open TURN Server in Cloudflare</a></GxNotice>
          <details class="gx-starport-wiki gx-disclosure"><summary>About the relay and its cost</summary>
            <p>Galaxy keeps the API token on your comma and never shows it again. Each stream gets its own short-lived relay login.</p>
            <p>Everything you watch away from the comma's network goes through the relay: live video, route footage and replays. Cloudflare's Realtime plan costs $0 and includes 1,000 GB of relayed data each month. Only data past that is billed, at about $0.05 per GB.</p>
            <p>Galaxy counts what this comma sends through the relay, with a little extra for Cloudflare's overhead, and stops relaying at 998 GB until the 1st of next month (UTC). Live video, route footage and replays share this count. Viewing on the comma's network never counts. An hour of live video is roughly 1 GB; replays use a little more, and a minute of full-quality footage is about 37 MB.</p>
            <p>The count is for this comma only. If you use the same Cloudflare account for anything else, give this comma its own account or watch Cloudflare's usage page.</p>
          </details>
        </section>
      </template>
      <GxConfirmDialog v-if="removeRelayOpen" labelledby="gx-relay-remove-title" title="Remove the relay?" question="Viewing away from the comma's network stops working until you add an API token again." confirm-label="Remove" @cancel="removeRelayOpen = false" @confirm="removeRelay" />
    </div>`,
}
