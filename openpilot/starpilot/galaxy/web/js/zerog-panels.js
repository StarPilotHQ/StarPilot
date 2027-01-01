import { PollTimer } from "./polling.js"
import { requestJson } from "./startup.js"

// The host owns rendering and actions. Package data is never evaluated as browser code.
export const ModulePanels = {
  props: { surface: String, manifest: String },
  data: () => ({ items: [], parked: false, focus: "", error: "", message: "", busy: false, poll: null, controller: new AbortController(), reconnecting: false }),
  computed: {
    rows() {
      return this.items.flatMap(item => item.views.filter(view => this.focus
        ? item.manifest + "/" + view.id === this.focus
        : view.surface === this.surface && !view.page).map(view => ({item, view})))
    },
    current() { return this.items.find(p => p.manifest === this.manifest) },
  },
  async mounted() {
    this.poll = new PollTimer({ read: this.refresh, interval: 2500 })
    if ((document.hidden || await this.refresh()) && !this.controller.signal.aborted) this.poll.start()
  },
  beforeUnmount() {
    this.poll.stop()
    this.controller.abort()
  },
  methods: {
    read(path, body) {
      const request = { signal: this.controller.signal }
      if (body) Object.assign(request, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      return requestJson("./api/zerog" + path, { request })
    },
    async refresh() {
      try {
        const {panels, parked} = await this.read("/panels")
        if (this.controller.signal.aborted) return false
        this.parked = parked
        this.reconnecting = false
        this.items = this.manifest ? panels.filter(p => p.manifest === this.manifest) : panels
        if (this.focus && !this.items.some(p => p.views.some(v => p.manifest + "/" + v.id === this.focus))) this.open("")
        if (this.items.some(p => p.dynamic && (this.manifest || p.views.some(v => v.surface === this.surface)))) return true
      } catch (err) {
        this.items = []
        this.parked = false
        this.reconnecting = !this.controller.signal.aborted && ![401, 403].includes(err.status)
        if (this.reconnecting) return true
        this.open("")
      }
      this.poll.stop()
      return false
    },
    open(focus) {
      this.focus = focus
      this.message = this.error = ""
    },
    async send(item, command) {
      if (this.busy || !this.parked || !item.status.ready) return
      this.busy = true
      this.message = this.error = ""
      const focus = this.focus
      try {
        const {revision} = await this.read("?revision=1")
        const current = this.items.find(p => p.manifest === item.manifest)
        if (this.controller.signal.aborted || !this.parked || !current?.status.ready || focus !== this.focus ||
            !current.views.some(v => v.action === command)) return
        const result = await this.read("", {action: "serviceAction", revision, manifest: item.manifest, command})
        if (focus === this.focus) this.message = result.message
      } catch (e) {
        if (focus === this.focus && !this.controller.signal.aborted) this.error = e.message
      } finally { this.busy = false }
    },
    points(data) {
      if (!Array.isArray(data) || data.length < 2 || !data.every(Number.isFinite)) return ""
      const lo = Math.min(...data), span = Math.max(...data) - lo || 1
      return data.map((v,i) => (i * 240 / (data.length - 1)) + "," + (51 - 46 * (v - lo) / span)).join(" ")
    },
  },
  template: `
    <section v-if="rows.length || current || focus || reconnecting" class="zg-extensions" aria-label="Module panels">
      <p v-if="reconnecting" role="status">Reconnecting to module…</p>
      <button v-else-if="focus" class="gx-btn gx-btn--text" @click="open('')"><i class="bi bi-arrow-left"></i> Back</button>
      <div v-if="rows.length" class="zg-ext-grid">
        <article v-for="{item,view} in rows" :key="item.manifest+view.id" class="zg-ext-card"
          :data-style="view.style" :data-font="view.font" :style="{'--zg-highlight':view.accent || 'var(--primary)'}">
          <div class="zg-ext-label"><i class="bi bi-stars" aria-hidden="true"></i> {{item.name}}</div>
          <h3>{{view.title}}</h3>
          <p v-if="view.text">{{view.text}}</p>
          <strong v-if="view.key" class="zg-ext-value">{{item.data[view.key] ?? '—'}}<small>{{view.unit}}</small></strong>
          <svg v-if="points(item.data[view.chart])" viewBox="0 0 240 56" role="img" :aria-label="view.title">
            <polyline :points="points(item.data[view.chart])" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round"/>
          </svg>
          <div v-if="view.open || view.action" class="zg-row">
            <button v-if="view.open" class="gx-btn gx-btn--tonal" @click="open(item.manifest+'/'+view.open)">Open <i class="bi bi-arrow-right"></i></button>
            <button v-if="view.action" class="gx-btn gx-btn--tonal" :disabled="busy || !parked || !item.status.ready" @click="send(item,view.action)">
              {{!parked ? "Park to use" : item.status.ready ? view.action.replaceAll('_', ' ') : 'Service not ready'}}
            </button>
          </div>
        </article>
      </div>
      <p v-if="error" role="alert">{{error}}</p>
      <p v-else-if="message" role="status">{{message}}</p>
      <details v-if="current" class="zg-ext-health">
        <summary>Module activity · {{current.workers?.some(w => w.errorTail) ? 'Worker error' : current.status.status || (current.workers?.length ? 'Workers' : current.dynamic ? 'Waiting for events' : 'No background service')}}</summary>
        <pre v-if="current.status.errorTail">{{current.status.errorTail}}</pre>
        <div v-if="current.status.calls" class="zg-row">
          <span>{{current.status.cpuPercent}}% CPU</span>
          <span>{{(current.status.peakKiB/1024).toFixed(1)}} MiB peak</span>
          <span>{{current.status.calls}} batches</span>
          <span>{{(current.status.maxUs/1000).toFixed(2)}} ms slowest</span>
        </div>
        <div v-for="worker in current.workers" :key="worker.name" class="zg-row">
          <strong>{{worker.name}}</strong><span>{{worker.mode}} · {{worker.status || 'Waiting'}}</span>
          <pre v-if="worker.errorTail">{{worker.errorTail}}</pre>
          <template v-if="worker.steps">
            <span>{{worker.cpuPercent}}% CPU</span><span>{{(worker.peakKiB/1024).toFixed(1)}} MiB peak</span>
            <span>{{worker.steps}} steps</span><span>{{(worker.maxUs/1000).toFixed(2)}} ms slowest</span>
          </template>
        </div>
        <code v-for="target in Object.keys(current.plan.bindings)" :key="target">{{target}}</code>
        <p v-for="target in current.plan.skipped" :key="target">{{target}} · unavailable on this release</p>
      </details>
    </section>`
}
