import { GxNotice } from "./notice.js"
import { formatBytes } from "./offline-road-maps.js"
import { PollTimer, connectionError } from "./polling.js"
import { requestJson } from "./startup.js"

// Road maps for navigation-aware driving models, one download per state, province or country.
const STATES = new Set(["downloading", "verifying", "complete", "cancelled", "failed"])
const count = (value) => Number.isSafeInteger(value) && value >= 0

export function validNavMaps(value) {
  const job = value?.job
  return !!value && typeof value.supported === "boolean" && typeof value.parked === "boolean" && typeof value.loading === "boolean" &&
    typeof value.error === "string" && Array.isArray(value.regions) && value.regions.length <= 1000 &&
    value.regions.every((row) => /^[a-z]{2}(-[a-z0-9]{1,24})?$/.test(row?.id) && typeof row.name === "string" && typeof row.country === "string" &&
      count(row.size) && typeof row.installed === "boolean" && typeof row.update === "boolean") &&
    (job === null || !!job && typeof job.name === "string" && STATES.has(job.state) && count(job.received) && count(job.total) && typeof job.error === "string")
}

export function jobLabel(job) {
  if (job.state === "downloading") return `Downloading ${job.name} · ${job.total ? Math.floor(job.received / job.total * 100) : 0}%`
  if (job.state === "verifying") return `Checking ${job.name}…`
  if (job.state === "complete") return `${job.name} is ready for your next drive.`
  return `${job.name}: ${job.error}`
}

export const NavModelMapsPanel = {
  name: "NavModelMapsPanel",
  components: { GxNotice },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    embedded: { type: Boolean, default: false } },
  emits: ["update"],
  data: () => ({ data: null, busy: false, error: "", search: "", confirmDelete: null }),
  created() {
    this.generation = 0
    this.poller = new PollTimer({ read: () => this.load(), interval: 2500 })
  },
  mounted() {
    if (this.mode !== "local") return
    this.visibility = () => document.hidden ? this.stop() : this.start()
    document.addEventListener("visibilitychange", this.visibility)
    if (!document.hidden) this.start()
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.stop() },
  computed: {
    running() { return ["downloading", "verifying"].includes(this.data?.job?.state) },
    locked() { return this.busy || this.running || !this.data?.parked },
    saved() { return (this.data?.regions || []).filter((row) => row.installed) },
    groups() {
      const query = this.search.trim().toLocaleLowerCase(), groups = new Map()
      for (const row of this.data?.regions || []) {
        if (row.installed || query && !`${row.name} ${row.country}`.toLocaleLowerCase().includes(query)) continue
        groups.set(row.country, [...groups.get(row.country) || [], row])
      }
      return [...groups].map(([country, rows]) => ({ country, rows }))
    },
  },
  methods: {
    formatBytes, jobLabel,
    start() { this.stop(); this.active = true; this.poller.start(); return this.load() },
    stop() { this.active = false; this.generation++; this.poller.stop() },
    async request(body = null) {
      const generation = ++this.generation
      const { response, data } = await requestJson("./api/navigation/model-maps", { timeout: 10000, withResponse: true, request: {
        credentials: "same-origin", cache: "no-store",
        ...(body === null ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }) } })
      if (!this.active || generation !== this.generation) return
      if (response.status === 401) { this.stop(); this.unauthorized(); return }
      if (!response.ok) throw new Error(data?.error || "Nav model maps are unavailable. Try again shortly.")
      if (!validNavMaps(data)) throw new Error("Nav model maps returned an unexpected answer. Reload to try again.")
      this.data = data
      this.$emit?.("update", data)
      this.error = ""
    },
    async load() {
      if (!this.active || this.busy) return
      try { await this.request() } catch (error) { if (this.active) this.error = connectionError(error) }
    },
    async act(action, id) {
      if (this.busy) return
      this.busy = true
      this.confirmDelete = null
      try { await this.request(id ? { action, id } : { action }) }
      catch (error) { this.error = connectionError(error) }
      finally { this.busy = false }
    },
  },
  template: `
    <section v-if="mode === 'local' && data?.supported" :class="embedded ? '' : 'gx-card gx-map-manager gx-card--flush-header'" aria-label="Nav model maps">
      <div v-if="!embedded" class="gx-section__header"><i class="bi bi-signpost-split" aria-hidden="true"></i><h2 class="gx-section__title">Nav Model Maps</h2></div>
      <div class="gx-map-manager__body">
        <p v-if="!embedded" class="gx-note">Navigation driving models, such as Hairpin, need a road map to follow your route. Download each place you drive in. No map key is needed, and the maps work without internet.</p>
        <GxNotice tone="danger" v-if="error || data.error">{{ error || data.error }}</GxNotice>
        <p v-if="!data.parked" class="gx-note">Park your car to download or remove maps.</p>
        <div v-if="data.job" class="gx-map-manager__picker" role="status">
          <p>{{ jobLabel(data.job) }}</p>
          <div v-if="running" class="gx-offline-roads__bar"><i :style="{ width: (data.job.total ? data.job.received / data.job.total * 100 : 0) + '%', background: 'var(--primary)' }"></i></div>
          <div v-if="running"><button type="button" class="gx-btn gx-btn--tonal" :disabled="busy" @click="act('cancel')">Cancel download</button></div>
        </div>
        <div v-if="saved.length" class="gx-map-manager__regions" aria-label="Maps on this comma">
          <div v-for="row in saved" :key="row.id" class="gx-map-manager__region">
            <div><strong>{{ row.name }}</strong><small>{{ row.update ? 'Newer map available' : 'On this comma' }} · {{ formatBytes(row.size) }}</small></div>
            <div class="gx-navigation__actions">
              <button v-if="row.update" type="button" class="gx-btn gx-btn--tonal" :disabled="locked" :aria-label="'Update ' + row.name" @click="act('download', row.id)">Update</button>
              <button v-if="confirmDelete !== row.id" type="button" class="gx-btn gx-btn--tonal" :disabled="locked" :aria-label="'Remove ' + row.name" @click="confirmDelete = row.id">Remove</button>
              <template v-else><button type="button" class="gx-btn gx-btn--text" @click="confirmDelete = null">Cancel</button>
                <button type="button" class="gx-btn gx-btn--danger" :disabled="locked" :aria-label="'Confirm removing ' + row.name" @click="act('delete', row.id)">Confirm</button></template>
            </div>
          </div>
        </div>
        <p v-else class="gx-note">No maps on this comma yet.</p>
        <p v-if="data.loading && !data.regions.length" role="status">Loading the list of maps…</p>
        <template v-if="data.regions.length">
          <div class="gx-map-manager__picker"><label for="nav-map-search">Find a state, province or country</label>
            <input id="nav-map-search" class="gx-field" type="search" v-model="search" placeholder="Ontario, Michigan…"></div>
          <div class="gx-map-manager__regions">
            <details v-for="group in groups" :key="group.country" :open="search.trim() ? true : undefined">
              <summary>{{ group.country }}</summary>
              <div v-for="row in group.rows" :key="row.id" class="gx-map-manager__region">
                <div><strong>{{ row.name }}</strong><small>{{ formatBytes(row.size) }}</small></div>
                <button type="button" class="gx-btn gx-btn--tonal" :disabled="locked" :aria-label="'Download ' + row.name" @click="act('download', row.id)">Download</button>
              </div>
            </details>
          </div>
          <p class="gx-note">Map data © OpenStreetMap contributors, prepared by Protomaps.</p>
        </template>
      </div>
    </section>`,
}
