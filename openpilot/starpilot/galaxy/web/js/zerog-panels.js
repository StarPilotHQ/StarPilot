// The host owns rendering and actions. Package data is never evaluated as browser code.
export const ModulePanels = {
  props: { surface: String, manifest: String },
  data: () => ({ items: [], parked: false, focus: "", error: "", busy: false, timer: null, stopped: false }),
  computed: {
    rows() {
      return this.items.flatMap(item => item.views.filter(view => this.focus
        ? item.manifest + "/" + view.id === this.focus
        : view.surface === this.surface && !view.page).map(view => ({item, view})))
    },
    current() { return this.items.find(p => p.manifest === this.manifest) },
  },
  mounted() { this.refresh() },
  beforeUnmount() { this.stopped = true; clearTimeout(this.timer) },
  methods: {
    async read(path, body) {
      const response = await fetch("./api/zerog" + path, {cache: "no-store", credentials: "same-origin",
        ...(body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {})})
      const data = await response.json()
      if (!response.ok) throw Error(data.error || "Module unavailable.")
      return data
    },
    async refresh() {
      if (this.stopped) return
      if (!document.hidden) {
        try {
          const {panels, parked} = await this.read("/panels")
          if (this.stopped) return
          this.parked = parked
          this.items = this.manifest ? panels.filter(p => p.manifest === this.manifest) : panels
          if (!this.items.some(p => p.dynamic && (this.manifest || p.views.some(v => v.surface === this.surface)))) return
        } catch {
          this.items = []
          this.parked = false
          return
        }
      }
      if (!this.stopped) this.timer = setTimeout(this.refresh, 2500)
    },
    async send(item, command) {
      if (this.busy || !this.parked) return
      this.busy = true
      this.error = ""
      try {
        const {revision} = await this.read("")
        await this.read("", {action: "serviceAction", revision, manifest: item.manifest, command})
      } catch (e) { this.error = e.message }
      finally { this.busy = false }
    },
    points(data) {
      if (!Array.isArray(data) || data.length < 2 || !data.every(Number.isFinite)) return ""
      const lo = Math.min(...data), span = Math.max(...data) - lo || 1
      return data.map((v,i) => (i * 240 / (data.length - 1)) + "," + (51 - 46 * (v - lo) / span)).join(" ")
    },
  },
  template: `
    <section v-if="rows.length || current || focus" class="zg-extensions" aria-label="Module panels">
      <button v-if="focus" class="gx-btn gx-btn--text" @click="focus=''"><i class="bi bi-arrow-left"></i> Back</button>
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
            <button v-if="view.open" class="gx-btn gx-btn--tonal" @click="focus=item.manifest+'/'+view.open">Open <i class="bi bi-arrow-right"></i></button>
            <button v-if="view.action" class="gx-btn gx-btn--tonal" :disabled="busy || !parked" @click="send(item,view.action)">
              {{parked ? view.action.replaceAll('_', ' ') : 'Park to use'}}
            </button>
          </div>
        </article>
      </div>
      <p v-if="error" role="alert">{{error}}</p>
      <details v-if="current" class="zg-ext-health">
        <summary>Module activity · {{current.status.status || (current.dynamic ? 'Waiting for events' : 'No background service')}}</summary>
        <div v-if="current.status.calls" class="zg-row">
          <span>{{current.status.cpuPercent}}% CPU</span>
          <span>{{(current.status.peakKiB/1024).toFixed(1)}} MiB peak</span>
          <span>{{current.status.calls}} batches</span>
          <span>{{(current.status.maxUs/1000).toFixed(2)}} ms slowest</span>
        </div>
        <code v-for="target in Object.keys(current.plan.bindings)" :key="target">{{target}}</code>
        <p v-for="target in current.plan.skipped" :key="target">{{target}} · unavailable on this release</p>
      </details>
    </section>`
}
