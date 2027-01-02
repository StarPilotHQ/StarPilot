import { ZeroGPage, StarBoardPreview } from "./zerog.js"
import { categoryBar } from "./controls-category-selector.js"
import { DeviceNameSettings } from "./device-picker.js"
import { WikiHelp } from './wiki-help.js'
import { GxCollapse } from './disclosure.js'
import { requestJson } from "./startup.js"
import { GxSaveDialog } from "./dialog.js"
import { GxState } from "./state.js"
import { abortable, connectionError } from "./polling.js"
import { reactive, nextTick, defineAsyncComponent } from "../vendor/vue/vue.esm-browser.js"
import { GalaxySettingRow, settingControl } from "./galaxy-setting-row.js"
import { closeAlphaWhy } from "./alpha-why.js"
import { ReverseProxySettings } from "./reverse-proxy.js"
import { AppReminderSettings } from "./app-reminder.js"
import { OnroadLayoutPage } from "./onroad-layout.js"
import { FavoritesPage } from "./favorites.js"
import { SoundPacks } from "./sound-packs.js"
import { CloudProviderPage } from "./cloud-provider.js"
import { GxNotice } from "./notice.js"
import { refreshRestartNeeds } from "./restart-needs.js"
import { PhoneNotifications } from "./phone-notifications.js"
import { route } from "./route-state.js"
import { settingLevel, settingVisible, saveSettingsMode } from "./settings-levels.js"
import { groupSettings, settingBrief, settingParent } from "./setting-groups.js"
import { SentryNotifications } from "./sentry-notifications.js"

const CamerasPage = defineAsyncComponent(() => import("./cameras.js").then(module => module.CamerasPage))
const ModelsPage = defineAsyncComponent(() => import("./models.js").then(module => module.ModelsPage))
const VehicleControlsPage = defineAsyncComponent(() => import("./vehicle-controls.js").then(module => module.VehicleControlsPage))

const post = (fetcher, path, body, signal) => fetcher(path, {
  method: "POST", credentials: "same-origin", cache: "no-store", signal,
  headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
})

export const SETTINGS_SECTIONS = Object.freeze([
  { id: "lateral", label: "Lateral (Steering)", icon: "bi-arrows-move", pages: ["aol", "lane_change", "lane", "torque", "torque/developer"] },
  { id: "longitudinal", label: "Longitudinal (Speed & Following)", icon: "bi-speedometer2", pages: ["profiles", "curve", "slc", "personalities", "aggressive", "standard", "relaxed", "traffic", "profiles/developer"] },
  { id: "wheel", label: "Wheel Controls", icon: "bi-controller", pages: ["wheel"] },
  { id: "visual", label: "Visual (Display & UI)", icon: "bi-eye", pages: ["display", "appearance", "ui_layout", "favorites"] },
  { id: "cameras", label: "Camera Settings", icon: "bi-camera-video", pages: ["pip", "sentry", "vasm"] },
  { id: "sounds", label: "Sounds & Alerts", icon: "bi-volume-up", pages: ["sounds"] },
  { id: "vehicle", label: "Vehicle", icon: "bi-car-front", pages: ["vehicle"] },
  { id: "phone", label: "Phone", icon: "bi-phone", pages: [] },
  { id: "device", label: "Device & System", icon: "bi-hdd", pages: ["power", "recording", "browser_preferences", "localization", "developer"] },
  { id: "connections", label: "Connections", icon: "bi-wifi", pages: ["data", "starport_options"] },
])

// A card lists its settings group's pages and its tools together; `items` sets the order, unlisted pages come first.
const controlCategory = ({ cards = [], groups = cards.map(card => card.group).filter(Boolean), ...category }) =>
  ({ ...category, cards, groups, tools: cards.flatMap(card => (card.items || []).filter(item => item.startsWith("/"))) })
// Installed modules open this editor directly. ZeroG owns its menu entry.
const MODULE_SETTINGS = controlCategory({ id: "zerog", label: "ZeroG", icon: "bi-layers" })
export const CONTROL_CATEGORIES = Object.freeze([
  { id: "driving", label: "Driving", icon: "bi-car-front", cards: [
    { id: "lateral", group: "lateral" },
    { id: "longitudinal", group: "longitudinal", items: ["/driving/longitudinal-curves"] },
    { id: "wheel", label: "Wheel & Controllers", group: "wheel", items: ["/bluetooth/controllers"] },
    { id: "tuning", label: "Tuning", icon: "bi-sliders2", items: ["/tuning", "/tuning/plots"] },
  ] },
  { id: "visual", label: "Visual", icon: "bi-eye", cards: [
    { id: "visual", plain: true, group: "visual", items: ["/theme_maker", "/controls/page/favorites", "display"] },
  ] },
  { id: "cameras", label: "Cameras", icon: "bi-camera-video", groups: ["cameras"], cards: [
    { id: "cameras", plain: true, items: ["/cameras/live", "/cameras/events", "/cameras/pip", "/cameras/vasm"] },
  ] },
  { id: "sounds", label: "Sounds", icon: "bi-volume-up", cards: [
    { id: "sounds", plain: true, group: "sounds", items: ["/starport/audio"] },
  ] },
  { id: "models", label: "Models", icon: "bi-cpu" },
  { id: "navigation", label: "Nav Settings", icon: "bi-map", cards: [
    { id: "navigation", plain: true, items: ["/navigation", "/navigation/maps", "/navigation/setup", "/navigation/experimental"] },
  ] },
  { id: "vehicle", label: "Vehicle", icon: "bi-car-front", groups: ["vehicle"] },
  { id: "phone", label: "Phone", icon: "bi-phone", groups: ["phone"] },
  { id: "connections", label: "Connections", icon: "bi-wifi", cards: [
    { id: "connections", plain: true, group: "connections", items: ["/networks", "/bluetooth", "/bluetooth/uniden", "/starport", "starport_options", "/galaxy", "/controls/page/data"] },
  ] },
  { id: "system", label: "System", icon: "bi-hdd", cards: [
    { id: "device", group: "device", items: ["/settings/recovery", "/device-preferences"] },
    { id: "logs", label: "Logs & Help", icon: "bi-life-preserver", items: ["/logs/help", "/logs/troubleshoot", "/logs/monitor", "/logs/crashes", "/logs/tmux"] },
  ] },
].map(controlCategory))
const EXTRA_TOOLS = {
  "/driving/longitudinal-curves": ["Longitudinal Curves", "Edit speed and following curves", "bi-graph-up"],
  "/tuning/plots": ["Live Plots", "View live driving data", "bi-graph-up"],
  "/device-preferences": ["Force Drive State", "Select a temporary drive state", "bi-car-front"],
  "/settings/recovery": ["Changed Settings", "Review and reset settings that differ from defaults", "bi-arrow-counterclockwise"],
  "/controls/page/favorites": ["Quick Select", "Choose shortcuts for your driving screen", "bi-star"],
  "/controls/page/data": ["Data & Connections", "Configure cloud services and remote access", "bi-cloud"],
}
export function controlToolsForCategory(category, tools, pageLevels = {}, advanced = true) {
  const all = tools.flatMap(tool => [tool, ...(tool.children || [])])
  return category.tools.map(path => {
    // A page's first tab shares its address; list the tab.
    const tool = all.findLast(item => item.path === path)
    const extra = EXTRA_TOOLS[path]
    return tool || (extra ? { path, name: extra[0], description: extra[1], icon: extra[2] } : null)
  }).filter(tool => {
    if (!tool) return false
    const page = tool.path.startsWith("/controls/page/") ? tool.path.slice("/controls/page/".length) : null
    return !page || settingVisible({ levels: pageLevels[page] }, advanced)
  })
}

const readControlPreference = (key, fallback) => { try { return localStorage.getItem(key) || fallback } catch { return fallback } }
const saveControlPreference = (key, value) => { try { localStorage.setItem(key, value) } catch {} }

// Crop numeric rows and the inline editor row are controlled from the dedicated
// Adj Spot Camera page; they stay writable through the settings API for the
// widget/VASM editor but must not surface in the generic toggles list.
export const isPipCropRow = (row) => ["Visual camera crop editor", "Camera crop size", "Restore default camera crop"].includes(row.label) ||
  /^Vehicle (left|right) crop/.test(row.label || "")

