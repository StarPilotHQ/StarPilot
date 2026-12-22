import { WikiHelp } from './wiki-help.js'
import { GxState } from "./state.js"
import { SettingsPage } from "./settings.js"
import { GxNotice } from "./notice.js"
import { BluetoothNotice, bluetoothConnection } from "./bluetooth-notice.js"
import { SnapshotFeed } from "./snapshot-feed.js"
import { BalancedImage } from "./white-balance.js"
import { deleteRecords, storedSize } from "./record-deletion.js"
import { GxConfirmDialog, GxDialog } from "./dialog.js"

// Historical motion records and independently configured notifications.
const ID = /^[0-9a-f]{32}$/

export function validSentryEvents(value) {
  if (value?.schemaVersion !== 1 || value.source !== "local" || typeof value.scanIncomplete !== "boolean" ||
      value.capacity !== 512 || !Array.isArray(value.events) || value.events.length > 512) return false
  if (value.storageBytes !== undefined && (!Number.isSafeInteger(value.storageBytes) || value.storageBytes < 0)) return false
  if (value.storageIncomplete !== undefined && typeof value.storageIncomplete !== "boolean") return false
  const seen = new Set()
  return value.events.every((event) => {
    if (event === null || typeof event !== "object" || Object.keys(event).some((key) => !["eventId", "kind", "systemTimeMs", "images", "simulated", "voltage", "cutoff"].includes(key)) ||
        (event.kind === "battery" ? ![event.voltage, event.cutoff].every((tenths) => Number.isSafeInteger(tenths) && tenths > 0 && tenths < 1000) :
          event.voltage !== undefined || event.cutoff !== undefined) ||
        (event.simulated !== undefined && event.simulated !== true) ||
        (event.images !== undefined && (!Array.isArray(event.images) || event.images.length > 2 ||
          new Set(event.images).size !== event.images.length || event.images.some((camera) => !["wide", "cabin"].includes(camera)))) ||
        typeof event.eventId !== "string" || !ID.test(event.eventId) || seen.has(event.eventId) ||
        !["warning", "alarm", "selfie", "battery"].includes(event.kind) || !Number.isSafeInteger(event.systemTimeMs) ||
        event.systemTimeMs <= 0 || event.systemTimeMs > 8_640_000_000_000_000) return false
    seen.add(event.eventId)
    return true
  })
}

export const systemTime = (milliseconds) => Number.isSafeInteger(milliseconds) && milliseconds > 0 && milliseconds <= 8_640_000_000_000_000
  ? new Date(milliseconds).toLocaleString() : "Unavailable"

export class SentryEventsFeed extends SnapshotFeed {
  static endpoint = "./api/sentry/events"
  static valid = validSentryEvents
  static subject = "local motion events"
  static unavailable = "Local motion events are unavailable."
  static invalid = "Local motion records are unavailable."
  stop() { this.deleting = false; super.stop() }
  emit() { this.publish({ status: this.status, data: this.data, error: this.error, deleting: this.deleting === true }) }
  remove(eventId) {
    if (eventId != null && !ID.test(eventId)) return Promise.resolve(false)
    return deleteRecords(this, "./api/sentry/events/delete", eventId == null ? { all: true, confirmed: true } : { eventId }, {
      valid: validSentryEvents,
      accept: data => { this.data = data; this.status = "ready"; this.error = ""; this.emit() },
    })
  }
}

const KINDS = { alarm: { label: "Alarm", icon: "bi-bell" }, warning: { label: "Motion", icon: "bi-exclamation-triangle" },
  selfie: { label: "Selfie", icon: "bi-camera" }, battery: { label: "Low battery", icon: "bi-battery-half" } }
const pad = (n) => String(n).padStart(2, "0")
const isoDate = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
const dayLabel = (iso) => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" }) }

export function ago(milliseconds, now = Date.now()) {
  const minutes = Math.floor((now - milliseconds) / 60000)
  if (minutes < 1) return "just now"
  if (minutes < 60) return `${minutes}m ago`
  if (minutes < 1440) return `${Math.round(minutes / 60)}h ago`
  return `${Math.round(minutes / 1440)}d ago`
}

