import { abortable } from "./polling.js"
import { guardUnload } from "./unload-guard.js"
import { GxNotice } from "./notice.js"
import { GalaxySelect } from "./galaxy-select.js"
import { reportSave } from "./save-feedback.js"
import { reactive } from "../vendor/vue/vue.esm-browser.js"

const HEX = /^[0-9a-f]{64}$/
const SET_SPEED = "__starpilot_controller_action__:set_speed"
const string = (value, limit = 128) => typeof value === "string" && value.length <= limit && !/[\x00-\x1f\x7f]/.test(value)
const key = (value) => value === null || (string(value) && value.length > 0)
const integer = (value, max) => Number.isInteger(value) && value >= 0 && value <= max
const validSpeed = (value) => integer(value, 145) && value >= 5
const draftFrom = (status) => ({ revision: status.revision, enabled: status.enabled,
  slots: status.slots.slice(3).map((slot) => slot.key), speeds: status.slots.slice(3).map((slot) => slot.value ?? null) })
const matchesDraft = (status, draft) => draft.enabled === status.enabled && status.slots.slice(3).every(
  (slot, index) => draft.slots[index] === slot.key && draft.speeds[index] === (slot.value ?? null))

export function validControllersStatus(data) {
  if (data?.version !== 1 || typeof data.available !== "boolean" || typeof data.editable !== "boolean" ||
      typeof data.enabled !== "boolean" || typeof data.valid !== "boolean" || !HEX.test(data.revision) ||
      (data.speedUnit !== undefined && !["mph", "km/h"].includes(data.speedUnit)) ||
      !Array.isArray(data.devices) || data.devices.length > 32 || !Array.isArray(data.slots) || data.slots.length !== 13 ||
      !Array.isArray(data.options) || data.options.length > 228 + 6 * 8 || !Array.isArray(data.bindings) || data.bindings.length > 128 ||
      typeof data.testing !== "boolean") return false
  if (!data.devices.every((device) => string(device?.id, 256) && device.id && string(device.name, 80) &&
      [3, 5].includes(device.bus))) return false
  if (!data.slots.every((slot, index) => slot?.index === index && string(slot.label, 80) &&
      key(slot.key) && typeof slot.available === "boolean" &&
      (slot.value === undefined || index >= 3 && slot.key === SET_SPEED && validSpeed(slot.value)))) return false
  if (!data.options.every((option) => key(option?.key) && option.key !== null &&
      string(option.label, 80) && string(option.section, 80))) return false
  if (new Set(data.options.map((option) => option.key)).size !== data.options.length) return false
  if (!data.bindings.every((binding) => string(binding?.deviceId, 256) && binding.deviceId &&
      string(binding.name, 80) && integer(binding.code, 65551) && integer(binding.slot, 12))) return false
  if (data.learning !== null && (!integer(data.learning?.slot, 12) ||
      !Number.isFinite(data.learning.expiresIn) || data.learning.expiresIn < 0 || data.learning.expiresIn > 20)) return false
  if (data.lastPress !== null && (!string(data.lastPress?.deviceId, 256) ||
      !integer(data.lastPress.code, 65551) || (data.lastPress.slot !== null && !integer(data.lastPress.slot, 12)) ||
      typeof data.lastPress.executed !== "boolean" || !string(data.lastPress.message, 200))) return false
  return true
}

export class ControllersFeed {
  constructor({ publish, unauthorized = () => {}, fetcher = (...args) => fetch(...args),
                later = (fn, ms) => setTimeout(fn, ms), cancelTimer = (id) => clearTimeout(id) }) {
    Object.assign(this, { publish, unauthorized, fetcher, later, cancelTimer })
    this.active = false
    this.generation = 0
    this.request = this.timeout = this.poll = null
    this.status = null
    this.busy = false
    this.error = ""
  }