const SECTION_LINKS = {
  sounds: [{ label: "Sounds & Alerts", page: "sounds", value: "Adjust alert volumes and manage sound packs" }],
  device: [
    { label: "Power & Cooling", page: "power", value: "Adjust parked shutdown limits and supported fan cooling" },
    { label: "Recording & Uploads", page: "recording", value: "Manage microphone audio and cabin camera video for driver monitoring" },
    { label: "Browser Preferences", page: "browser_preferences", value: "Manage preferences for this browser" },
    { label: "Localization", page: "localization", value: "Choose language, units and regional preferences" },
    { label: "Developer", page: "developer", value: "Advanced driving and display settings" },
  ],
  connections: [{ label: "StarPort Options", page: "starport_options", value: "Manage Android Auto connection options" }],
  visual: [
    { label: "Display", page: "display", value: "Adjust screen brightness and display timing" },
  ],
}

const controlIcon = (page, fallback) => ({ aol: "bi-car-front", lane_change: "bi-sign-turn-right", lane: "bi-distribute-vertical", torque: "bi-speedometer", "torque/developer": "bi-wrench-adjustable", profiles: "bi-sliders", curve: "bi-sign-turn-slight-right", slc: "bi-signpost-2", personalities: "bi-people", wheel: "bi-controller", display: "bi-brightness-high", ui_layout: "bi-palette", favorites: "bi-star", pip: "bi-pip", sentry: "bi-shield-lock", sounds: "bi-volume-up", power: "bi-power", data: "bi-cloud", starport_options: "bi-phone", browser_preferences: "bi-window", localization: "bi-translate", developer: "bi-code-slash" })[page] || fallback

// Names for the pages the device lists itself, so shortcuts can offer them before it answers.
export const DEVICE_PAGES = Object.freeze({
  aol: "Always On Lateral", lane_change: "Lane Changes", lane: "Lane Centering", torque: "Steering & Torque",
  profiles: "Long Planner", curve: "Curve Speed Controller", slc: "Speed Limit Controller", wheel: "Wheel Controls",
})
// Everything a category page lists, as shortcut destinations.
export function categoryDestinations(category, tools) {
  const settings = category.cards.flatMap(card => {
    const section = SETTINGS_SECTIONS.find(item => item.id === card.group)
    const pages = SECTION_LINKS[card.group] || (section?.pages || []).filter(page => DEVICE_PAGES[page]).map(page => ({ page, label: DEVICE_PAGES[page] }))
    return pages.map(({ page, label, value }) => ({ path: "/controls/page/" + page, name: label, description: value, icon: controlIcon(page, section?.icon) }))
  })
  return [...settings, ...controlToolsForCategory(category, tools)]
}

const activeSettings = new Set()
const settingsPages = new Map()
let prefetchFeed = null
export function clearSettingsPages() {
  prefetchFeed?.stop()
  prefetchFeed = null
  settingsPages.clear()
}
export function prefetchSettingsPages(unauthorized = () => {}) {
  if (prefetchFeed || settingsPages.has("hub")) return
  const feed = new SettingsFeed({ publish: () => {}, unauthorized, cache: settingsPages })
  prefetchFeed = feed
  feed.start("hub").finally(() => {
    feed.stop()
    if (prefetchFeed === feed) prefetchFeed = null
  })
}
const settingsPreference = reactive({ mode: "simple", saving: false, revision: 0 })

// The Alpha Longitudinal switch is an Advanced setting. The lock explanation can be opened from any page (the
// Longitudinal Curves page too, before any settings page has loaded the saved mode), so it switches here.
// The lock explanation's "Go to" opens Vehicle Settings. When the address already is Vehicle Settings but another
// tab is showing, the open settings page switches to the asked section.
const sectionRequest = reactive({ id: "", count: 0 })
export function showSettingsSection(id) { sectionRequest.id = id; sectionRequest.count++ }

// A search result asks for its setting; the page that has it opens the card around it.
const settingRequest = reactive({ id: "" })
export function showSetting(id) { settingRequest.id = id }

export function advancedSettingsShown() { return settingsPreference.mode === "advanced" }
export async function showAdvancedSettings() {
  if (settingsPreference.mode === "advanced") return true
  if (settingsPreference.saving) return false
  settingsPreference.saving = true
  settingsPreference.revision++
  try {
    settingsPreference.mode = await saveSettingsMode("advanced")
  } catch {
    return false
  } finally {
    settingsPreference.saving = false
    settingsPreference.revision++
  }
  return settingsPreference.mode === "advanced"
}

export const settingsBusy = state => ["updating", "saving", "refreshing"].includes(state.status) || !!state.pending || !!state.reviewing

export function sentryMonitorStatus(data, error = "") {
  const subtitle = typeof data?.subtitle === "string" ? data.subtitle : ""
  const label = subtitle.split(":", 1)[0]
  if (error || !subtitle || label.startsWith("Waiting for monitor") || label === "Unavailable" || subtitle.includes("status is unavailable"))
    return { label: "Status unavailable", tone: "warning", detail: error ? "Reconnecting to the motion monitor…" : subtitle || "Checking motion monitor…" }
  if (label === "Monitoring motion") return { label: "Armed", tone: "armed", detail: subtitle }
  if (label.startsWith("Arming")) return { label, tone: "warning", detail: subtitle }
  return { label: "Disarmed", tone: "disarmed", detail: subtitle }
}

const refreshDelay = page => page === "hub" ? 10000 : page === "sentry" ? 1500 : globalThis.__galaxyBluetooth ? 15000 : 5000

export class SettingsFeed {
  constructor({ publish, unauthorized = () => { }, fetcher = (...args) => fetch(...args),
    later = (fn, ms) => setTimeout(fn, ms), cancelTimer = (id) => clearTimeout(id), cache = null }) {
    Object.assign(this, { publish, unauthorized, fetcher, later, cancelTimer, cache })
    this.active = false
    this.generation = 0
    this.request = null
    this.timer = null
    this.pollTimer = null
    this.polling = false
    this.saving = false
    this.page = "hub"
    this.data = null
    this.served = null
    this.pending = null
    this.error = ""
    this.visibility = () => {
      if (!globalThis.document?.hidden && this.active && this.page !== "browser_preferences" && !this.pending && !this.request && !this.saving)
        this.load(this.page, { keepData: true, quiet: true })
    }
  }

  stop() {
    activeSettings.delete(this)
    globalThis.document?.removeEventListener?.("visibilitychange", this.visibility)
    this.active = false
    this.generation++
    this.request?.abort()
    if (this.timer !== null) this.cancelTimer(this.timer)
    if (this.pollTimer !== null) this.cancelTimer(this.pollTimer)
    this.request = this.timer = this.pollTimer = null
    this.polling = false
    this.saving = false
    this.data = null
    this.pending = null
    this.error = ""
    this.publish({ status: "idle", data: null, pending: null, error: "" })
  }

  start(page = "hub") {
    this.stop()
    this.active = true
    activeSettings.add(this)
    globalThis.document?.addEventListener?.("visibilitychange", this.visibility)
    this.page = page
    return this.load(page)
  }

