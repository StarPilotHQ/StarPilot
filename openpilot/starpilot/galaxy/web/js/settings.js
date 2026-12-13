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
import { BrandThemeCard } from "./brand.js"
import { OnroadLayoutPage } from "./onroad-layout.js"
import { FavoritesPage } from "./favorites.js"
import { SoundPacks } from "./sound-packs.js"
import { CloudProviderPage } from "./cloud-provider.js"
import { GxNotice } from "./notice.js"
import { refreshRestartNeeds } from "./restart-needs.js"
import { route } from "./route-state.js"
import { settingLevel, settingVisible, saveSettingsMode } from "./settings-levels.js"

const VehicleControlsPage = defineAsyncComponent(() => import("./vehicle-controls.js").then(module => module.VehicleControlsPage))

const post = (fetcher, path, body, signal) => fetcher(path, {
  method: "POST", credentials: "same-origin", cache: "no-store", signal,
  headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
})

export const SETTINGS_SECTIONS = Object.freeze([
  { id: "lateral", label: "Lateral (Steering)", icon: "bi-arrows-move", pages: ["aol", "lane_change", "lane", "torque", "torque/developer"] },
  { id: "longitudinal", label: "Longitudinal (Speed & Following)", icon: "bi-speedometer2", pages: ["profiles", "curve", "slc", "personalities", "aggressive", "standard", "relaxed", "traffic", "profiles/developer"] },
  { id: "wheel", label: "Wheel Controls", icon: "bi-controller", pages: ["wheel"] },
  { id: "visual", label: "Visual (Display & UI)", icon: "bi-eye", pages: ["display", "appearance", "ui_layout", "favorites", "pip"] },
  { id: "sounds", label: "Sounds & Alerts", icon: "bi-volume-up", pages: ["sounds"] },
  { id: "vehicle", label: "Vehicle", icon: "bi-car-front", pages: ["vehicle"] },
  { id: "device", label: "Device & System", icon: "bi-hdd", pages: ["power", "data", "starport_options", "browser_preferences", "localization", "developer"] },
])

// Crop numeric rows and the inline editor row are controlled from the dedicated
// Adj Spot Camera page; they stay writable through the settings API for the
// widget/VASM editor but must not surface in the generic toggles list.
export const isPipCropRow = (row) => ["Visual camera crop editor", "Camera crop size", "Restore default camera crop"].includes(row.label) ||
  /^Vehicle (left|right) crop/.test(row.label || "")

const SECTION_LINKS = {
  device: [
    { label: "Power & Cooling", page: "power", value: "Adjust parked shutdown limits and supported fan cooling" },
    { label: "Data & Connections", page: "data", value: "Cloud services, remote access, mobile-data uploads and usage-statistics sharing" },
    { label: "StarPort", page: "starport_options", value: "Manage Android Auto connection options" },
    { label: "Browser preferences", page: "browser_preferences", value: "Choose preferences saved for this browser" },
    { label: "Localization", page: "localization", value: "Choose language, units and regional preferences" },
    { label: "Developer", page: "developer", value: "Advanced driving and display settings" },
  ],
  visual: [
    { label: "Display", page: "display", value: "Adjust screen brightness and display timing" },
    { label: "Driving Screen Widgets, Colors & Layout", page: "ui_layout" },
    { label: "Quick Select", page: "favorites" },
    { label: "Adj Spot Camera & Preview", page: "pip" },
  ],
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
  if (label.startsWith("Arming")) return { label: "Arming", tone: "warning", detail: subtitle }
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
      if (!background) this.data = this.pending = null
      else this.expireMonitorStatus()
      this.error = saving ? "Saving timed out. Checking saved values before another change." : "Settings could not connect. Reconnecting automatically…"
      this.publish({ status: background && this.data ? "ready" : "unavailable", data: this.data, pending: this.pending, error: this.error })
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
  template: `<button type="button" class="gx-btn gx-btn--tonal gx-chip gx-settings__mode" :disabled="saving" :aria-pressed="advanced"
    :title="advanced ? 'Switch to Simple' : 'Switch to Advanced'" aria-label="Settings mode"
    @click="$emit('change', advanced ? 'simple' : 'advanced')">
    <i class="bi" :class="advanced ? 'bi-chevron-contract' : 'bi-chevron-expand'" aria-hidden="true"></i>
    <span>{{ advanced ? 'Advanced' : 'Simple' }}</span>
  </button>`,
}