  emit(replaceDraft = false) {
    this.publish({ status: this.status, busy: this.busy, error: this.error,
      ...(replaceDraft && this.status ? { draft: draftFrom(this.status) } : {}) })
  }
  stop() {
    if (this.active && this.status?.editable && (this.status.learning || this.status.testing)) {
      this.fetcher("./api/controllers/action", { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operation: "cancel" }) }).catch(() => {})
    }
    this.active = false
    this.generation++
    this.request?.abort()
    if (this.timeout !== null) this.cancelTimer(this.timeout)
    if (this.poll !== null) this.cancelTimer(this.poll)
    this.request = this.timeout = this.poll = null
    this.status = null
    this.busy = false
    this.error = ""
    this.emit()
  }
  start() { this.stop(); this.active = true; return this.refresh() }

  async run(payload = null, replaceDraft = false) {
    if (!this.active) return null
    if (this.request) {
      if (payload === null || this.busy) return null
      this.request.abort()
      this.cancelTimer(this.timeout)
      this.generation++
    }
    if (this.poll !== null) this.cancelTimer(this.poll)
    this.poll = null
    const generation = this.generation, request = new AbortController()
    this.request = request
    this.busy = payload !== null || this.status === null
    this.emit()
    this.timeout = this.later(() => request.abort(), 6000)
    let accepted = false
    let failure = "Controller Buttons are unavailable. Reconnecting automatically…"
    try {
      const response = await abortable(request.signal, () => this.fetcher(payload === null ? "./api/controllers/status" : "./api/controllers/action", {
        credentials: "same-origin", cache: "no-store", signal: request.signal,
        ...(payload === null ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }),
      }))
      if (!this.active || generation !== this.generation || request.signal.aborted) return null
      if (response.status === 401) { this.stop(); this.unauthorized(); return null }
      if (response.status === 403) { failure = "Turn off the vehicle to change controller buttons."; throw new Error() }
      if (response.status === 409) { failure = "Controller settings changed. Reload them before saving."; throw new Error() }
      if (response.status === 429) { failure = "Controller is busy. Try again shortly."; throw new Error() }
      if (!response.ok) throw new Error()
      const data = await abortable(request.signal, () => response.json())
      if (!this.active || generation !== this.generation || request.signal.aborted) return null
      if (!validControllersStatus(data)) { failure = "Controller Buttons returned an unsupported status. Try again."; throw new Error() }
      this.status = data
      accepted = true
      this.error = ""
      return data
    } catch {
      if (this.active && generation === this.generation) this.error = failure
      return null
    } finally {
      if (this.request === request) {
        if (this.timeout !== null) this.cancelTimer(this.timeout)
        this.request = this.timeout = null
        this.busy = false
        this.emit(accepted && (replaceDraft || payload?.operation === "save"))
        if (this.active && this.poll === null) this.poll = this.later(() => { this.poll = null; this.refresh() }, 2000)
      }
    }
  }
  refresh(replaceDraft = false) { return this.run(null, replaceDraft) }
  action(payload) { return this.run(payload) }
}

