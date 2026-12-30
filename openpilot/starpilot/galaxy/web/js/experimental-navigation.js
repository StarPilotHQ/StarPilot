import { GxNotice } from "./notice.js"
import { describeProgress } from "./models.js"
import { NavModelMapsPanel } from "./nav-model-maps.js"
import { formatBytes } from "./offline-road-maps.js"
import { PollTimer, connectionError } from "./polling.js"
import { refreshRestartNeeds } from "./restart-needs.js"
import { reportSave } from "./save-feedback.js"
import { requestJson } from "./startup.js"

const KEY = "NavAutoDrive"
const flag = (value) => value === null || typeof value === "boolean"

export function validSetup(value) {
  return !!value && typeof value.enabled === "boolean" && typeof value.parked === "boolean" && flag(value.supported) && flag(value.blindSpot)
}

export function navModels(data) {
  return (Array.isArray(data?.models) ? data.models : []).filter((model) => model?.navAware === true && model.requiresGpu === true)
    .sort((a, b) => (b.navRecommended === true) - (a.navRecommended === true))
}

export const ExperimentalNavigationPanel = {
  name: "ExperimentalNavigationPanel",
  components: { GxNotice, NavModelMapsPanel },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  data: () => ({ setup: null, manager: null, maps: null, busy: false, error: "", modelError: "" }),
  created() { this.poller = new PollTimer({ read: () => this.load(), interval: 2500 }) },
  mounted() {
    if (this.mode !== "local") return
    this.visibility = () => document.hidden ? this.stop() : this.start()
    document.addEventListener("visibilitychange", this.visibility)
    if (!document.hidden) this.start()
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.stop() },
  computed: {
    enabled() { return this.setup?.enabled === true },
    gpu() { return this.manager ? this.manager.gpuAvailable === true : null },
    models() { return navModels(this.manager) },
    selected() { return this.models.find((model) => model.value === this.manager.activeBigModel && model.installed) || null },
    downloading() { return this.manager?.downloading === true && this.manager.refreshing !== true },
    progress() { return this.downloading ? describeProgress(this.manager, this.models) : null },
    mapReady() { return !!this.maps?.regions.some((row) => row.installed) },
    left() { return this.enabled ? [this.gpu, !!this.selected, this.mapReady].filter((done) => !done).length : 0 },
  },
  methods: {
    formatBytes,
    start() { this.stop(); this.active = true; this.poller.start(); return this.load() },
    stop() { this.active = false; this.poller.stop() },
    async request(path, body = null) {
      const { response, data } = await requestJson(path, { timeout: 10000, withResponse: true,
        request: body === null ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } })
      if (response.status === 401) { this.stop(); this.unauthorized(); throw new Error("Sign in to Galaxy") }
      if (!response.ok) throw new Error(data?.error || "Galaxy could not be reached. Try again shortly.")
      return data
    },
    async load() {
      if (!this.active || this.busy) return
      try {
        const [setup, manager] = await Promise.all([this.request("./api/navigation/experimental"), this.request("./api/models/manager")])
        if (!this.active || this.busy) return
        if (!validSetup(setup) || !Array.isArray(manager?.models)) throw new Error("Galaxy could not read the navigation setup. Reload to try again.")
        this.setup = setup
        this.manager = manager
        this.error = ""
      } catch (error) { if (this.active) this.error = connectionError(error) }
    },
    async run(operation, field) {
      if (this.busy) return
      this.busy = true
      this[field] = ""
      try { await operation() } catch (error) { this[field] = connectionError(error) } finally { this.busy = false }
      await this.load()
    },
    save(on) {
      return this.run(() => reportSave(async () => {
        const page = await this.request("./api/settings/pages/vehicle")
        const row = page.rows.findIndex((item) => item.id === KEY)
        if (row < 0 || !page.rows[row].available) throw new Error("Park your car, then try again.")
        const value = on ? "On" : "Off"
        if (page.rows[row].value !== value) {
          const { intent } = await this.request("./api/settings/preview", { view: page.view, row, value })
          const result = await this.request("./api/settings/confirm", { intent, confirmed: true })
          if (result?.saved !== true) throw new Error("The change could not be confirmed. Try again.")
          refreshRestartNeeds()
        }
        this.setup = { ...this.setup, enabled: on }
        return true
      }), "error")
    },
    download(model) {
      return this.run(() => this.request("./api/models/download", { model: model.value, ...(this.gpu ? {} : { allowGpuWithoutGpu: true }) }), "modelError")
    },
    cancel() { return this.run(() => this.request("./api/models/cancel", { jobId: this.manager.jobId }), "modelError") },
    use(model) {
      return this.run(async () => {
        await this.request("./api/models/active", { profile: "big", model: model.value })
        refreshRestartNeeds()
      }, "modelError")
    },
  },
  template: `
    <div class="gx-stack">
      <p v-if="mode !== 'local'" class="gx-note">Connect to your comma to set up Experimental Navigation.</p>
      <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>
      <p v-if="mode === 'local' && !setup && !error" role="status" class="gx-note">Connecting to your comma…</p>
      <template v-if="setup">
        <section class="gx-card gx-step" aria-label="Experimental Navigation">
          <label class="gx-row gx-row--borderless">
            <span class="gx-row__info"><span class="gx-row__label">Experimental Navigation</span>
              <small class="gx-row__desc">With a route set, steers through its turns, forks and exits, slows for them and prompts lanes and signals. Applies next drive.</small></span>
            <span class="gx-switch"><input type="checkbox" role="switch" aria-label="Experimental Navigation" :checked="enabled"
              :disabled="busy || !setup.parked || !setup.supported" @change="$event.target.checked = enabled; save(!enabled)"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></span>
          </label>
          <p v-if="setup.supported === null" class="gx-note">Start your car once so StarPilot can identify it.</p>
          <p v-else-if="!setup.supported" class="gx-note">StarPilot can't steer this car, so this is unavailable.</p>
          <p v-else-if="!setup.parked" class="gx-note">Park your car to change this.</p>
          <p v-else-if="!enabled" class="gx-note">Turn it on to set up the rest.</p>
          <p v-else class="gx-note" role="status">{{ left && gpu && selected ? selected.label + ' needs a map to follow your route. Download one below.' : left ? 'No navigation model is running yet, so your driving model cannot see your route. StarPilot will still slow down and steer for its turns. Finish the steps below to use a navigation model.' : 'Everything is ready for your next drive.' }}</p>
        </section>
        <ol v-if="enabled" class="gx-steps" aria-label="Setup steps">
          <li class="gx-card gx-step" :class="{ 'gx-step--done': gpu }">
            <div class="gx-step__head"><span class="gx-step__num"><i v-if="gpu" class="bi bi-check-lg" role="img" aria-label="Done"></i><template v-else>1</template></span>
              <div><h2>External GPU</h2><p>{{ gpu ? 'Found.' : 'Not found. Navigation models need one. Check that it is plugged in and has power.' }}</p></div></div>
          </li>
          <li class="gx-card gx-step" :class="{ 'gx-step--done': selected }">
            <div class="gx-step__head"><span class="gx-step__num"><i v-if="selected" class="bi bi-check-lg" role="img" aria-label="Done"></i><template v-else>2</template></span>
              <div><h2>Navigation model</h2><p>{{ selected ? selected.label + ' is selected.' : 'Download one, then select it.' }}</p></div></div>
            <div class="gx-step__body">
              <GxNotice v-if="modelError" tone="danger">{{ modelError }}</GxNotice>
              <div v-if="progress" role="status" class="gx-map-manager__picker">
                <p>{{ progress.title || 'Downloading' }}{{ progress.name ? ' · ' + progress.name : '' }}{{ progress.percent === null ? '' : ' · ' + progress.percent + '%' }}</p>
                <div v-if="progress.percent !== null" class="gx-offline-roads__bar"><i :style="{ width: progress.percent + '%', background: 'var(--primary)' }"></i></div>
                <div><button type="button" class="gx-btn gx-btn--tonal" :disabled="busy" @click="cancel">Cancel download</button></div>
              </div>
              <div v-if="models.length" class="gx-map-manager__regions">
                <div v-for="model in models" :key="model.value" class="gx-map-manager__region">
                  <div><strong>{{ model.label }}</strong> <span v-if="model.navRecommended === true" class="gx-pill gx-nav-recommended"><i class="bi bi-star-fill" aria-hidden="true"></i> Recommended</span>
                    <small>{{ model === selected ? 'Selected' : model.installed ? 'Downloaded' : model.checking ? 'Checking…' : formatBytes(model.artifactSize) }}</small></div>
                  <button v-if="model.installed && model !== selected" type="button" class="gx-btn gx-btn--tonal" :disabled="busy || downloading" :aria-label="'Select ' + model.label" @click="use(model)">Select</button>
                  <button v-else-if="!model.installed && !model.checking && model.downloadAvailable" type="button" class="gx-btn gx-btn--tonal" :disabled="busy || manager.downloading || manager.capabilities?.download === false" :aria-label="'Download ' + model.label" @click="download(model)">Download</button>
                </div>
              </div>
              <p v-else class="gx-note">No navigation models are listed yet. Check the comma's internet connection.</p>
            </div>
          </li>
          <li class="gx-card gx-step" :class="{ 'gx-step--done': mapReady }">
            <div class="gx-step__head"><span class="gx-step__num"><i v-if="mapReady" class="bi bi-check-lg" role="img" aria-label="Done"></i><template v-else>3</template></span>
              <div><h2>Map for your area</h2><p>The navigation model needs it to follow your route. Download each state, province or country you drive in.</p></div></div>
            <div class="gx-step__body"><NavModelMapsPanel embedded :mode="mode" :unauthorized="unauthorized" @update="maps = $event" /></div>
          </li>
          <li class="gx-card gx-step">
            <div class="gx-step__head"><span class="gx-step__num"><i class="bi bi-info-lg" aria-hidden="true"></i></span>
              <div><h2>Route lane changes</h2><p>{{ setup.blindSpot ? 'When StarPilot asks you to move over, signal, then nudge the wheel to start the lane change. It waits while your blind spot sensors see a car.' : 'When StarPilot asks you to move over, check that the lane is clear, signal, then nudge the wheel to start the lane change. No blind spot sensors were found on this car, so nothing else watches that lane.' }} If you turned on Automatic Lane Changes, your signal starts it without a nudge.</p></div></div>
          </li>
        </ol>
      </template>
    </div>`,
}