// Newest first, with the local date, time and hour each event falls on.
export function timeline(events) {
  return [...events].sort((a, b) => b.systemTimeMs - a.systemTimeMs).map((event) => {
    const date = new Date(event.systemTimeMs)
    return { ...event, date: isoDate(date), hour: date.getHours() + date.getMinutes() / 60,
      time: date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" }) }
  })
}

export const SentryEventsPage = {
  name: "SentryEventsPage",
  components: { WikiHelp, GxState, GxNotice, GxDialog, GxConfirmDialog, BluetoothNotice, SettingsPage, BalancedImage },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    go: { type: Function, required: true }, initialTab: { type: String, default: "events" } },
  data() {
    return { bluetooth: bluetoothConnection(), status: "idle", data: null, error: "", deleting: false,
      day: null, filter: "all", cameras: {}, highlighted: "", expanded: null, pendingDelete: null, calendar: false, month: null, now: Date.now() }
  },
  created() { this.feed = new SentryEventsFeed({ publish: (update) => Object.assign(this.$data, update), unauthorized: this.unauthorized }) },
  mounted() {
    this.visibility = () => { if (document.hidden) this.feed.stop(); else if (this.mode === "local") this.feed.start() }
    document.addEventListener("visibilitychange", this.visibility)
    if (this.mode === "local" && !document.hidden) this.feed.start()
    if (this.initialTab && this.initialTab !== "events") this.scrollSection(this.initialTab)
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.feed.stop() },
  watch: { initialTab(tab) { this.scrollSection(tab) },
    // The event list loads above Settings and pushes it down.
    status(now, before) { if (now === "ready" && before === "loading" && this.initialTab === "settings") this.scrollSection("settings") },
    data() { this.now = Date.now() } },
  computed: {
    kinds: () => KINDS,
    events() { return timeline(this.data?.events || []) },
    dates() { return [...new Set(this.events.map((event) => event.date))] },
    latest() { return this.dates[0] || isoDate(new Date(this.now)) },
    selected() { return this.day === null ? this.latest : this.day },
    stripDate() { return this.selected || this.latest },
    strip() { return this.events.filter((event) => event.date === this.stripDate) },
    filters() { return ["all", ...Object.keys(KINDS).filter((kind) => this.events.some((event) => event.kind === kind))] },
    dated() { return this.events.filter((event) => !this.selected || event.date === this.selected) },
    shown() { return this.dated.filter((event) => this.filter === "all" || event.kind === this.filter) },
    groups() {
      const groups = []
      for (const event of this.shown) {
        if (groups.at(-1)?.date !== event.date) groups.push({ date: event.date, label: dayLabel(event.date), events: [] })
        groups.at(-1).events.push(event)
      }
      return groups
    },
    older() { return this.dates.find((date) => date < this.stripDate) || "" },
    newer() { return this.dates.findLast((date) => date > this.stripDate) || "" },
    calendarMonth() { const [y, m] = (this.month || this.stripDate).split("-").map(Number); return { year: y, month: m - 1 } },
    calendarTitle() { return new Date(this.calendarMonth.year, this.calendarMonth.month, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" }) },
    calendarCells() {
      const { year, month } = this.calendarMonth
      const blanks = Array.from({ length: new Date(year, month, 1).getDay() }, (_, i) => ({ key: "b" + i }))
      return blanks.concat(Array.from({ length: new Date(year, month + 1, 0).getDate() }, (_, i) => {
        const iso = `${year}-${pad(month + 1)}-${pad(i + 1)}`
        return { key: iso, iso, day: i + 1, kind: this.dayKind(iso) }
      }))
    },
  },
  methods: {
    systemTime, storedSize, dayLabel,
    ago(ms) { return ago(ms, this.now) },
    imageUrl: (event, camera) => "./api/sentry/image/" + event.eventId + "/" + camera,
    camera(event) { return event.images.includes(this.cameras[event.eventId]) ? this.cameras[event.eventId] : event.images[0] },
    other(event) { return event.images.find((camera) => camera !== this.camera(event)) },
    cameraName: (camera) => camera === "cabin" ? "Cabin" : "Road",
    confirmDelete() {
      const target = this.pendingDelete
      this.pendingDelete = null
      return this.feed.remove(target?.all ? null : target?.eventId)
    },
    dayKind(iso) {
      const kinds = this.events.filter((event) => event.date === iso).map((event) => event.kind)
      return kinds.includes("alarm") ? "alarm" : kinds.includes("warning") ? "warning" : kinds.includes("battery") ? "battery" : kinds.length ? "selfie" : ""
    },
    pick(iso) { this.day = iso; this.calendar = false; this.month = null },
    shiftMonth(delta) { const { year, month } = this.calendarMonth; const date = new Date(year, month + delta, 1); this.month = isoDate(date) },
    jump(event) {
      this.filter = "all"
      this.highlighted = event.eventId
      this.$nextTick(() => document.getElementById("sentry-event-" + event.eventId)?.scrollIntoView({ behavior: "smooth", block: "center" }))
    },
    scrollSection(section) {
      this.$nextTick(() => document.getElementById("sentry-panel-" + section)?.scrollIntoView({ block: "start" }))
    },
  },
  template: `
    <div class="gx-view gx-home gx-sentry" aria-label="Sentry">
      <header class="gx-settings__header gx-page-header"><div><h1>Sentry</h1>
        <p>Review parked events, configure motion monitoring, and choose what sends notifications.</p></div>
        <div class="gx-actions"><WikiHelp :path="initialTab === 'settings' ? '/cameras/sentry-settings' : '/cameras/events'" /><button type="button" class="gx-btn gx-btn--tonal" @click="scrollSection('settings')"><i class="bi bi-gear" aria-hidden="true"></i> Settings</button></div></header>

      <section id="sentry-panel-events" aria-label="Sentry events" class="gx-sentry__events">
        <h3>Events</h3>
        <GxState v-if="mode !== 'local'">Local motion records are unavailable in preview.</GxState>
        <template v-else>
          <GxState v-if="status === 'loading'" loading>Reading local motion events…</GxState>
          <GxNotice tone="danger" v-if="error">{{ error }}</GxNotice>
          <template v-if="status === 'ready' && data">
            <div class="gx-card gx-sentry-day">
              <div class="gx-sentry-day__bar">
                <div class="gx-sentry-day__picker">
                  <button type="button" class="gx-icon-btn" aria-label="Older event date" :disabled="!older" @click="pick(older)"><i class="bi bi-chevron-left" aria-hidden="true"></i></button>
                  <button type="button" class="gx-chip gx-sentry-day__date" :aria-expanded="calendar" aria-controls="sentry-calendar" @click="calendar = !calendar; month = null">
                    <i class="bi bi-calendar3" aria-hidden="true"></i>{{ selected ? dayLabel(selected) : 'All dates' }}<i class="bi" :class="calendar ? 'bi-chevron-up' : 'bi-chevron-down'" aria-hidden="true"></i></button>
                  <button type="button" class="gx-icon-btn" aria-label="Newer event date" :disabled="!newer" @click="pick(newer)"><i class="bi bi-chevron-right" aria-hidden="true"></i></button>
                </div>
                <span class="gx-note">{{ strip.length }} {{ strip.length === 1 ? 'event' : 'events' }}{{ selected ? '' : ' on ' + dayLabel(stripDate) }}</span>
              </div>
              <div v-if="calendar" id="sentry-calendar" class="gx-sentry-calendar">
                <div class="gx-sentry-calendar__head"><button type="button" class="gx-icon-btn" aria-label="Previous month" @click="shiftMonth(-1)"><i class="bi bi-chevron-left" aria-hidden="true"></i></button>
                  <strong>{{ calendarTitle }}</strong><button type="button" class="gx-icon-btn" aria-label="Next month" @click="shiftMonth(1)"><i class="bi bi-chevron-right" aria-hidden="true"></i></button></div>
                <div class="gx-sentry-calendar__grid" aria-hidden="true"><span v-for="(name, index) in ['S', 'M', 'T', 'W', 'T', 'F', 'S']" :key="index">{{ name }}</span></div>
                <div class="gx-sentry-calendar__grid">
                  <template v-for="cell in calendarCells" :key="cell.key">
                    <span v-if="!cell.iso"></span>
                    <button v-else type="button" class="gx-sentry-calendar__day" :class="{ 'gx-sentry-calendar__day--has': cell.kind }" :aria-pressed="selected === cell.iso" :aria-label="dayLabel(cell.iso)" @click="pick(cell.iso)">
                      {{ cell.day }}<span class="gx-sentry-dot" :class="cell.kind && 'gx-sentry-dot--' + cell.kind"></span></button>
                  </template>
                </div>
                <div class="gx-actions gx-sentry-calendar__foot"><button type="button" class="gx-btn gx-btn--tonal" @click="pick('')">Show all dates</button>
                  <button type="button" class="gx-btn" @click="pick(latest)">Latest</button></div>
              </div>
              <div class="gx-sentry-strip" role="group" :aria-label="'Events on ' + dayLabel(stripDate) + ' by time of day'">
                <button v-for="event in strip" :key="event.eventId" type="button" class="gx-sentry-strip__mark" :class="'gx-sentry-dot--' + event.kind"
                  :style="{ left: Math.min(97, Math.max(3, event.hour / 24 * 100)) + '%' }" :title="event.time + ' · ' + kinds[event.kind].label"
                  :aria-label="kinds[event.kind].label + ' at ' + event.time" @click="jump(event)"></button>
                <span v-if="!strip.length" class="gx-note">No events on this date</span>
              </div>
              <div class="gx-sentry-strip__scale" aria-hidden="true"><span>12a</span><span>6a</span><span>12p</span><span>6p</span><span>12a</span></div>
            </div>

            <div class="gx-sentry-filters" role="group" aria-label="Event type">
              <button v-for="kind in filters" :key="kind" type="button" class="gx-chip" :aria-pressed="filter === kind" @click="filter = kind">
                {{ kind === 'all' ? 'All (' + dated.length + ')' : kinds[kind].label + ' (' + dated.filter(event => event.kind === kind).length + ')' }}</button>
            </div>
            <div class="gx-actions gx-sentry-events__bar"><p class="gx-note">{{ shown.length }} shown · {{ data.storageIncomplete ? 'at least ' : '' }}{{ storedSize(data.storageBytes) }} stored</p>
              <button v-if="data.events.length" type="button" class="gx-btn gx-btn--tonal" :disabled="deleting" @click="pendingDelete = { all: true }">Delete All ({{ data.events.length }})</button></div>
            <GxNotice v-if="data.scanIncomplete" tone="warn">This scan was incomplete. More local motion events may exist.</GxNotice>
            <GxState v-if="!data.events.length">No motion events yet. Events appear here when Sentry detects motion while parked.</GxState>
            <div v-else-if="!shown.length" class="gx-card gx-panel gx-stack gx-sentry-empty"><p class="gx-note">No matching events{{ selected ? ' on ' + dayLabel(selected) : '' }}.</p>
              <button type="button" class="gx-btn" @click="pick(latest); filter = 'all'">Show {{ dayLabel(latest) }}</button></div>
            <BluetoothNotice v-if="bluetooth && data.events.some(event => event.images?.length)" feature="Motion event images" />

            <div v-for="group in groups" :key="group.date" class="gx-sentry-group">
              <h3 class="gx-sentry-group__day">{{ group.label }}</h3>
              <ol class="gx-sentry-list">
                <li v-for="event in group.events" :key="event.eventId" :id="'sentry-event-' + event.eventId" class="gx-sentry-list__item">
                  <div class="gx-sentry-list__head">
                    <span class="gx-pill gx-sentry-kind" :class="'gx-sentry-kind--' + event.kind"><i class="bi" :class="kinds[event.kind].icon" aria-hidden="true"></i>{{ kinds[event.kind].label }}</span>
                    <strong>{{ event.time }}</strong><span class="gx-note">{{ ago(event.systemTimeMs) }}</span>
                    <button type="button" class="gx-icon-btn gx-sentry-list__delete" :aria-label="'Delete ' + kinds[event.kind].label.toLowerCase() + ' event'" :disabled="deleting" @click="pendingDelete = event"><i class="bi bi-trash3" aria-hidden="true"></i></button>
                  </div>
                  <article class="gx-card gx-sentry-event" :class="{ 'gx-sentry-event--highlighted': highlighted === event.eventId }">
                    <div v-if="!bluetooth && event.images?.length" class="gx-sentry-event__frame">
                      <button type="button" class="gx-sentry-event__open" :aria-label="'Expand ' + cameraName(camera(event)) + ' photo'" @click="expanded = { event, camera: camera(event) }">
                        <BalancedImage :key="camera(event)" :balance="camera(event) === 'cabin'" :src="imageUrl(event, camera(event))" :alt="cameraName(camera(event)) + ' camera at ' + kinds[event.kind].label.toLowerCase() + ' event'" class="gx-media" />
                        <span class="gx-sentry-event__expand"><i class="bi bi-arrows-angle-expand" aria-hidden="true"></i>Expand</span></button>
                      <button v-if="other(event)" type="button" class="gx-sentry-event__pip" :aria-label="'Show ' + cameraName(other(event)) + ' camera'" @click="cameras[event.eventId] = other(event)">
                        <BalancedImage :key="other(event)" :balance="other(event) === 'cabin'" :src="imageUrl(event, other(event))" alt="" class="gx-media" /><span class="gx-sentry-event__pip-label" aria-hidden="true"><i class="bi bi-arrow-left-right"></i> {{ cameraName(other(event)) }}</span></button>
                    </div>
                    <div class="gx-panel gx-sentry-event__meta">
                      <span v-if="event.kind === 'battery'">Battery {{ (event.voltage / 10).toFixed(1) }} V, turns off at {{ (event.cutoff / 10).toFixed(1) }} V</span>
                      <span v-else-if="event.images?.length">{{ event.images.map(cameraName).join(' + ') }}</span>
                      <span v-else>No photo</span>
                      <small>{{ systemTime(event.systemTimeMs) }} · Event {{ event.eventId.slice(0, 8) }}</small>
                    </div>
                  </article>
                </li>
              </ol>
            </div>
            <p class="gx-note">Timestamps use the device clock and may be inaccurate.</p>
          </template>
        </template>
      </section>

      <section id="sentry-panel-settings" aria-label="Sentry settings">
        <h3>Settings</h3>
        <SettingsPage :mode="mode" :unauthorized="unauthorized" initial-page="sentry" title="" /></section>

      <GxConfirmDialog v-if="pendingDelete" labelledby="sentry-delete-title" :title="pendingDelete.all ? 'Delete all Sentry events?' : 'Delete this ' + kinds[pendingDelete.kind].label.toLowerCase() + ' event?'"
        :question="pendingDelete.all ? 'Every saved event and photo is removed. This cannot be undone.' : 'Its photos are removed. This cannot be undone.'"
        :confirm-label="pendingDelete.all ? 'Delete all' : 'Delete'" @cancel="pendingDelete = null" @confirm="confirmDelete" />
      <GxDialog v-if="expanded" labelledby="sentry-photo-title" class="gx-sentry-photo" @close="expanded = null">
        <h3 id="sentry-photo-title">{{ kinds[expanded.event.kind].label }} · {{ systemTime(expanded.event.systemTimeMs) }}</h3>
        <div v-if="expanded.event.images.length > 1" class="gx-tabs gx-model-mode gx-segmented" role="group" aria-label="Camera">
          <button v-for="camera in expanded.event.images" :key="camera" type="button" :aria-pressed="expanded.camera === camera" @click="expanded.camera = camera">{{ cameraName(camera) }}</button></div>
        <div class="gx-live__frame"><BalancedImage :key="expanded.camera" :balance="expanded.camera === 'cabin'" :src="imageUrl(expanded.event, expanded.camera)" :alt="cameraName(expanded.camera) + ' camera, full frame'" class="gx-media" /></div>
        <template #actions><button type="button" class="gx-btn" @click="expanded = null">Close</button></template>
      </GxDialog>
    </div>`,
}