export const ControllersPage = {
  components: { GalaxySelect, GxNotice },
  props: { go: { type: Function, default: path => { location.hash = path } }, mode: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  setup(props) {
    const state = reactive({ status: null, busy: false, error: "", draft: null })
    const feed = new ControllersFeed({ unauthorized: props.unauthorized, publish(update) {
      const prior = state.status
      Object.assign(state, update)
      if (update.status === null) state.draft = null
      else if (update.status && (!state.draft || (prior && state.draft.revision === prior.revision &&
          matchesDraft(prior, state.draft)))) {
        state.draft = draftFrom(update.status)
      }
    } })
    return { state, feed, setSpeedKey: SET_SPEED }
  },
  computed: {
    dirty() { return !!this.state.status && !!this.state.draft && !matchesDraft(this.state.status, this.state.draft) },
    changed() { return !!this.state.status && !!this.state.draft && this.state.draft.revision !== this.state.status.revision },
    editable() { return !!this.state.status?.editable && !this.changed },
    canEdit() { return this.editable && !this.state.busy },
    favorites() { return this.state.status?.slots.slice(0, 3) || [] },
    actions() { return this.state.status?.slots.slice(3) || [] },
    speedRange() { return this.state.status?.speedUnit === "km/h" ? [8, 145] : [5, 90] },
  },
  mounted() {
    this._stopUnloadGuard = guardUnload(() => this.dirty || this.state.busy)
    this.visibility = () => { if (this.mode === "local" && !document.hidden) this.feed.start(); else this.feed.stop() }
    document.addEventListener("visibilitychange", this.visibility)
    this.visibility()
  },
  beforeUnmount() { this._stopUnloadGuard(); document.removeEventListener("visibilitychange", this.visibility); this.feed.stop() },
  watch: { mode() { this.visibility() } },
  methods: {
    reload() { return this.feed.refresh(true) },
    assign(index, key) {
      this.state.draft.slots[index] = key || null
      return this.save()
    },
    speed(index, event) {
      const field = event.target, speed = field.value === "" ? null : field.valueAsNumber
      if (speed !== null && (!validSpeed(speed) || speed < this.speedRange[0] || speed > this.speedRange[1])) {
        field.reportValidity()
        field.value = this.state.draft.speeds[index] ?? ""
        return
      }
      this.state.draft.speeds[index] = speed
      return this.save()
    },
    async save() {
      if (!this.canEdit || !this.dirty) return
      const { speeds, slots } = this.state.draft
      const speedValues = Object.fromEntries(speeds.flatMap((speed, index) => slots[index] === SET_SPEED && speed !== null ? [[index, speed]] : []))
      const saved = await reportSave(() => this.feed.action({ operation: "save", revision: this.state.draft.revision,
        enabled: this.state.draft.enabled, slots: slots.map((value) => value || null), speedValues }))
      if (!saved && this.state.status) this.state.draft = draftFrom(this.state.status)
      return saved
    },
    learn(slot) {
      if (this.canEdit && !this.dirty && integer(slot, 12)) return this.feed.action({ operation: "learn", revision: this.state.status.revision, slot })
    },
    slotBindings(slot) { return (this.state.status?.bindings || []).filter((binding) => binding.slot === slot) },
    cancel() { if (this.state.status?.learning) return this.feed.action({ operation: "cancel" }) },
    test() { if (this.canEdit) return this.feed.action({ operation: "test", enabled: !this.state.status.testing }) },
    remove(binding) {
      if (this.canEdit && !this.dirty) return this.feed.action({ operation: "remove", revision: this.state.status.revision,
        deviceId: binding.deviceId, code: binding.code })
    },
  },
  template: `
    <section class="gx-driving" aria-label="Controllers">
      <header class="gx-settings__header gx-page-header"><div><h1>Controllers</h1><p>Assign buttons and test your connected controllers.</p></div></header>
    <div class="gx-stack gx-controllers" :inert="state.busy" :aria-busy="state.busy || undefined">
    <section class="gx-card" aria-label="Controller Buttons">
      <div class="gx-section__header"><i class="bi bi-controller" aria-hidden="true"></i><span class="gx-section__title">Controller Buttons</span></div>
      <div class="gx-panel gx-stack">
      <p>Assign USB or Bluetooth controller buttons to Quick Select and driving screen actions. This does not control steering, gas, or brakes. Turn off the vehicle to edit.</p>
      <p v-if="mode !== 'local'" class="gx-note">Connect to local Galaxy to manage controller buttons.</p>
      <template v-else>
        <GxNotice :tone="state.error ? 'danger' : 'info'" v-if="state.error || !state.status || !state.status.available">
          {{ state.error || (!state.status ? 'Checking attached controllers…' : 'Controller Buttons are unavailable. Reconnecting automatically…') }}
        </GxNotice>
        <template v-if="state.status?.available">
          <GxNotice v-if="!state.status.editable" tone="warn">Turn off the vehicle to change controller buttons.</GxNotice>
          <GxNotice v-if="changed" tone="warn">Controller settings changed. Reload before saving.<template #actions><button class="gx-btn gx-btn--tonal" type="button" @click="reload">Reload</button></template></GxNotice>
          <div class="gx-row gx-row--borderless"><div class="gx-row__info"><span class="gx-row__label">Enable assigned controller buttons</span></div>
            <label class="gx-switch"><input type="checkbox" role="switch" aria-label="Enable assigned controller buttons" v-model="state.draft.enabled" :disabled="!canEdit" @change="save"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label></div>
          <h2>Attached Controllers</h2>
          <p v-if="!state.status.devices.length" class="gx-note">No controller is attached. Plug in a USB controller or <a class="gx-link" href="#/bluetooth">pair in Bluetooth</a>.</p>
          <div v-for="device in state.status.devices" :key="device.id" class="gx-row gx-controllers__row"><div class="gx-row__info"><span class="gx-row__label">{{ device.name }}</span><span class="gx-row__desc">{{ device.bus === 3 ? 'USB' : 'Bluetooth' }}</span></div></div>
          <div class="gx-driving__actions gx-actions"><button class="gx-btn gx-btn--tonal" type="button" :disabled="!editable" @click="test">{{ state.status.testing ? 'Stop test' : 'Test buttons (20s)' }}</button></div>
          <p v-if="state.status.testing" class="gx-note">Button test shows input without running its action.</p>
          <GxNotice v-if="state.status.lastPress" tone="info">{{ state.status.lastPress.message }}</GxNotice>
        </template>
      </template></div>
    </section>
    <template v-if="mode === 'local' && state.status?.available">
    <section class="gx-card" aria-label="Favorite Buttons">
      <div class="gx-section__header"><i class="bi bi-star" aria-hidden="true"></i><span class="gx-section__title">Favorite Buttons</span></div>
      <div class="gx-panel gx-stack">
          <div v-for="slot in favorites" :key="slot.index" class="gx-controllers__slot">
          <div class="gx-row gx-controllers__row"><div class="gx-row__info"><span class="gx-row__label">{{ slot.label }}</span>
            <span class="gx-row__desc">{{ slot.key ? 'Available when its control is ready' : 'Not assigned' }}</span></div>
            <button class="gx-btn gx-btn--tonal" type="button" :disabled="!editable || dirty || !!state.status.learning" @click="learn(slot.index)">Learn Button</button></div>
            <p v-if="state.status.learning?.slot === slot.index" class="gx-controllers__learning" role="status">Press a button for {{ slot.label }} within {{ Math.ceil(state.status.learning.expiresIn) }} seconds.
              <button class="gx-btn gx-btn--text" type="button" @click="cancel">Cancel Learning</button></p>
            <ul v-if="slotBindings(slot.index).length" class="gx-controllers__bindings" :aria-label="'Buttons learned for ' + slot.label">
              <li v-for="binding in slotBindings(slot.index)" :key="binding.deviceId + ':' + binding.code"><i class="bi bi-dpad" aria-hidden="true"></i><span>{{ binding.name }} · Button {{ binding.code }}</span>
                <button class="gx-btn gx-btn--text" type="button" :aria-label="'Remove ' + binding.name + ' button ' + binding.code + ' from ' + slot.label" :disabled="!editable || dirty" @click="remove(binding)">Remove</button></li></ul>
          </div>
      </div>
    </section>
    <section class="gx-card" aria-label="Action Buttons">
      <div class="gx-section__header"><i class="bi bi-lightning" aria-hidden="true"></i><span class="gx-section__title">Action Buttons</span></div>
      <div class="gx-panel gx-stack">
          <div v-for="slot in actions" :key="slot.index" class="gx-controllers__slot">
          <div class="gx-row gx-controllers__row"><div class="gx-row__info gx-controllers__selector"><label class="gx-row__label">{{ slot.label }}
              <GalaxySelect class="gx-field" :aria-label="slot.label + ' action'" :value="state.draft.slots[slot.index - 3] ?? ''" :disabled="!canEdit" @change="assign(slot.index - 3, $event.target.value)">
                <option value="">No action</option><option v-for="option in state.status.options" :key="option.key" :value="option.key">{{ option.section }} · {{ option.label }}</option>
              </GalaxySelect></label>
              <label v-if="state.draft.slots[slot.index - 3] === setSpeedKey">Target speed ({{ state.status.speedUnit || 'mph' }})
                <input class="gx-field" type="number" :min="speedRange[0]" :max="speedRange[1]" step="1" :aria-label="slot.label + ' target speed'"
                  :value="state.draft.speeds[slot.index - 3] ?? ''" :disabled="!canEdit" @change="speed(slot.index - 3, $event)">
              </label></div>
            <button class="gx-btn gx-btn--tonal" type="button" :disabled="!editable || dirty || !!state.status.learning" @click="learn(slot.index)">Learn Button</button></div>
            <p v-if="state.status.learning?.slot === slot.index" class="gx-controllers__learning" role="status">Press a button for {{ slot.label }} within {{ Math.ceil(state.status.learning.expiresIn) }} seconds.
              <button class="gx-btn gx-btn--text" type="button" @click="cancel">Cancel Learning</button></p>
            <ul v-if="slotBindings(slot.index).length" class="gx-controllers__bindings" :aria-label="'Buttons learned for ' + slot.label">
              <li v-for="binding in slotBindings(slot.index)" :key="binding.deviceId + ':' + binding.code"><i class="bi bi-dpad" aria-hidden="true"></i><span>{{ binding.name }} · Button {{ binding.code }}</span>
                <button class="gx-btn gx-btn--text" type="button" :aria-label="'Remove ' + binding.name + ' button ' + binding.code + ' from ' + slot.label" :disabled="!editable || dirty" @click="remove(binding)">Remove</button></li></ul>
          </div>
      </div>
    </section>
    </template>
    </div></section>`,
}