  async run(operation, { saving = false, background = false } = {}) {
    if (!this.active) return null
    const generation = ++this.generation
    this.request?.abort()
    if (this.timer !== null) this.cancelTimer(this.timer)
    if (this.pollTimer !== null) this.cancelTimer(this.pollTimer)
    this.pollTimer = null
    const request = new AbortController()
    this.request = request
    this.saving = saving
    this.polling = background
    let failed = false
    this.timer = this.later(() => {
      if (!this.active || generation !== this.generation || this.request !== request) return
      request.abort()
      this.generation++
      this.request = this.timer = null
      this.saving = false
      this.polling = false
      // A slow read keeps the copy already on screen; an unconfirmed save does not.
      const kept = !saving && this.data !== null && this.cache?.get(this.page) === this.data
      if (background || kept) this.expireMonitorStatus()
      else this.data = this.pending = null
      this.error = saving ? "Saving timed out. Checking saved values before another change." : "Settings could not connect. Reconnecting automatically…"
      this.publish({ status: this.data ? "ready" : "unavailable", data: this.data, pending: this.pending, error: this.error })
      this.scheduleParkedRefresh()
    }, 4000)
    try {
      const response = await abortable(request.signal, () => operation(request.signal))
      if (!this.active || generation !== this.generation || request.signal.aborted) return null
      const accessCode = response.status === 503 ? (await abortable(request.signal, () => response.clone().json().catch(() => null)))?.code : null
      if (!this.active || generation !== this.generation || request.signal.aborted) return null
      if (response.status === 401 || ["access_unavailable", "setup_required"].includes(accessCode)) {
        this.cache?.clear()
        this.stop()
        this.unauthorized()
        return null
      }
      if (response.status === 409) {
        const error = new Error("Saved settings changed. Refresh this page.")
        error.stale = true
        throw error
      }
      if (!response.ok) throw new Error(response.status === 503 ? "The device could not read these preferences. Reconnecting automatically…" : "The device could not complete the settings request. Check your connection and try again.")
      const data = await abortable(request.signal, () => response.json()).catch(() => { throw new Error("Galaxy could not load settings. Refresh to reconnect.") })
      if (!this.active || generation !== this.generation || request.signal.aborted) return null
      return data
    } catch (error) {
      failed = true
      if (this.active && generation === this.generation && !request.signal.aborted) {
        this.pending = null
        this.expireMonitorStatus()
        if (error?.stale) { this.data = null; this.cache?.delete(this.page) }
        this.publish({
          status: this.data ? "ready" : "unavailable", data: this.data, pending: null,
          error: this.error = connectionError(error)
        })
      }
      return null
    } finally {
      if (this.request === request) {
        if (this.timer !== null) this.cancelTimer(this.timer)
        this.request = this.timer = null
        this.saving = false
        this.polling = false
        if (failed) this.scheduleParkedRefresh()
      }
    }
  }

  expireMonitorStatus() {
    if (this.data?.page === "sentry") this.data = { ...this.data, subtitle: "Motion monitor status is unavailable. Reconnecting automatically…" }
  }

  scheduleParkedRefresh() {
    if (!this.active || this.page === "browser_preferences" || this.pending || this.request || this.saving || this.pollTimer !== null) return
    const generation = this.generation
    this.pollTimer = this.later(() => {
      this.pollTimer = null
      if (!this.active || this.generation !== generation || this.pending || this.request || this.saving) return
      if (globalThis.document?.hidden) this.scheduleParkedRefresh()
      else this.load(this.page, { keepData: true, quiet: true })
    }, this.error ? 3000 : refreshDelay(this.page))
  }

  async load(page = this.page, { keepData = page === this.page && this.data !== null, quiet = keepData } = {}) {
    if (!this.active || this.saving || (quiet && (this.pending || this.request))) return
    if (page === "browser_preferences") {
      // Browser preferences are local: cancel device requests and polling while this page is open.
      this.stop()
      this.active = true
      activeSettings.add(this)
      globalThis.document?.addEventListener?.("visibilitychange", this.visibility)
      this.page = page
      this.data = { page, title: "Browser preferences", rows: [], settingsMode: settingsPreference.mode }
      this.publish({ status: "ready", data: this.data, pending: null, error: "" })
      const revision = settingsPreference.revision
      const saved = await this.run(signal => this.fetcher('./api/settings/mode', { credentials: 'same-origin', cache: 'no-store', signal }), { background: true })
      if (saved && this.active && this.page === page && revision === settingsPreference.revision && !settingsPreference.saving && ['simple', 'advanced'].includes(saved.mode)) settingsPreference.mode = saved.mode
      return
    }
    this.page = page
    this.pending = null
    const cached = !keepData && this.cache?.get(page)
    if (cached) this.data = cached
    else if (!keepData) this.data = null
    if (!quiet) this.publish({ status: cached ? "refreshing" : keepData ? "saving" : this.error ? "unavailable" : "loading", data: this.data, pending: null, error: this.error })
    const preferenceRevision = settingsPreference.revision
    const held = keepData && this.data === this.served && this.data?.page === page && this.data.view ? this.data : null
    const operation = this.run((signal) => this.fetcher(`./api/settings/pages/${encodeURIComponent(page)}${held ? `?view=${encodeURIComponent(held.view)}` : ""}`,
      { credentials: "same-origin", cache: "no-store", signal }), { background: quiet })
    const attempt = this.generation
    const reply = await operation
    const data = reply?.unchanged === true ? (reply.view === held?.view && this.data === held ? held : null) : reply
    if (data && this.active && this.generation === attempt && this.page === page) {
      if (preferenceRevision === settingsPreference.revision && !settingsPreference.saving && ['simple', 'advanced'].includes(data.settingsMode)) settingsPreference.mode = data.settingsMode
      this.data = this.served = data
      this.cache?.set(page, data)
      this.error = ""
      this.publish({ status: "ready", data, pending: null, error: "" })
    }
    this.scheduleParkedRefresh()
  }

  async preview(row, direction, draft = null) {
    if (!this.active || !this.data?.view || this.pending || (this.request && !this.polling)) return
    this.publish({ status: "updating", data: this.data, pending: null, error: "" })
    const data = await this.run((signal) => post(this.fetcher, "./api/settings/preview",
      { view: this.data.view, row, direction, ...(draft === null ? {} : { draft }) }, signal))
    if (data) {
      this.pending = data
      this.publish({ status: "ready", data: this.data, pending: data, error: "" })
    }
  }

  async resetDefault(row) {
    if (!this.active || !this.data?.view || !this.data.rows?.[row]?.resetAvailable ||
      this.pending || (this.request && !this.polling)) return
    this.publish({ status: "updating", data: this.data, pending: null, error: "" })
    const data = await this.run((signal) => post(this.fetcher, "./api/settings/reset-default",
      { view: this.data.view, row }, signal))
    if (data) {
      this.pending = data
      await this.confirm()
    }
  }

  async previewValue(row, value) {
    if (!this.active || !this.data?.view || this.pending || (this.request && !this.polling)) return
    this.publish({ status: "updating", data: this.data, pending: null, error: "" })
    const data = await this.run((signal) => post(this.fetcher, "./api/settings/preview",
      { view: this.data.view, row, value }, signal))
    if (data) {
      this.pending = data
      await this.confirm()
    }
  }

  cancel() {
    this.pending = null
    if (this.active) this.publish({ status: "ready", data: this.data, pending: null, error: "" })
    this.scheduleParkedRefresh()
  }

  async confirm() {
    if (!this.active || !this.pending?.intent) return
    const intent = this.pending.intent
    this.pending = null
    this.publish({ status: "saving", data: this.data, pending: null, error: "" })
    const page = this.page
    const operation = this.run((signal) => post(this.fetcher, "./api/settings/confirm",
      { intent, confirmed: true, page }, signal), { saving: true })
    const attempt = this.generation
    const result = await operation
    if (result?.saved === true) {
      this.cache?.clear()
      refreshRestartNeeds()
      if (page === "localization") globalThis.dispatchEvent?.(new Event("galaxy-language-changed"))
      for (const feed of activeSettings) {
        if (feed !== this && !feed.pending && !feed.saving) feed.load(feed.page, { keepData: true, quiet: true })
      }
    }
    if (this.active && this.generation === attempt) {
      if (result?.saved === true && result.page?.page === page && result.page?.view) {
        this.data = this.served = result.page
        this.cache?.set(page, result.page)
        this.error = ""
        this.publish({ status: "ready", data: this.data, pending: null, error: "" })
        this.scheduleParkedRefresh()
        return
      }
      const reload = this.load(page, { keepData: true, quiet: false })
      const refreshed = this.generation
      await reload
      if (result?.saved !== true && this.active && this.generation === refreshed && this.data) this.publish({
        status: "ready", data: this.data, pending: null,
        error: "Save could not be confirmed. Current saved values are shown; review them before trying again."
      })
    }
  }
}