export const SettingsPage = {
  emits: ["nested"],
  components: { SettingsMode, WikiHelp, GxCollapse, AppReminderSettings, BrandThemeCard, GxSaveDialog, GxState, GalaxySettingRow, OnroadLayoutPage, FavoritesPage, SoundPacks, CloudProviderPage, ReverseProxySettings, GxNotice, VehicleControlsPage },
  props: {
    mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    initialPage: { type: String, default: "hub" }, title: { type: String, default: "Toggles" },
    initialSection: { type: String, default: null }, showPreferences: { type: Boolean, default: true }, returnTo: { type: Function, default: null }
  },
  setup(props) {
    const navigation = route.view
    const navigationKey = `${props.initialPage}:${props.initialSection || ""}`
    const saved = navigation.settings?.key === navigationKey ? navigation.settings : null
    const state = reactive({ status: "idle", data: null, pending: null, error: "", modeError: "", showLoading: false, section: props.initialSection || "lateral", layoutOpen: false, layoutPanel: "widgets", favoritesOpen: false, soundChoicesDirty: false, testingSound: false, openCards: [], jerkOpen: false, parents: [], panelDirection: 1, settingsPreference, pageLevels: {} })
    if (saved) Object.assign(state, { section: saved.section, parents: saved.parents.slice() })
    const feed = new SettingsFeed({ publish: (update) => Object.assign(state, update), unauthorized: props.unauthorized, cache: settingsPages })
    return { state, feed, sections: SETTINGS_SECTIONS, navigation, navigationKey, restoredPage: saved?.page }
  },
  computed: {
    visibleSections() {
      return this.sections.filter(section => {
        if (section.id === "vehicle") return true
        const pages = SECTION_LINKS[section.id]?.map(row => row.page) || section.pages
        return pages.some(page => settingVisible({ levels: this.state.pageLevels?.[page] }, this.advancedMode))
      })
    },
    categoryVisible() { return settingVisible({ level: this.state.data?.level }, this.advancedMode) },
    advancedMode() { return this.state.settingsPreference?.mode === "advanced" },
    sectionRequestCount() { return sectionRequest.count },
    sentryStatus() { return sentryMonitorStatus(this.state.data, this.state.error) },
    busy() { return this.state.settingsPreference?.saving || settingsBusy(this.state) || !!this.state.testingSound || !!this.$refs?.vehicleEditor?.busy },
    vehicleSection() { return this.initialPage === "hub" && this.activeSection.id === "vehicle" },
    activeSection() {
      const page = (this.state.data?.page || "hub").split("/")[0]
      return this.sections.find((section) => page === "hub" ? section.id === this.state.section : section.pages.includes(page)) || this.sections[0]
    },
    atSectionRoot() {
      if (!this.state.data && this.initialPage === "hub" && !this.state.parents?.length) return true
      return this.state.data?.page === "hub" ||
        (this.activeSection.pages.length === 1 && this.state.data?.page === this.activeSection.pages[0])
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
      return entries.map(entry => ({ ...entry, row: { ...entry.row, level: settingLevel(entry.row) },
        visible: settingVisible(entry.row, this.state.settingsPreference?.mode === "advanced") }))
      .filter(({ row }) => !isPipCropRow(row)).filter(({ row, index }) => {
        const previous = rows[index - 1]
        return !(["sounds", "display"].includes(this.state.data?.page) && row.repairValue === "Auto" &&
          previous?.choices?.includes("Auto") && settingControl(previous) === "slider" && row.label === `Use Auto ${previous.label}`)
      })
    },
    // A heading row starts its own card; the rows after it belong to that card.
    rowCards() {
      const heads = []
      const owner = (this.state.data?.rows || []).map((row) => {
        if (row.heading) heads.push({ title: row.label, key: row.id || row.key, collapsible: !!row.collapsed, desc: row.reason || "" })
        return heads.length
      })
      const cards = [{ title: "", key: "main", entries: [], collapsible: false, open: true }, ...heads.map(({ title, key, collapsible, desc }) => ({ title, key, desc, entries: [], collapsible, open: !collapsible }))]
      for (const entry of this.visibleRows) if (!entry.row.heading) cards[owner[entry.index] || 0].entries.push(entry)
      for (const card of cards) if (card.collapsible) card.open = this.state.openCards.includes(card.key)
      const page = this.state.data?.page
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
      return teslaWheel && !cards[0].entries.length && kept.length > 1 ? kept.slice(1) : kept
    },
  },
  watch: {
    "state.data.page"() { this.state.jerkOpen = false; closeAlphaWhy(false) },
    sectionRequestCount() {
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
    await this.feed.start(this.restoredPage || this.initialPage)
    await nextTick()
    if (this.feed.active && this.navigation.scroll) window.scrollTo(this.navigation.scroll.x, this.navigation.scroll.y)
  },
  beforeUnmount() {
    clearTimeout(this.loadingTimer)
    closeAlphaWhy(false)
    const { data, section, parents } = this.state
    this.navigation.settings = {
      key: this.navigationKey, page: data?.page || this.restoredPage || this.initialPage, section, parents: parents.slice(),
    }
    this.navigation.searchPage = this.initialPage === "hub" ? "" : this.initialPage
    this.feed.stop()
  },
  methods: {
    ensureVisibleSelection() {
      if (this.showPreferences === false || this.vehicleSection || this.busy || !this.state.data) return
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
    toggleCard(title) {
      const open = this.state.openCards
      const at = open.indexOf(title)
      if (at < 0) open.push(title)
      else open.splice(at, 1)
    },
    async openCropEditor() { (await import("./router.js")).navigate("/cameras/pip") },
    // The embedded editor switches targets through the routed editor, which keeps the leave guard.
    async openLayoutTarget(target) { (await import("./router.js")).navigate(target === "projection" ? "/theme_maker/starport" : "/theme_maker") },
    rowKey(row, index) { return `${this.state.data.page}:${row.id || row.key || row.page || index}` },
    closeLayout() { this.state.layoutOpen = false; this.state.section = "visual"; this.feed.start(this.initialPage) },
    closeFavorites() { this.state.favoritesOpen = false; this.state.section = "visual"; this.feed.start("hub") },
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
    <section v-else class="gx-settings" :aria-label="title || state.data?.title || 'Settings'" :inert="busy" :aria-busy="busy || undefined">
      <div v-if="title && (initialPage !== 'hub' || atSectionRoot)" class="gx-settings__header gx-page-header"><h2>{{ title }}</h2><SettingsMode v-if="mode === 'local' && showPreferences" :advanced="advancedMode" :saving="state.settingsPreference.saving" @change="setSettingsMode" /><WikiHelp :page="state.data?.page === 'hub' ? activeSection.id : (state.data?.page || initialPage)" /></div>
        <div v-if="mode === 'local' && initialPage === 'hub' && atSectionRoot" class="gx-settings-tabs" aria-label="Settings sections">
          <button v-for="section in visibleSections" :key="section.id" type="button" class="gx-chip" :aria-pressed="section.id === activeSection.id" @click="selectSection(section)">{{ section.label }}</button>
        </div>
      <p class="gx-page-description" v-if="state.data?.page === 'data'">Configure cloud services, remote access and data uploads.</p>
      <p class="gx-page-description" v-else-if="initialPage === 'pip'">Choose when to show the camera and adjust its saved crop. Use the crop editor for a live preview.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'sounds'">Adjust alert and chime volumes. Test alert plays on your comma while offroad; Auto previews a quiet-cabin starting level. 0% mutes soft-disable sounds. Emergency warnings remain audible.</p>
      <p class="gx-page-description" v-else-if="(state.data?.page || initialPage) === 'display'">Brightness, screen sleep, and interaction timing.</p>
      <p class="gx-page-description" v-else-if="initialPage === 'lane_change'">Configure lane-change assistance, signal timing, steering pace and following gap.</p>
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
      <GxState v-if="mode !== 'local'">Local settings are unavailable in preview.</GxState>
      <template v-else>
        <GxNotice v-if="state.data && state.data.vehicleIdentified === false" tone="info">Vehicle not identified yet. <template v-if="vehicleSection">You can choose a vehicle manually below while offroad.</template><template v-else>Turn on the car and wait for fingerprinting; vehicle-specific settings will then appear here.</template></GxNotice>
        <GxState v-if="state.status === 'loading' && state.showLoading" loading>Reading your device’s saved preferences…</GxState>
        <GxNotice tone="danger" v-else-if="state.status === 'unavailable' && !state.error">The device could not read these preferences. Reconnecting automatically…</GxNotice>
        <GxNotice tone="danger" v-if="state.error || state.modeError">{{ state.error || state.modeError }}
          </GxNotice>
        <div class="gx-panel-stage" :style="{'--panel-direction': state.panelDirection}">
          <Transition name="gx-panel" @before-enter="$event.inert = false" @before-leave="$event.inert = true">
          <div v-if="state.data || vehicleSection" :key="vehicleSection ? 'vehicle' : state.data.page + activeSection.id" class="gx-settings__body">
            <VehicleControlsPage ref="vehicleEditor" v-if="vehicleSection" :mode="mode" :unauthorized="unauthorized" />
            <GxCollapse><div v-if="['data', 'browser_preferences'].includes(state.data?.page)" v-show="categoryVisible" :inert="!categoryVisible">
            <CloudProviderPage ref="cloudProvider" v-if="state.data?.page === 'data'" :mode="mode" :unauthorized="unauthorized" />
            <ReverseProxySettings v-if="state.data?.page === 'data'" :mode="mode" :unauthorized="unauthorized" />
            <AppReminderSettings v-if="state.data?.page === 'browser_preferences'" />
            <BrandThemeCard v-if="state.data?.page === 'browser_preferences'" />
            </div></GxCollapse>
            <template v-if="!vehicleSection && state.data && state.data.page !== 'browser_preferences'">
            <div v-if="state.data.page === 'pip'" class="gx-settings__actions gx-actions">
              <button type="button" class="gx-btn gx-btn--tonal" @click="openCropEditor"><i class="bi bi-crop" aria-hidden="true"></i> Crop editor</button>
            </div>
            <div v-if="state.jerkOpen" class="gx-settings__actions gx-actions">
              <button type="button" class="gx-btn gx-btn--tonal" @click="state.jerkOpen = false"><i class="bi bi-arrow-left" aria-hidden="true"></i> {{ state.data.title }}</button>
            </div>
            <GxCollapse v-for="(card, cardIndex) in rowCards" :key="card.key"><section :data-setting="card.key || undefined" v-show="!card.entries.length || card.entries.some(entry => entry.visible)" class="gx-card gx-settings__section">
              <button v-if="card.collapsible" type="button" class="gx-section__header gx-section__header--toggle" :aria-expanded="card.open" @click="toggleCard(card.key)"><i class="bi bi-car-front" aria-hidden="true"></i><span class="gx-section__title">{{ card.title }}</span><i class="bi" :class="card.open ? 'bi-chevron-up' : 'bi-chevron-down'" aria-hidden="true"></i></button>
              <div v-else-if="!['main', 'jerk'].includes(card.key)" class="gx-section__header" :class="{ 'gx-section__header--about': card.desc }"><i class="bi bi-car-front" aria-hidden="true"></i><span class="gx-section__heading"><span class="gx-section__title">{{ card.title }}</span><span v-if="card.desc" class="gx-section__about">{{ card.desc }}</span></span></div>
              <div v-else class="gx-section__header"><i class="bi" :class="activeSection.icon" aria-hidden="true"></i><span class="gx-section__title">{{ state.jerkOpen ? card.title : state.data.page === 'hub' ? activeSection.label : state.data.title }}</span>
                <div v-if="state.data.page === 'sentry'" class="gx-sentry-status" :class="'gx-sentry-status--' + sentryStatus.tone" role="status">
                  <strong class="gx-sentry-status__label"><span class="gx-status-dot" aria-hidden="true"></span>{{ sentryStatus.label }}</strong>
                  <span class="gx-sentry-status__detail">{{ sentryStatus.detail }}</span>
                </div>
                <SettingsMode v-if="mode === 'local' && showPreferences && initialPage === 'hub' && !atSectionRoot" :advanced="advancedMode" :saving="state.settingsPreference.saving" @change="setSettingsMode" />
                <WikiHelp v-if="title && initialPage === 'hub' && !atSectionRoot" :page="state.data.page" />
                </div>
              <GxCollapse><div v-if="card.open">
              <GxCollapse v-for="{ row, index, visible } in card.entries" :key="rowKey(row, index)"><div v-show="visible" :inert="!visible"><GalaxySettingRow :row="row" :index="index"
                :busy="busy" :disabled="!!state.error || !row.available" :save-value="(index, value) => feed.previewValue(index, value)" :test-alert="state.data.page === 'sounds' ? testAlert : null"
                @open="open" @review="(index, direction) => feed.preview(index, direction)" @reset-default="index => feed.resetDefault(index)" /></div></GxCollapse>
              <div v-if="card.jerkLink" class="gx-row">
                <span class="gx-row__label">Jerk settings</span>
                <button type="button" class="gx-btn gx-btn--tonal" @click="state.jerkOpen = true">Manage</button>
              </div>
              </div></GxCollapse>
              <div v-if="!cardIndex && !visibleRows.length" class="gx-empty"><template v-if="state.data.page === 'starport_options'">Turn on StarPort to manage connection options. <a class="gx-link" href="#/starport">Open StarPort setup</a></template><template v-else>No matching settings.</template></div>
            </section></GxCollapse>
            <GxCollapse><div v-if="state.data.page === 'sounds'" v-show="categoryVisible" :inert="!categoryVisible"><SoundPacks :unauthorized="unauthorized" :busy="busy" @installed="refreshSoundChoices" @removed="refreshSoundChoices" /></div></GxCollapse>
            </template>
          </div>
          </Transition>
        </div>
        <GxSaveDialog v-if="state.pending" labelledby="gx-settings-confirm-title" title="Confirm Saved Preference" :question="state.pending.question" @cancel="feed.cancel()" @save="feed.confirm()" />
      </template>
    </section>`,
}
