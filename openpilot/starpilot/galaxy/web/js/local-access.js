import { PollTimer, connectionError } from "./polling.js"
import { requestJson } from "./startup.js"
import { downloadCaptureZip } from "./log-help.js"
import { reactive } from "../vendor/vue/vue.esm-browser.js"
import { GxNotice } from "./notice.js"

export function validLocalAccess(value) {
  if (!value || typeof value.available !== "boolean" || typeof value.reason !== "string" || value.reason.length > 1024 ||
      !Array.isArray(value.addresses) || value.addresses.length > 32 || value.available !== (value.addresses.length > 0)) return false
  if (value.name !== undefined && (typeof value.name !== "string" || value.name !== "" && !/^http:\/\/galaxy(-[2-9])?\.local(:\d{1,5})?\/$/.test(value.name))) return false
  return value.addresses.every(address => {
    if (!address || !["interface", "label", "url"].every(key => typeof address[key] === "string" && address[key].length > 0 && address[key].length <= 512)) return false
    try {
      const url = new URL(address.url)
      return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password && !!url.hostname
    } catch { return false }
  })
}

export class LocalAccessFeed {
  constructor({ publish, onUnauthorized = () => {}, fetcher = (...args) => fetch(...args),
    later = (fn, ms) => setTimeout(fn, ms), cancel = id => clearTimeout(id) }) {
    Object.assign(this, { publish, onUnauthorized, fetcher, later, cancel })
    this.active = false; this.request = null; this.generation = 0; this.data = null
    this.poller = new PollTimer({ read: () => this.refresh(), later, cancel })
  }
  start(mode) {
    this.stop(); this.active = true; this.mode = mode
    if (mode !== "local") { this.publish({ loading: false, data: null, error: "Local comma addresses are unavailable in preview." }); return }
    this.poller.start()
    return this.refresh()
  }
  stop() { this.active = false; this.generation++; this.poller.stop(); this.request?.abort(); this.request = null }
  async refresh() {
    if (!this.active || this.mode !== "local" || this.request) return
    const request = new AbortController(), generation = ++this.generation
    this.request = request
    if (!this.data) this.publish({ loading: true })
    try {
      const data = await requestJson("./api/local-access", { fetcher: this.fetcher, timeout: 4000, later: this.later, cancel: this.cancel, request: { signal: request.signal } })
      if (!this.active || generation !== this.generation) return
      if (!validLocalAccess(data)) throw new Error("Local comma addresses are unavailable.")
      this.data = data
      this.publish({ data, error: "" })
    } catch (error) {
      if (this.active && generation === this.generation) {
        if (error.status === 401 || ["setup_required", "access_unavailable"].includes(error.code)) { this.stop(); this.onUnauthorized(); return }
        this.publish({ error: connectionError(error) })
      }
    } finally { if (this.active && generation === this.generation) { this.request = null; this.publish({ loading: false }) } }
  }
}

export const ConnectionLogs = {
  components: { GxNotice },
  props: { panel: Boolean, controller: Boolean, onUnauthorized: { type: Function, default: () => {} } },
  emits: ["help"],
  data: () => ({ captureBusy: false, captureError: "", captureSignal: null }),
  beforeUnmount() { this.captureSignal?.abort() },
  methods: {
    async downloadConnectionLogs() {
      if (this.captureBusy) return
      const controller = new AbortController()
      this.captureSignal = controller
      this.captureBusy = true
      this.captureError = ""
      try {
        await downloadCaptureZip(this.controller ? "controller" : "connection", {
          unauthorized: this.onUnauthorized,
          request: { signal: controller.signal },
        })
      } catch (error) {
        if (error?.name !== "AbortError") this.captureError = error?.message || "Could not prepare diagnostic ZIP."
      } finally {
        if (this.captureSignal === controller) {
          this.captureSignal = null
          this.captureBusy = false
        }
      }
    },
  },
  template: `<div class="gx-stack gx-connection-logs" :class="{ 'gx-card gx-panel': panel }">
    <div v-if="panel" class="gx-section__header"><i class="bi bi-file-earmark-text" aria-hidden="true"></i><span class="gx-section__title">Connection logs</span>
      <button type="button" class="gx-btn gx-btn--tonal" @click="$emit('help')">Send logs</button>
    </div>
    <div v-else class="gx-actions">
      <button type="button" class="gx-btn gx-btn--tonal" :disabled="captureBusy" @click="downloadConnectionLogs">{{ captureBusy ? 'Preparing ZIP…' : 'Download connection ZIP' }}</button>
    </div>
    <p class="gx-note">Before collecting fresh logs, park and update your comma to the latest testing build from StarPilotHQ/StarPilot. Try the connection again.</p>
    <GxNotice v-if="captureError" tone="danger">{{ captureError }}</GxNotice>
  </div>`,
}