const SettingsMode = {
  props: { advanced: Boolean, saving: Boolean },
  emits: ["change"],
  template: `<div class="gx-segmented gx-settings__mode" role="group" aria-label="Settings mode">
    <button type="button" :disabled="saving" :aria-pressed="!advanced" @click="advanced && $emit('change', 'simple')">Simple</button>
    <button type="button" :disabled="saving" :aria-pressed="advanced" @click="advanced || $emit('change', 'advanced')" aria-label="Advanced">
      <span class="gx-setting-level" aria-hidden="true"></span><span class="gx-advanced-label" data-word="Advanced">Advanced</span>
    </button>
  </div>`,
}

// Settings pages and tools share one row so a category reads as a single list.
export const ControlsRows = {
  components: { GxCollapse },
  props: { rows: { type: Array, required: true } },
  emits: ["open"],
  template: `<div class="gx-controls-rows">
    <GxCollapse v-for="row in rows" :key="row.key"><button v-show="row.visible" type="button" class="gx-controls-row" :disabled="row.disabled" @click="$emit('open', row)">
      <i class="bi" :class="row.icon" aria-hidden="true"></i><span><strong>{{ row.label }} <span v-if="row.advanced" class="gx-setting-level" role="img" aria-label="Advanced control" title="Advanced control"></span></strong><small>{{ row.detail }}</small></span><i class="bi bi-chevron-right" aria-hidden="true"></i>
    </button></GxCollapse>
  </div>`,
}

// A single disclosure is shared by the control cards and embedded editors.
export const ControlsSection = {
  components: { GxCollapse },
  props: { id: { type: String, required: true }, title: { type: String, required: true },
    icon: { type: String, required: true }, open: Boolean, inset: Boolean },
  emits: ["toggle"],
  template: `<section class="gx-card gx-controls-group" :data-setting="id">
    <h3><button type="button" class="gx-section__header gx-section__header--toggle" :aria-expanded="open" :aria-controls="'gx-controls-section-' + id" @click="$emit('toggle', id)">
      <i class="bi" :class="icon" aria-hidden="true"></i><span class="gx-section__title">{{ title }}</span>
      <i class="bi bi-chevron-down gx-section__chevron" aria-hidden="true"></i>
    </button></h3>
    <GxCollapse><div v-show="open" :id="'gx-controls-section-' + id" class="gx-controls-group__body" :class="{ 'gx-controls-group__body--inset': inset }" :inert="!open"><slot /></div></GxCollapse>
  </section>`,
}