const networkKind = name => name === "galaxy0" ? { label: "Galaxy hotspot", icon: "bi-broadcast" } :
  /^wl/.test(name) ? { label: "Wi-Fi", icon: "bi-wifi" } : /^(eth|en)/.test(name) ? { label: "Ethernet", icon: "bi-ethernet" } : { label: name, icon: "bi-hdd-network" }

export const LocalAccess = {
  components: { GxNotice, ConnectionLogs },
  props: { mode: { type: String, required: true }, onUnauthorized: { type: Function, default: () => {} } },
  setup(props) {
    const state = reactive({ loading: false, data: null, error: "" })
    const feed = new LocalAccessFeed({ publish: update => Object.assign(state, update), onUnauthorized: props.onUnauthorized })
    return { state, feed }
  },
  mounted() { this.feed.start(this.mode) },
  watch: { mode(value) { this.feed.start(value) } },
  beforeUnmount() { this.feed.stop() },
  computed: {
    links() {
      const data = this.state.data
      return [...(data?.name ? [{ url: data.name, label: "This comma", icon: "bi-bookmark-star" }] : []),
        ...(data?.addresses || []).map(({ interface: name, url }) => ({ url, ...networkKind(name) }))]
    },
  },
  template: `<section class="gx-card gx-local-access gx-panel gx-stack" aria-label="Local comma access">
    <div class="gx-section__header"><i class="bi bi-router" aria-hidden="true"></i><span class="gx-section__title">Local access</span></div>
    <GxNotice v-if="state.error" tone="danger">{{ state.error }}</GxNotice>
    <template v-else-if="state.data?.available">
      <p>Connect your phone to the Galaxy hotspot or the same network as your comma, then open an address below. No Internet or Galaxy password needed.</p>
      <ul class="gx-local-access__links"><li v-for="link in links" :key="link.label + link.url"><a :href="link.url" target="_blank" rel="noopener" class="gx-list-row">
        <i class="bi" :class="link.icon" aria-hidden="true"></i><span class="gx-row__info"><span class="gx-row__label">{{ link.label }}</span><span class="gx-row__desc">{{ link.url }}</span></span><i class="bi bi-box-arrow-up-right" aria-hidden="true"></i></a></li></ul>
    </template>
    <p v-else-if="state.data" class="gx-note" role="status">{{ state.data.reason || 'The comma has no local network address available.' }}</p>
    <details v-if="mode === 'local'" class="gx-disclosure"><summary>Tips and connection logs</summary><div class="gx-stack">
      <p class="gx-note">Use the full http:// address and bookmark it. Allow local-network access if prompted. Your Firestar Link uses Internet instead.</p>
      <p v-if="state.data?.name" class="gx-note">The first comma on a network is galaxy.local; the next ones become galaxy-2.local, galaxy-3.local, and so on.</p>
      <ConnectionLogs :on-unauthorized="onUnauthorized" /></div></details>
  </section>`,
}