export const SettingsPage = {
  emits: ["nested", "sentry-status"],
  components: { DeviceNameSettings, ZeroGPage, StarBoardPreview, CamerasPage, ModelsPage, ControlsSection, ControlsRows, SettingsMode, WikiHelp, GxCollapse, AppReminderSettings, GxSaveDialog, GxState, GalaxySettingRow, OnroadLayoutPage, FavoritesPage, SoundPacks, CloudProviderPage, ReverseProxySettings, GxNotice, VehicleControlsPage, SentryNotifications, PhoneNotifications },
  props: {
    mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    initialPage: { type: String, default: "hub" }, title: { type: String, default: "Settings" },
    initialSection: { type: String, default: null }, tools: { type: Array, default: () => [] }, showPreferences: { type: Boolean, default: true }, returnTo: { type: Function, default: null },
    embedded: Boolean, pageTitle: Boolean
  },
  setup(props) {
    const navigation = route.view
    const navigationKey = `${props.initialPage}:${props.initialSection || ""}`
    const saved = navigation.settings?.key === navigationKey ? navigation.settings : null
    const state = reactive({ status: "idle", data: null, pending: null, error: "", modeError: "", showLoading: false, section: props.initialSection || "lateral", category: props.initialSection || readControlPreference("gx-controls-category", "driving"), layoutOpen: false, layoutPanel: "widgets", favoritesOpen: false, soundChoicesDirty: false, testingSound: false, openCards: null, openControlSection: null, jerkOpen: false, parents: [], panelDirection: 1, settingsPreference, pageLevels: {} })
    // A fresh Toggles visit shouldn't reopen the dedicated Models shortcut.
    if (!props.initialSection && !saved && route.path === "/settings" && state.category === "models") state.category = "driving"
    const initialCategory = CONTROL_CATEGORIES.find(item => item.id === state.category)
    if (initialCategory) state.section = initialCategory.id === "vehicle" ? "vehicle" : (initialCategory.groups[0] || "lateral")
    if (saved) Object.assign(state, { section: saved.section, category: saved.category || state.category, parents: saved.parents.slice() })
    const feed = new SettingsFeed({ publish: (update) => Object.assign(state, update), unauthorized: props.unauthorized, cache: settingsPages })
    return { state, feed, routePath: route.path, sections: SETTINGS_SECTIONS, categories: CONTROL_CATEGORIES, navigation, navigationKey, restoredPage: saved?.page }
  },
  computed: {
    heading() {
      if (this.initialPage === "hub") return this.controlCategory.label
      return this.pageTitle && this.state.data?.page === this.initialPage && this.state.data.title || this.title
    },
    showsPageHeader() { return !!this.title && (this.initialPage !== "hub" || this.atSectionRoot) },
    // The first card needs no heading when the page heading directly above it says the same thing.
    repeatsPageTitle() {
      return this.showsPageHeader && !this.state.jerkOpen && this.state.data?.page !== "sentry" && this.state.data?.title === this.heading
    },
    crumbName() {
      if (this.embedded || !this.title) return ""
      if (this.initialPage === "hub" && this.atSectionRoot) return this.controlCategory.label
      return this.state.jerkOpen ? "Jerk settings" : this.state.data?.title || ""
    },
    controlCategory() {
      if (this.initialSection === "zerog" && this.state.category === "zerog") return MODULE_SETTINGS
      return CONTROL_CATEGORIES.find(category => category.id === this.state.category) || CONTROL_CATEGORIES[0]
    },
    controlGroups() {
      const rows = this.state.data?.rows || []
      return this.controlCategory.groups.filter(id => id !== "vehicle").map(id => {
        const section = SETTINGS_SECTIONS.find(item => item.id === id)
        const entries = SECTION_LINKS[id] ? SECTION_LINKS[id].map(item => {
          const source = rows.find(row => row.page === item.page)
          return { ...item, levels: source?.levels || this.state.pageLevels?.[item.page], level: source?.level }
        }) : rows.filter(row => section.pages.includes(row.page))
        return { ...section, entries: entries.map(row => ({ ...row, visible: settingVisible(row, this.advancedMode) })) }
      }).filter(group => group.entries.length)
    },
    controlTools() {
      return controlToolsForCategory(this.controlCategory, this.tools, this.state.pageLevels, this.advancedMode)
    },
    controlCards() {
      return this.controlCategory.cards.map(card => {
        const group = this.controlGroups.find(item => item.id === card.group)
        const pages = group?.entries || []
        const items = card.items || []
        const icon = card.icon || group?.icon
        const pageRow = row => ({ key: row.page, page: row.page, icon: this.controlIcon(row.page, icon), label: row.label,
          detail: row.value || row.reason || "Configure " + row.label, disabled: row.available === false, visible: row.visible,
          advanced: this.advancedMode && settingLevel(row) === "advanced" })
        const toolRow = tool => ({ key: tool.path, path: tool.path, icon: tool.icon, label: tool.name, detail: tool.description, visible: true })
        const rows = [...pages.filter(row => !items.includes(row.page)).map(pageRow), ...items.flatMap(item => {
          const page = pages.find(row => row.page === item)
          const tool = this.controlTools.find(row => row.path === item)
          return page ? [pageRow(page)] : tool ? [toolRow(tool)] : []
        })]
        return { id: card.id, plain: !!card.plain, label: card.label || group?.label, icon, rows, visible: rows.some(row => row.visible) }
      }).filter(card => card.rows.length)
    },
    controlSectionIds() {
      const ids = this.controlCards.filter(card => !card.plain && card.visible).map(card => card.id)
      if (this.controlCategory.id === "cameras") ids.push("camera-snapshot")
      return ids
    },
    expandedControlSection() {
      const selected = this.state.openControlSection
      return selected === null ? (this.controlCategory.id === "driving" ? null : this.controlSectionIds[0]) : this.controlSectionIds.includes(selected) ? selected : null
    },
    visibleSections() {
      return this.sections.filter(section => {
        if (section.id === "vehicle" || section.id === "phone") return true
        const pages = SECTION_LINKS[section.id]?.map(row => row.page) || section.pages
        return pages.some(page => settingVisible({ levels: this.state.pageLevels?.[page] }, this.advancedMode))
      })
    },
    categoryVisible() { return settingVisible({ level: this.state.data?.level }, this.advancedMode) },
    advancedMode() { return this.state.settingsPreference?.mode === "advanced" },
    sectionRequestCount() { return sectionRequest.count },
    requestedCard() {
      if (settingRequest.id === "camera-snapshot") return this.initialPage === "hub" && this.controlCategory.id === "cameras" ? settingRequest.id : ""
      return settingRequest.id ? this.rowCards.find(card => card.entries.some(({ row }) => (row.id || row.key) === settingRequest.id))?.key : ""
    },
    sentryStatus() { return sentryMonitorStatus(this.state.data, this.state.error) },
    busy() { return this.state.settingsPreference?.saving || settingsBusy(this.state) || !!this.state.testingSound || !!this.$refs?.vehicleEditor?.busy },
    vehicleSection() { return this.initialPage === "hub" && this.activeSection.id === "vehicle" },
    activeSection() {
      const page = (this.state.data?.page || "hub").split("/")[0]
      return this.sections.find((section) => page === "hub" ? section.id === this.state.section : section.pages.includes(page)) || this.sections[0]
    },
    barCategory() {
      if (this.mode !== "local" || this.initialPage !== "hub" || !this.atSectionRoot) return null
      return { selected: this.controlCategory.id, busy: this.busy, select: category => this.selectCategory(category) }
    },
    phoneOpen() { return this.initialPage === "hub" && this.activeSection.id === "phone" },
    atSectionRoot() {
      if (!this.state.data && this.initialPage === "hub" && !this.state.parents?.length) return true
      return this.state.data?.page === "hub" ||
        (this.activeSection.pages.length === 1 && this.state.data?.page === this.activeSection.pages[0])
    },
    // A list of settings reads best narrow; the hub and vehicle pages lay out their own columns.
    singleColumn() {
      return !this.embedded && !this.vehicleSection && !!this.state.data && !["hub", "vehicle"].includes(this.state.data.page)
    },
    visibleRows() {
      const rows = this.state.data?.rows || []
      const inHub = this.initialPage === "hub" && this.state.data?.page === "hub"
      const section = this.activeSection
      const entries = inHub && SECTION_LINKS[section.id]
        ? SECTION_LINKS[section.id].map((row, index) => {
          const source = rows.find(source => source.page === row.page)
          return { row: { ...row, level: source?.level, levels: source?.levels || this.state.pageLevels?.[row.page],
            available: true, action: false, value: row.value || "Customize " + row.label.toLocaleLowerCase() }, index }
        })
        : rows.map((row, index) => ({ row, index })).filter(({ row }) => !inHub || section.pages.includes(row.page))
      if (inHub && section.id === "longitudinal") {
        entries.sort((a, b) => section.pages.indexOf(a.row.page) - section.pages.indexOf(b.row.page))
      }
      return entries.map(entry => {
        const parent = inHub ? null : settingParent(this.state.data?.page, rows, entry.index)
        return { ...entry, row: { ...entry.row, level: settingLevel(entry.row) }, ...(parent ? { parent: parent.row.id } : {}),
          visible: !parent?.hidden && settingVisible(entry.row, this.state.settingsPreference?.mode === "advanced") }
      })
      .filter(({ row, index }) => !isPipCropRow(row)).filter(({ row, index }) => {
        const previous = rows[index - 1]
        return !(["sounds", "display"].includes(this.state.data?.page) && row.repairValue === "Auto" &&
          previous?.choices?.includes("Auto") && settingControl(previous) === "slider" && row.label === `Use Auto ${previous.label}`)
      })
    },
    // Keep the original cards for search and edit indices. Sentry nests each
    // accordion under the switch that enables its rows.
    settingsPanels() {
      const panels = []
      for (const card of this.rowCards) {
        const header = this.state.data?.page === "sentry" && !card.collapsible ?
          card.entries.find(({ row }) => row.id === "sentry:enabled" || row.id === "sentry:live") : null
        const parent = this.state.data?.page === "sentry" && card.collapsible && card.entries.at(-1)?.parent
        const panel = parent && panels.find(item => item.visible && item.switchId === parent)
        if (panel) {
          if (card.entries.some(entry => entry.visible)) panel.sections.push(card)
        } else {
          panels.push({ key: card.key, switchId: header?.row.id, sections: [card],
            visible: !card.entries.length || card.entries.some(entry => entry.visible) })
        }
      }
      return panels
    },
    // A heading row starts its own card; the rows after it belong to that card.
    rowCards() {
      const heads = []
      const owner = (this.state.data?.rows || []).map((row) => {
        if (row.heading) heads.push({ title: row.label, key: row.id || row.key, collapsible: !!row.collapsed, desc: row.reason || "" })
        return heads.length
      })
      const page = this.state.data?.page
      const groups = groupSettings(page, this.state.data?.rows || [], this.visibleRows)
      const cards = [{ title: "", key: "main", entries: [], collapsible: false, open: true }, ...groups ||
        heads.map(({ title, key, collapsible, desc }) => ({ title, key, desc, entries: [], collapsible, open: !collapsible }))]
      if (!groups) for (const entry of this.visibleRows) if (!entry.row.heading) cards[owner[entry.index] || 0].entries.push(entry)
      const firstCollapsible = cards.find(card => card.collapsible && card.entries.some(entry => entry.visible))
      for (const card of cards) if (card.collapsible) {
        card.open = this.state.openCards == null ? page !== "sentry" && card === firstCollapsible : this.state.openCards.includes(card.key)
        card.on = card.entries.filter(({ row, visible }) => visible && row.value === "On").length
      }
      if (["aggressive", "standard", "relaxed"].includes(page)) {
        const name = page[0].toUpperCase() + page.slice(1)
        const main = cards[0]
        const jerk = main.entries.filter(({ row }) => row.id?.startsWith(name + "Jerk"))
        const follow = main.entries.filter(({ row }) => [name + "Follow", name + "FollowHigh"].includes(row.id))
        main.entries = main.entries.filter(entry => !jerk.includes(entry) && !follow.includes(entry))
        const preset = "profile:" + page + ":following"
        const following = cards.find(card => card.entries.some(({ row }) => row.id === preset))
        if (following?.entries.find(({ row }) => row.id === preset)?.row.value === "StarPilot Default") {
          following.entries.push(...follow)
        }
        if (this.state.jerkOpen) return [{ title: "Jerk settings", key: "jerk", entries: jerk, open: true }]
        main.jerkLink = jerk.some(entry => entry.visible)
      }
      const kept = cards.filter((card, index) => !index || card.entries.length)
      // On the Tesla Wheel Controls page every control sits under its own card, so the page's empty first card goes.
      // Other pages keep it: on a nested page its header holds the title, Simple/Advanced and help.
      const teslaWheel = this.state.data?.page === "wheel" && (this.state.data.rows || []).some(row => String(row.id || "").startsWith("tesla_input:"))
      return (teslaWheel || this.repeatsPageTitle || this.initialPage === "sentry") && !cards[0].entries.length && !cards[0].jerkLink && kept.length > 1 ? kept.slice(1) : kept
    },
  },
  watch: {
    sentryStatus: {
      immediate: true,
      handler(status) { if (this.initialPage === "sentry") this.$emit("sentry-status", status) },
    },
    crumbName: {
      immediate: true,
      handler(name) {
        this.barToken ??= Symbol("settings")
        if (name) categoryBar.title = { owner: this.barToken, path: this.routePath, name }
        else if (categoryBar.title?.owner === this.barToken) categoryBar.title = null
      },
    },
    barCategory: {
      immediate: true,
      handler(binding) {
        this.barToken ??= Symbol("settings")
        if (binding) categoryBar.page = { owner: this.barToken, ...binding }
        else if (categoryBar.page?.owner === this.barToken) categoryBar.page = null
      },
    },
    "state.data.page"() { this.state.jerkOpen = false; this.state.openCards = null; closeAlphaWhy(false) },
    requestedCard: {
      immediate: true,
      handler(key) {
        if (!key) return
        this.state.openCards = [key]
        this.state.openControlSection = key
        settingRequest.id = ""
      },
    },
    sectionRequestCount() {
      if (sectionRequest.id === "vehicle" && this.mode === "local" && this.initialPage === "hub") { this.selectCategory(CONTROL_CATEGORIES.find(item => item.id === "vehicle")); return }
      const section = this.mode === "local" && this.initialPage === "hub" && this.visibleSections?.find(item => item.id === sectionRequest.id)
      if (section && this.state.favoritesOpen && !this.$refs.favoritesEditor?.busy) {
        this.state.favoritesOpen = false
        this.selectSection(section)
      } else if (section && section.id !== this.activeSection?.id) this.selectSection(section)
    },
    "state.data"(data) {
      if (data) {
        Object.assign(this.state.pageLevels, data.pageLevels || {})
        if (data.page !== "hub" && data.levels) this.state.pageLevels[data.page] = data.levels
      }
      this.ensureVisibleSelection()
    },
    advancedMode() { this.ensureVisibleSelection() },
    "state.settingsPreference.saving"(saving) { if (!saving) this.ensureVisibleSelection() },
    "state.pending"() { this.flushSoundChoices() },
    "state.status"(status, previous) {
      clearTimeout(this.loadingTimer)
      this.state.showLoading = false
      if (status === "loading") this.loadingTimer = setTimeout(() => { this.state.showLoading = true }, 250)
      if (previous === "saving" && status === "ready") this.state.soundChoicesDirty = false
      else this.flushSoundChoices()
    },
  },
  async mounted() {
    if (this.mode !== "local") return
    if (this.initialSection && CONTROL_CATEGORIES.some(item => item.id === this.initialSection)) saveControlPreference("gx-controls-category", this.initialSection)
    await this.feed.start(this.restoredPage || this.initialPage)
    await nextTick()
    if (this.feed.active && this.navigation.scroll) window.scrollTo(this.navigation.scroll.x, this.navigation.scroll.y)
  },
  beforeUnmount() {
    if (this.barToken && categoryBar.page?.owner === this.barToken) categoryBar.page = null
    if (this.barToken && categoryBar.title?.owner === this.barToken) categoryBar.title = null
    clearTimeout(this.loadingTimer)
    closeAlphaWhy(false)
    const { data, section, category, parents } = this.state
    this.navigation.settings = {
      key: this.navigationKey, page: data?.page || this.restoredPage || this.initialPage, section, category, parents: parents.slice(),
    }
    this.navigation.searchPage = this.initialPage === "hub" ? "" : this.initialPage
    this.feed.stop()
  },
  methods: {
    settingLevel,
    selectCategory(category) {
      if (this.busy) return
      const from = CONTROL_CATEGORIES.findIndex(item => item.id === this.state.category)
      const to = CONTROL_CATEGORIES.findIndex(item => item.id === category.id)
      this.state.panelDirection = to < from ? -1 : 1
      if (this.state.category !== category.id) this.state.openControlSection = null
      this.state.category = category.id
      saveControlPreference("gx-controls-category", category.id)
      this.state.section = category.id === "vehicle" ? "vehicle" : (category.groups[0] || "lateral")
      this.state.parents = []
      if (this.state.data?.page !== "hub") this.feed.load("hub")
    },
    sectionOpen(id) { return this.expandedControlSection === id },
    toggleControlSection(id) {
      this.state.openControlSection = this.expandedControlSection === id ? false : id
    },
    async openRow(row) {
      if (row.path) (await import("./router.js")).navigate(row.path)
      else await this.openControl(row.page)
    },
    async saveRow(index, value) {
      const { id } = this.state.data.rows[index]
      await this.feed.previewValue(index, value)
      if (id === "NavAutoDrive" && value === "On" && this.feed.active &&
          this.state.data?.rows.find((row) => row.id === id)?.value === "On")
        (await import("./router.js")).navigate("/navigation/experimental")
    },
    controlIcon,
    async openControl(page) {
      const paths = { ui_layout: "/theme_maker", appearance: "/appearance", vehicle: "/settings/vehicle" }
      ;(await import("./router.js")).navigate(paths[page] || "/controls/page/" + page)
    },
    ensureVisibleSelection() {
      if (this.showPreferences === false || this.vehicleSection || this.busy || !this.state.data) return
      if (this.state.data.page !== "hub" && !settingVisible({ levels: this.state.data.levels, level: this.state.data.level }, this.advancedMode) && this.initialPage !== "hub") {
        if (this.returnTo) this.returnTo()
        else import("./router.js").then(router => router.navigate("/settings"))
        return
      }
      if (this.state.data.page === "hub") return
      if (!this.visibleSections.some(section => section.id === this.activeSection.id)) {
        if (this.visibleSections.length) this.selectSection(this.visibleSections[0])
      } else if (this.state.data.page !== "hub" && !settingVisible({ levels: this.state.data.levels }, this.advancedMode)) {
        this.state.parents = []
        this.state.section = this.activeSection.id
        this.feed.load("hub")
      }
    },
    async setSettingsMode(mode) {
      if (this.busy || mode === settingsPreference.mode) return
      this.state.modeError = ""
      settingsPreference.saving = true
      settingsPreference.revision++
      try {
        settingsPreference.mode = await saveSettingsMode(mode)
      } catch (error) {
        if (error.status === 401) this.unauthorized()
        else this.state.modeError = connectionError(error)
      } finally {
        settingsPreference.saving = false
        settingsPreference.revision++
      }
    },
    async testAlert(key) {
      if (this.busy) return
      this.state.testingSound = true
      try {
        await requestJson("./api/sounds/preview", { timeout: 10000, request: {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key }),
        } })
      } catch (error) {
        if (error?.status === 401) this.unauthorized()
        throw error
      } finally { this.state.testingSound = false }
    },
    open(page) {
      if (this.busy) return
      this.$emit?.("nested")
      this.state.panelDirection = 1
      if (page === "ui_layout" || page === "appearance") {
        this.feed.stop()
        this.state.layoutPanel = page === "appearance" ? "display" : "widgets"
        this.state.layoutOpen = true
      }
      else if (page === "favorites") { this.feed.stop(); this.state.favoritesOpen = true }
      else {
        if (this.state.data?.page && this.state.data.page !== page) (this.state.parents ||= []).push(this.state.data.page)
        this.feed.load(page)
      }
    },
    settingBrief,
    // Indent a setting under the switch it belongs to when both are in the same card.
    nested(card, entry) { return !!entry.parent && card.entries.some(({ row }) => row.id === entry.parent) },
    toggleCard(title) {
      this.state.openCards = this.rowCards.some(card => card.key === title && card.open) ? [] : [title]
    },
    // The embedded editor switches targets through the routed editor, which keeps the leave guard.
    async openLayoutTarget(target) { (await import("./router.js")).navigate(target === "projection" ? "/theme_maker/starport" : "/theme_maker") },
    rowKey(row, index) { return `${this.state.data.page}:${row.id || row.key || row.page || index}` },
    closeLayout() { this.state.layoutOpen = false; this.state.section = "visual"; this.feed.start(this.initialPage) },
    closeFavorites() {
      this.state.favoritesOpen = false
      if (this.feed.page === "wheel") return this.feed.start("wheel")
      this.state.section = "visual"
      this.feed.start("hub")
    },
    selectSection(section) {
      if (this.busy) return
      if (this.sections) {
        const from = this.sections.findIndex((item) => item.id === this.state.section)
        const to = this.sections.findIndex((item) => item.id === section.id)
        if (from !== -1 && to !== -1) this.state.panelDirection = to < from ? -1 : 1
      }
      this.state.parents = []
      this.state.section = section.id
      if (!this.feed.active) { this.feed.start(section.pages.length === 1 ? section.pages[0] : "hub"); return }
      const page = section.pages.length === 1 ? section.pages[0] : "hub"
      if (this.state.data?.page !== page) this.feed.load(page, { keepData: false, quiet: false })
    },
    requestRouteLeave(proceed) {
      if (this.busy || this.$refs.favoritesEditor?.busy || this.$refs.cloudProvider?.busy) return
      if (this.$refs.vehicleEditor) this.$refs.vehicleEditor.requestRouteLeave(proceed)
      else if (this.state.layoutOpen) this.$refs.layoutEditor.requestLeave(proceed)
      else proceed()
    },
    navigateBack() {
      if (this.$refs?.vehicleEditor?.navigateBack()) return true
      if (this.state.pending) { this.feed.cancel(); return true }
      if (this.busy) return true
      if (this.state.layoutOpen) { this.$refs.layoutEditor.requestLeave("back"); return true }
      if (this.state.favoritesOpen) { if (!this.$refs.favoritesEditor?.busy) this.closeFavorites(); return true }
      if (this.state.jerkOpen) { this.state.jerkOpen = false; return true }
      const nested = this.initialPage === "hub" ? !this.atSectionRoot : this.state.data?.page !== this.initialPage
      if (!nested) return false
      this.back()
      return true
    },
    back() {
      this.state.panelDirection = -1
      const page = this.state.data?.page || this.initialPage
      this.state.section = this.activeSection?.id || this.state.section
      if (page === this.initialPage && this.returnTo) { this.returnTo(); return }
      const parent = this.state.parents?.pop()
      if (parent) { this.feed.load(parent); return }
      if (this.initialPage !== "hub") { this.feed.load(this.initialPage); return }
      this.feed.load(page.includes("/") ? page.split("/")[0] :
        ["aggressive", "standard", "relaxed"].includes(page) ? "profiles" : "hub")
    },
    refreshSoundChoices() {
      this.state.soundChoicesDirty = true
      this.flushSoundChoices()
    },
    flushSoundChoices() {
      if (!this.state.soundChoicesDirty || this.state.data?.page !== "sounds" || this.feed.saving || this.state.pending) return
      this.state.soundChoicesDirty = false
      this.feed.load("sounds", { keepData: true })
    },
  },
  template: `
    <OnroadLayoutPage ref="layoutEditor" v-if="state.layoutOpen" :mode="mode" :unauthorized="unauthorized" :initial-panel="state.layoutPanel" @target="openLayoutTarget" @close="closeLayout" />
    <FavoritesPage ref="favoritesEditor" v-else-if="state.favoritesOpen" :mode="mode" :unauthorized="unauthorized" @close="closeFavorites" />
    <section v-else class="gx-settings" :class="{ 'gx-settings--single': singleColumn }" :aria-label="title || state.data?.title || 'Settings'" :inert="busy" :aria-busy="busy || undefined">
      <div v-if="showsPageHeader" class="gx-settings__header gx-page-header"><component :is="embedded ? 'h2' : 'h1'">{{ heading }}</component><SettingsMode v-if="mode === 'local' && showPreferences && !(initialPage === 'hub' && controlCategory.id === 'zerog')" :advanced="advancedMode" :saving="state.settingsPreference.saving" @change="setSettingsMode" /><WikiHelp v-if="initialPage !== 'hub'" :page="state.data?.page || initialPage" /></div>      <p class="gx-page-description" v-if="state.data?.page === 'data'">Configure cloud services, remote access and data uploads.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'sounds'">Adjust alert and chime volumes. Test alert plays on your comma while offroad; Auto previews a quiet-cabin starting level. 0% mutes soft-disable sounds. Emergency warnings remain audible.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'display'">Brightness, screen sleep, and interaction timing.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'lane_change'">Configure lane-change assistance, signal timing, steering pace and following gap. Changes apply during this drive. Pace and trigger changes wait until the current signal and maneuver end. Turning lane changes off cancels one in progress.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'starport_options'">Changes apply from the next StarPort connection.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'profiles'">Adjust acceleration, braking and following for each driving personality.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'traffic'">Tune low-speed following and jerk, blending toward Aggressive at higher speeds.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'aol'">Keep steering assistance active independently of cruise control.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'torque'">Tune how StarPilot applies steering torque.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'torque/developer'">Adjust supported steering parameters.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'lane'">Choose lane-centering behavior and alerts.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'curve'">Set how the vehicle slows for curves ahead.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'slc'">Control how speed limits change your set speed.</p>
      <p class="gx-page-description" v-else-if="state.data?.page === 'wheel' && !state.data.rows?.some(row => row.id?.startsWith('heading:tesla_'))">Assign what the steering-wheel controls do.</p>
      <p class="gx-page-description" v-else-if="['aggressive','standard','relaxed'].includes(state.data?.page)">Adjust acceleration, braking and following for this driving style.</p>
      <div v-if="mode === 'local' && state.data?.page === 'wheel' && state.data.rows?.some(row => row.choices?.includes('Quick Select 1'))" class="gx-card gx-row">
        <div class="gx-row__info"><span class="gx-row__label">Quick Select</span>
          <p class="gx-note">Choose a shortcut, including actions from ZeroG modules. Assign its number to a button below.</p>
        </div>
        <button type="button" class="gx-btn gx-btn--tonal" :disabled="busy" @click="open('favorites')">Set up</button>
      </div>
      <GxState v-if="mode !== 'local'">Local settings are unavailable in preview.</GxState>
      <template v-else>
        <GxNotice v-if="state.data && state.data.page !== 'sentry' && state.data.vehicleIdentified === false && (initialPage !== 'hub' || ['driving', 'vehicle'].includes(controlCategory.id))" tone="info">Vehicle not identified yet. <template v-if="vehicleSection">You can choose a vehicle manually below while offroad.</template><template v-else>Turn on the car and wait for fingerprinting; vehicle-specific settings will then appear here.</template></GxNotice>
        <PhoneNotifications v-if="phoneOpen" :mode="mode" :unauthorized="unauthorized" />
        <GxState v-if="state.status === 'loading' && state.showLoading" loading>Reading your device’s saved preferences…</GxState>
        <GxNotice tone="danger" v-else-if="state.status === 'unavailable' && !state.error">The device could not read these preferences. Reconnecting automatically…</GxNotice>
        <GxNotice tone="danger" v-if="state.error || state.modeError">{{ state.error || state.modeError }}
          </GxNotice>
        <div v-if="!phoneOpen" class="gx-panel-stage" :style="{'--panel-direction': state.panelDirection}">
          <Transition name="gx-panel" @before-enter="$event.inert = false" @before-leave="$event.inert = true">
          <div v-if="state.data || vehicleSection" :key="vehicleSection ? 'vehicle' : state.data.page + (initialPage === 'hub' ? controlCategory.id : activeSection.id)" class="gx-settings__body">
            <DeviceNameSettings v-if="initialPage === 'hub' && state.data?.page === 'hub' && controlCategory.id === 'system'" :unauthorized="unauthorized" />
            <div v-if="initialPage === 'hub' && state.data?.page === 'hub' && controlCards.length" class="gx-controls-hub">
              <GxCollapse v-for="card in controlCards" :key="card.id">
                <section v-if="card.plain" v-show="card.visible" class="gx-card gx-controls-group"><ControlsRows :rows="card.rows" @open="openRow" /></section>
                <ControlsSection v-else v-show="card.visible" :id="card.id" :title="card.label" :icon="card.icon" :open="sectionOpen(card.id)" @toggle="toggleControlSection"><ControlsRows :rows="card.rows" @open="openRow" /></ControlsSection>
              </GxCollapse>
            </div>
            <ControlsSection v-if="initialPage === 'hub' && state.data?.page === 'hub' && controlCategory.id === 'cameras'"
              id="camera-snapshot" title="Camera Snapshot" icon="bi-camera" inset :open="sectionOpen('camera-snapshot')" @toggle="toggleControlSection">
              <CamerasPage :mode="mode" :unauthorized="unauthorized" embedded />
            </ControlsSection>
            <ZeroGPage v-if="initialPage === 'hub' && state.data?.page === 'hub' && controlCategory.id === 'zerog'"
              :unauthorized="unauthorized" settings-only v-slot="{ pkg, expanded, toggle, change, rows, save, locked, local }">
              <ControlsSection :id="'zerog-' + pkg.source + '-' + pkg.id" :title="pkg.name" icon="bi-box-seam" :open="expanded" @toggle="toggle" inset>
                <div class="zg-row">
                  <span class="gx-note">{{pkg.owner}} · v{{pkg.version}} · {{pkg.enabled ? 'Enabled' : 'Disabled'}}</span>
                  <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="change">{{pkg.enabled ? 'Disable' : 'Enable'}}</button>
                </div>
                <StarBoardPreview v-if="pkg.starboard" :pkg="pkg" :save="save" :locked="locked" />
                <template v-for="(row, i) in rows" :key="row.id">
                  <form v-if="row.type==='text' || row.type==='secret'" class="zg-input"
                    @submit.prevent="save(i, $event.target.elements.field.value); if(row.type==='secret') $event.target.reset()">
                    <label>{{row.label}}<input class="gx-field" name="field" :type="row.type==='secret'?'password':'text'" autocomplete="off"
                      :value="row.type==='secret'?'':row.value" :maxlength="row.type==='secret'?1024:192" :disabled="locked || (row.type==='secret' && !local)"
                      :placeholder="row.type==='secret' && pkg.configured?.includes(row.id)?'Saved · enter a replacement':''"></label>
                    <button class="gx-btn gx-btn--tonal" :disabled="locked || (row.type==='secret' && !local)">Save</button>
                    <p v-if="row.description" class="gx-note">{{row.description}}</p>
                    <p v-if="row.type==='secret'" class="gx-note">{{local ? 'Use a trusted network. This module and its updates can read this field. Save an empty field to clear it.' : 'Connect directly to the device to edit private fields.'}}</p>
                  </form>
                  <GalaxySettingRow v-else v-show="row.id !== 'sbStyle' || !pkg.starboard" :row="row" :index="i" :disabled="locked"
                    :save-value="save" @reset-default="save(i, row.defaultValue)" />
                </template>
              </ControlsSection>
            </ZeroGPage>
            <ModelsPage v-if="initialPage === 'hub' && state.data?.page === 'hub' && controlCategory.id === 'models'" :mode="mode" :unauthorized="unauthorized" embedded />
            <VehicleControlsPage v-if="vehicleSection" ref="vehicleEditor" :mode="mode" :unauthorized="unauthorized" />
            <GxCollapse><div v-if="['data', 'browser_preferences'].includes(state.data?.page)" v-show="categoryVisible" :inert="!categoryVisible">
            <CloudProviderPage ref="cloudProvider" v-if="state.data?.page === 'data'" :mode="mode" :unauthorized="unauthorized" />
            <ReverseProxySettings v-if="state.data?.page === 'data'" :mode="mode" :unauthorized="unauthorized" />
            <AppReminderSettings v-if="state.data?.page === 'browser_preferences'" />
            </div></GxCollapse>
            <template v-if="!vehicleSection && state.data && state.data.page !== 'hub' && state.data.page !== 'browser_preferences'">
            <div v-if="state.jerkOpen" class="gx-settings__actions gx-actions">
              <button type="button" class="gx-btn gx-btn--tonal" @click="state.jerkOpen = false"><i class="bi bi-arrow-left" aria-hidden="true"></i> {{ state.data.title }}</button>
            </div>
            <GxCollapse v-for="(panel, cardIndex) in settingsPanels" :key="panel.key"><section :data-setting="panel.key || undefined" v-show="panel.visible"
              class="gx-card gx-settings__section" :class="{ 'gx-sentry-switch': panel.switchId }" :aria-label="panel.switchId ? panel.sections[0].title : undefined">
              <template v-for="card in panel.sections" :key="card.key">
              <button v-if="card.collapsible" :data-setting="panel.switchId ? card.key : undefined" type="button" class="gx-section__header gx-section__header--toggle" :class="{ 'gx-section__header--about': card.desc }" :aria-expanded="card.open" @click="toggleCard(card.key)"><i class="bi" :class="card.icon || activeSection.icon" aria-hidden="true"></i><span class="gx-section__heading"><span class="gx-section__title">{{ card.title }}</span><span v-if="card.desc" class="gx-section__about">{{ card.desc }}</span></span><span v-if="card.on" class="gx-pill">{{ card.on }} on</span><i class="bi bi-chevron-down gx-section__chevron" aria-hidden="true"></i></button>
              <div v-else-if="!panel.switchId && !['main', 'jerk'].includes(card.key)" class="gx-section__header" :class="{ 'gx-section__header--about': card.desc }"><i class="bi" :class="card.icon || activeSection.icon" aria-hidden="true"></i><span class="gx-section__heading"><span class="gx-section__title">{{ card.title }}</span><span v-if="card.desc" class="gx-section__about">{{ card.desc }}</span></span></div>
              <div v-else-if="!panel.switchId && !repeatsPageTitle" class="gx-section__header"><i class="bi" :class="activeSection.icon" aria-hidden="true"></i><span class="gx-section__title">{{ state.jerkOpen ? card.title : state.data.page === 'hub' ? activeSection.label : state.data.title }}</span>
                <div v-if="state.data.page === 'sentry' && initialPage !== 'sentry'" class="gx-sentry-status" :class="'gx-sentry-status--' + sentryStatus.tone" role="status">
                  <strong class="gx-sentry-status__label"><span class="gx-status-dot" aria-hidden="true"></span>{{ sentryStatus.label }}</strong>
                  <span class="gx-sentry-status__detail">{{ sentryStatus.detail }}</span>
                </div>
                <SettingsMode v-if="mode === 'local' && showPreferences && initialPage === 'hub' && !atSectionRoot" :advanced="advancedMode" :saving="state.settingsPreference.saving" @change="setSettingsMode" />
                <WikiHelp v-if="title && initialPage === 'hub' && !atSectionRoot" :page="state.data.page" />
                </div>
              <GxCollapse><div v-if="card.open">
              <GxCollapse v-for="{ row, index, visible, parent } in card.entries" :key="rowKey(row, index)"><div v-show="visible" :inert="!visible" :class="{ 'gx-settings__child': nested(card, { parent }) }"><GalaxySettingRow :row="row" :index="index" :brief="settingBrief(row)"
                :busy="busy" :disabled="!!state.error || !row.available" :save-value="saveRow" :test-alert="state.data.page === 'sounds' ? testAlert : null"
                @open="open" @review="(index, direction) => feed.preview(index, direction)" @reset-default="index => feed.resetDefault(index)" /></div></GxCollapse>
              <div v-if="card.jerkLink" class="gx-row">
                <span class="gx-row__label">Jerk settings</span>
                <button type="button" class="gx-btn gx-btn--tonal" @click="state.jerkOpen = true">Manage</button>
              </div>
              </div></GxCollapse>
              <p v-if="panel.switchId && card.desc && card.entries[0].row.available" class="gx-note">{{ card.desc }}</p>
              </template>
              <div v-if="!cardIndex && !visibleRows.length" class="gx-empty"><template v-if="state.data.page === 'starport_options'">Turn on StarPort to manage connection options. <a class="gx-link" href="#/starport">Open StarPort setup</a></template><template v-else>No matching settings.</template></div>
            </section></GxCollapse>
            <GxCollapse><div v-if="state.data.page === 'sounds'" v-show="categoryVisible" :inert="!categoryVisible"><SoundPacks :unauthorized="unauthorized" :busy="busy" @installed="refreshSoundChoices" @removed="refreshSoundChoices" /></div></GxCollapse>
            <section v-if="state.data.page === 'sentry'" id="sentry-panel-alerts" aria-label="Sentry alerts"><SentryNotifications :mode="mode" :unauthorized="unauthorized"
              :expanded="state.openCards?.includes('notifications') || false" @toggle="state.openCards = $event ? ['notifications'] : []" /></section>
            </template>
          </div>
          </Transition>
        </div>
        <GxSaveDialog v-if="state.pending" labelledby="gx-settings-confirm-title" title="Confirm Saved Preference" :question="state.pending.question" @cancel="feed.cancel()" @save="feed.confirm()" />
      </template>
    </section>`,
}
