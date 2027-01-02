import { sheets } from './compact-sheets.js'
import { WikiHelp } from './wiki-help.js'
import { GxCollapse } from './disclosure.js'
import { ONROAD_LAYOUT_TEMPLATE } from "./onroad-layout-template.js"
import { GxState } from "./state.js"
import { guardUnload } from "./unload-guard.js"
import { abortable, PollTimer, connectionError } from "./polling.js"
import { nextTick, reactive, watch } from "../vendor/vue/vue.esm-browser.js"
import { LayoutPreviewFeed, PREVIEW_SCENES, PreviewQueue, previewScene, sceneHidesWidget } from "./layout-preview.js"
import { LEAD_INFO, PROJECTION_WORDMARK, editorSnapshot, projectionPayload } from "./projection-layout.js"
import { GalaxySelect } from "./galaxy-select.js"
import { GxNotice } from "./notice.js"
import { GxDialog } from "./dialog.js"
import { signalColor } from "./uniden-preview.js"
import { GalaxySettingRow, switchRow } from "./galaxy-setting-row.js"
import { sliderFill } from "./slider.js"
import { showDraftChange } from "./save-feedback.js"
import { snapTargets, snapMove, snapResize, snapThreshold } from "./layout-snap.js"
import { downloadText } from "./download.js"
import { LAYOUT_SCREENS, MAX_LAYOUT_BACKUP_BYTES, decodeLayoutBackup, encodeLayoutBackup, exportLayout, importLayout, importWarning, layoutFileName } from "./layout-backup.js"

import { PROFILES, ROAD_COLORS, PATH_MODES, HEX, PROJECTION_DISPLAY_SWITCHES, layoutDocument, previewDocument, withDisplay, orderedWidgetIds, widgetPalette, withAlpha, widgetSize, placementLimits, clampBox, clampPlacement, overlapsReserved, previewPoint, speedDisplay, speedDisplayRect, validDocument, validSnapshot, wheelRotationAvailable, withSpeedDisplay } from "./onroad-layout-document.js"
export { layoutDocument, previewDocument, withDisplay, orderedWidgetIds, widgetPalette, withAlpha, widgetSize, placementLimits, clampBox, clampPlacement, overlapsReserved, previewPoint, validDocument, validSnapshot } from "./onroad-layout-document.js"

const previewVisibilityKey = projection => "gx-layout-preview-visibility-v2:" + (projection ? "starport" : "comma")
const oldProjectionVisibilityKey = "gx-layout-preview-visibility-v2:android-auto"
function loadPreviewVisibility(projection) {
  const hidden = { large: {}, compact: projection ? {} : { pip_left: true } }
  try {
    const currentKey = previewVisibilityKey(projection)
    const raw = localStorage.getItem(currentKey) ?? (projection ? localStorage.getItem(oldProjectionVisibilityKey) : null)
    const legacy = raw === null
    const saved = JSON.parse(raw ?? localStorage.getItem(currentKey.replace('-v2:', '-v1:')))
    for (const profile of PROFILES) {
      const widgets = saved?.[profile]
      if (!widgets || typeof widgets !== "object" || Array.isArray(widgets)) continue
      hidden[profile] = {
        ...hidden[profile], ...Object.fromEntries(Object.entries(widgets)
          .filter(([id, value]) => typeof value === "boolean" && !(projection && id === "car_exit") && !(legacy && id === "stopped_timer")))
      }
    }
  } catch { /* Preview controls still work when browser storage is unavailable. */ }
  return hidden
}
const clone = (value) => JSON.parse(JSON.stringify(value))

function fitChangedPlacement(vm, id, before) {
  const layout = vm.layout, pos = layout[id], limits = placementLimits(vm.limitProfile, id, layout)
  let clamped = clampPlacement(vm.limitProfile, id, pos.x, pos.y, layout)
  if (!clamped && limits.minY <= limits.maxY) {
    for (let y = Math.min(Math.round(pos.y), Math.floor(limits.maxY)); y >= Math.ceil(limits.minY); y -= 2) {
      clamped = clampPlacement(vm.limitProfile, id, pos.x, y, layout)
      if (clamped) break
    }
  }
  if (!clamped) {
    vm.state.draft = before
    vm.state.placementError = "Not enough room here for that size — move the widget clear of obstacles first."
    return false
  }
  Object.assign(pos, clamped)
  return true
}
const snapPreferenceKey = "gx-layout-snap-v1"
function loadSnapPreference() {
  try { return localStorage.getItem(snapPreferenceKey) !== "0" } catch { return true }
}
const aidsPreferenceKey = "gx-layout-aids-v1"
function loadAidsPreference() {
  try { return localStorage.getItem(aidsPreferenceKey) !== "0" } catch { return true }
}
// The backdrop hides every movable widget, so only the set of placed widgets, not their positions, changes it.
const backdropKey = (document) => ({ ...document, widgetOrder: undefined,
  layouts: Object.fromEntries(Object.entries(document.layouts).map(([profile, widgets]) => [profile, Object.keys(widgets).sort()])) })

// Open maker pages; a route switch briefly mounts the next editor before the last one leaves.
let makerPagesOpen = 0

// Screen pixels a pointer may wobble before a press on a preview widget becomes a drag.
const DRAG_SLOP = 6
const CAMERA_IDS = ["pip_left", "pip_right"]
const SPEED_DISPLAY_CHOICES = [{ id: "speed", label: "Current speed" }, { id: "both", label: "Both" }, { id: "max", label: "Set speed" }]
// Let swipes scroll before an unarmed widget grabs.
const HOLD_MS = 220

export class OnroadLayoutFeed {
  constructor({ publish, projection = false, unauthorized = () => { }, fetcher = (...args) => fetch(...args),
    later = (fn, ms) => setTimeout(fn, ms), cancelTimer = (id) => clearTimeout(id) }) {
    Object.assign(this, { publish, projection, unauthorized, fetcher, later, cancelTimer })
    this.active = false
    this.generation = 0
    this.request = this.timer = this.data = null
    this.poller = new PollTimer({ read: () => this.load(true), interval: 5000, later, cancel: cancelTimer })
    this.error = ""
    this.needsReload = false
  }

  stop() {
    this.poller.stop()
    this.active = false
    this.generation++
    this.request?.abort()
    if (this.timer !== null) this.cancelTimer(this.timer)
    this.request = this.timer = null
  }

  start() { this.stop(); this.active = true; this.data = null; this.needsReload = false; this.poller.start(); return this.load() }
  load(background = false) { return this.run(null, { background }) }
  save(document) {
    if (!this.data?.editable || this.needsReload || !validDocument(document, this.data.metadata)) return false
    return this.run({ revision: this.data.revision, document: clone(document) })
  }

  async run(body = null, { background = false } = {}) {
    if (!this.active) return
    if (this.request) {
      // Polls yield to anything in flight; an explicit reload replaces a pending poll.
      if (background || this.saving) return
      this.request.abort(); this.generation++; this.cancelTimer(this.timer)
      this.request = this.timer = null
    }
    const saving = body !== null, generation = ++this.generation, request = new AbortController()
    this.request = request
    this.saving = saving
    if (saving || !background || !this.data && !this.error) this.publish({ status: saving ? "saving" : "loading", notice: "" })
    const fail = (message) => {
      this.error = message
      this.needsReload ||= saving
      this.publish({ status: this.data ? "ready" : "unavailable", error: message, needsReload: this.needsReload })
    }
    this.timer = this.later(() => {
      if (!this.active || generation !== this.generation) return
      request.abort()
      this.generation++
      this.request = this.timer = null
      fail(saving ? "Saving timed out. Your edits are kept here while Galaxy checks the saved layout." :
        "Reading colors and layouts timed out. Reconnecting automatically…")
    }, 5000)
    try {
      const response = await abortable(request.signal, () => this.fetcher(this.projection ? "./api/starport/layout" : "./api/ui/layout", {
        credentials: "same-origin", cache: "no-store", signal: request.signal,
        ...(saving ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(this.projection ? projectionPayload(body, this.data.metadata) : body) } : {})
      }))
      if (!this.active || generation !== this.generation) return
      let data = await abortable(request.signal, () => response.json().catch(() => null))
      if (!this.active || generation !== this.generation) return
      if (response.status === 401 || ["access_unavailable", "setup_required"].includes(data?.code)) {
        this.stop(); this.unauthorized(); return
      }
      if (response.status === 409) throw new Error("Saved values or parked status changed. Your edits are kept here. Reload before saving again.")
      if (!response.ok) throw new Error(saving ? "Colors and layout could not be saved. Your edits are kept here. Reload before trying again." :
        "Colors and layout are unavailable. Try reloading.")
      const mapMoved = saving && data.mapDisabledElsewhere === true
      data = this.projection ? editorSnapshot(data) : withDisplay(data)
      if (!validSnapshot(data)) throw new Error("The device returned an unsupported colors and layout document. Reload to try again.")
      const initial = !this.data
      this.data = data
      this.error = ""
      this.needsReload = false
      this.publish({
        status: "ready", data, ...((saving || initial || !background) ? { draft: clone(data.document) } : {}), error: "", needsReload: false,
        notice: saving ? (this.projection ? "StarPort layout saved." : data.failed?.length ?
          "Layout saved, but these display options did not change: " + data.failed.join(", ") + ". Reload and try again." :
          "Colors and both layouts saved.") + (mapMoved ? " The map overlay is now off in the " + (this.projection ? "Big screen" : "StarPort") + " layout." : "") :
          !background && !initial ? "Reloaded the saved layout." : ""
      })
      return true
    } catch (error) {
      if (this.active && generation === this.generation) fail(connectionError(error))
      return false
    } finally {
      if (this.request === request) {
        if (this.timer !== null) this.cancelTimer(this.timer)
        this.request = this.timer = null
        this.saving = false
      }
    }
  }
}

// Which map and route provider the comma uses, so the navigation previews match what it draws.
export const navLook = reactive({ map: "mapbox", routes: "mapbox" })
export async function loadNavLook(fetcher = (...args) => fetch(...args)) {
  try {
    const response = await fetcher("./api/navigation/status", { credentials: "same-origin", cache: "no-store" })
    const data = response.ok ? await response.json() : null
    navLook.map = data?.mapProvider === "google" && data.hasGoogleKey ? "google" : "mapbox"
    navLook.routes = data?.routeProvider === "google" && data.hasGoogleKey ? "google" : "mapbox"
  } catch { /* The Mapbox look stays when navigation is unreachable. */ }
}

// Keep the on-device document and saved backups compatible. Only the editor groups the slots.
const STACK = 'following_distance'
const SLOTS = ['model_confidence', 'conditional_mode', STACK]

function stackProfile(profile, compact) {
  if (!profile?.widgets?.[STACK]) return profile
  const widgets = { ...profile.widgets }
  if (compact) {
    for (const key of SLOTS.slice(0, 2)) widgets[key] = { ...widgets[key], hidden: true }
  }
  widgets[STACK] = { ...widgets[STACK], label: 'Widget Stack', stack: true,
    width: compact ? 60 : 170, height: compact ? 210 : 480 }
  return { ...profile, widgets }
}

function stackLayout(raw, compact) {
  const pos = raw[STACK]
  if (!compact) return { ...raw, [STACK]: { enabled: pos.enabled, x: Math.max(30, Math.min(1945, pos.x - 25)),
    y: Math.max(30, Math.min(570, pos.y - 279)) } }
  const top = raw.model_confidence
  const original = SLOTS.every((key, i) => raw[key].x === 476 && raw[key].y === i * 80)
  return { ...raw, [STACK]: { enabled: SLOTS.some(key => raw[key].enabled),
    x: original ? 467 : top.x, y: original ? 15 : Math.min(30, top.y) } }
}

function placeWidget(vm, id, changes) {
  if (!vm.profile.widgets[id]?.stack) return Object.assign(vm.layout[id], changes)
  const raw = vm.state.draft.layouts[vm.state.profile]
  const { x, y, enabled } = { ...vm.layout[id], ...changes }
  if (vm.state.profile === 'large') {
    Object.assign(raw[id], { x: Math.min(x, 1945) + 25, y: y + 279, enabled })
  } else {
    const original = x === 467 && y === 15
    SLOTS.forEach((key, i) => Object.assign(raw[key], {
      x: original ? 476 : x, y: original ? i * 80 : y + i * 65, enabled }))
  }
}

function restoreDrag(vm, drag) {
  if (vm.profile.widgets[drag.id]?.stack) {
    vm.state.draft.layouts[vm.state.profile] = drag.historyBefore.layouts[vm.state.profile]
  } else Object.assign(vm.layout[drag.id], drag.before)
}

function previewSprite(widget, sprite) {
  const from = widget.speedLayouts?.[sprite?.displayMode], to = widget.speedRect
  if (!from || from === to) return sprite
  const scale = (widget.scale ?? 100) / 100
  const shift = axis => Math.round(from[axis] * scale) - Math.round(to[axis] * scale)
  return { ...sprite, offsetX: (sprite.offsetX || 0) + shift(0), offsetY: (sprite.offsetY || 0) + shift(1) }
}

export const LayoutWidgetPreview = {
  props: ["widget", "palette", "profile", "scene", "clock24Hour", "art", "native"],
  computed: {
    nav() { return navLook },
    googleMap() { return navLook.map === "google" },
    googleRoutes() { return navLook.routes === "google" },
    cardHeight() { return Math.min(this.widget.height, Math.floor(this.widget.width / 2)) },
    roadNameSize() { return Math.max(18, Math.min(this.widget.width, this.widget.height) * .075) },
    sheet() {
      if (this.art?.url || this.profile !== 'compact') return this.art
      if (this.widget.kind === 'driving_mode_descriptions') return undefined
      return sheets[this.scene] || (this.scene === 'general' ? sheets.engaged : undefined)
    },
    sprite() {
      const sprite = this.sheet?.url && previewSprite(this.widget, this.sheet.sprites?.sprites?.[this.widget.id])
      if (!this.widget.stack) return sprite
      // Native Big UI exports the complete expanded dock, cropped to its capsule.
      if (this.profile === 'large' && sprite?.height >= 470) return { ...sprite, offsetX: 0, offsetY: 0 }
    },
    stackIcons() {
      const large = this.profile === 'large'
      const sheet = (!large && this.sheet) || sheets[this.scene] || sheets.general
      return SLOTS.map((key, i) => {
        const sprite = sheet.sprites.sprites[key]
        const scale = large ? [2.22, 2.5, 2.05][i] : i === 1 && this.scene === 'cem_lead' ? .78 : .89
        const y = (large ? [85, 240, 395] : [36, 102, 176])[i]
        const sampleBall = !i && (large || !this.art?.url) && !['slc_disengaged', 'long_only'].includes(this.scene)
        return { key, sprite, sheet, sampleBall, transform: 'translate(' + this.widget.width / 2 + ' ' + y + ') scale(' + scale + ') translate(-30 -40)' }
      })
    },
  },
  methods: {
    unidenSignal: signalColor,
    withAlpha,
    cardLine(text) { return text.length > 13 ? text.slice(0, 12) + "…" : text },
    modeLines(scene, profile) {
      const { mode } = previewScene(scene)
      return profile === "compact" && mode === "Speed Control Only" ? ["Speed Control", "Only"] : [mode]
    },
    pending(scene) { return scene === "general" || scene === "slc_pending" },
  },
  template: `
    <g aria-hidden="true" class="gx-layout-widget-art" :fill="palette.text || '#ffffff'">
      <g v-if="widget.kind === 'phone_notification'" text-anchor="start">
        <rect y="3" :width="widget.width" height="150" rx="30" fill="#0c0d10" opacity=".28" />
        <rect :width="widget.width" height="150" rx="30" fill="#2c2d31" />
        <text x="28" y="36" font-size="21" fill="#c5c1f6">Messages</text>
        <text x="28" y="82" font-size="32" font-weight="700" fill="#f5f4f8">Alex</text>
        <text x="28" y="117" font-size="27" fill="#dad9e1">See you soon!</text>
      </g>
      <svg v-else-if="sprite"
        :x="sprite.offsetX || 0" :y="sprite.offsetY || 0"
        :width="widget.aspectRatio ? widget.width : sprite.width" :height="widget.aspectRatio ? widget.height : sprite.height"
        :viewBox="[sprite.x, sprite.y, sprite.width, sprite.height].join(' ')"
        preserveAspectRatio="xMinYMin meet" data-preview-source="runtime">
        <image :href="sheet.url" :width="sheet.sprites.width" :height="sheet.sprites.height" />
      </svg>
      <g v-else-if="widget.stack" data-preview-source="stack">
        <template v-if="profile === 'compact'">
          <rect x="7" y="0" width="46" height="210" rx="21" fill="#060a12" fill-opacity=".73" />
          <path d="M17 67.5H43 M17 138.5H43" stroke="#f4f8ff" stroke-opacity=".29" />
        </template>
        <template v-else>
          <rect width="170" height="480" rx="85" fill="#050a11" fill-opacity=".867" stroke="#9fb8d0" stroke-opacity=".4" />
          <path d="M52 162H118 M52 317H118" stroke="#acbccb" stroke-width="2" stroke-opacity=".5" />
        </template>
        <defs><linearGradient id="gx-stack-confidence" x2="0" y2="1">
          <stop :stop-color="scene === 'cem_stop_light' ? '#ff0015' : scene.startsWith('cem_') ? '#ffc800' : '#00ffcc'" />
          <stop offset="1" :stop-color="scene === 'cem_stop_light' ? '#ff0059' : scene.startsWith('cem_') ? '#ff7300' : '#00ff26'" />
        </linearGradient></defs>
        <g v-for="{ key, sprite: icon, sheet: source, sampleBall, transform } in stackIcons" :key="key" :transform="transform">
          <circle v-if="sampleBall" cx="30" cy="40" r="18" fill="url(#gx-stack-confidence)" />
          <svg v-else-if="icon?.visible" :x="icon.offsetX || 0" :y="icon.offsetY || 0" :width="icon.width" :height="icon.height"
            :viewBox="[icon.x, icon.y, icon.width, icon.height].join(' ')">
            <image :href="source.url" :width="source.sprites.width" :height="source.sprites.height" />
          </svg>
        </g>
      </g>
      <g v-else-if="!native" data-preview-source="sketch">
      <svg v-if="widget.kind === 'zerog_card' && widget.shape === 'round'" :width="widget.width" :height="widget.height" viewBox="0 0 100 100">
        <circle cx="50" cy="50" r="48" fill="#131224" fill-opacity=".91" :stroke="widget.accent" stroke-width="4" />
        <text x="50" y="50" dominant-baseline="central" text-anchor="middle" fill="white" font-weight="600"
          :font-size="(widget.caption || widget.cardTitle).length > 4 ? 19 : 32">{{ (widget.caption || widget.cardTitle).slice(0, 6) }}</text>
      </svg>
      <svg v-else-if="widget.kind === 'zerog_card'" :width="widget.width" :height="widget.height" overflow="hidden">
        <rect :width="widget.width" :height="widget.height" :rx="widget.height * .18" fill="#131224" fill-opacity=".91" />
        <g :transform="'translate(0 ' + (widget.height - cardHeight) / 2 + ')'">
        <circle :cx="cardHeight / 2" :cy="cardHeight / 2" :r="cardHeight * .15" :fill="widget.accent" />
        <text :x="cardHeight" :y="cardHeight * (widget.caption ? .36 : .60)" :fill="widget.accent"
          :font-size="cardHeight * .32" font-weight="600">{{ cardLine(widget.cardTitle) }}</text>
        <text v-if="widget.caption" :x="cardHeight" :y="cardHeight * .80" fill="white"
          :font-size="cardHeight * .36">{{ cardLine(widget.caption) }}</text>
        </g>
      </svg>
      <template v-else-if="widget.kind === 'driving_mode_descriptions'">
        <text :x="widget.width / 2" :y="widget.height / 2" text-anchor="middle" dominant-baseline="middle"
          :font-size="profile === 'large' ? 64 : 18" font-weight="600" style="filter: drop-shadow(2px 2px 1px #000000aa)">
          <tspan v-for="(line, index) in modeLines(scene, profile)" :key="index" :x="widget.width / 2"
            :y="widget.height / 2 + (index - (modeLines(scene, profile).length - 1) / 2) * 25">{{ line }}</tspan>
        </text>
      </template>
      <template v-else-if="widget.kind === 'stopped_timer' && ['general', 'stopped'].includes(scene)">
        <text :x="widget.width / 2" :y="widget.height * 53 / 112" text-anchor="middle" dominant-baseline="middle" :font-size="widget.height * 64 / 112" font-weight="700" fill="#b67129"
          style="filter: drop-shadow(2px 2px 1px #000000aa)">2 minutes</text>
        <text :x="widget.width / 2" :y="widget.height * 101 / 112" text-anchor="middle" dominant-baseline="middle" :font-size="widget.height * 30 / 112" font-weight="500" fill="#fffffff2"
          style="filter: drop-shadow(2px 2px 1px #000000aa)">14 seconds</text>
      </template>
      <g v-else-if="widget.kind === 'weather'">
        <rect x="1" y="1" :width="widget.width - 2" :height="widget.height - 2" :rx="widget.height * .1"
          :fill="palette.cardFill" :stroke="palette.cardBorder" />
        <svg :x="widget.height * .1" :y="widget.height * .05" :width="widget.height * .8" :height="widget.height * .8" viewBox="0 0 80 80">
          <g fill="none" stroke="#c7aef7" stroke-width="3" stroke-linecap="round">
            <circle cx="27" cy="28" r="13" fill="#c7aef7" />
            <path d="M27 6v-4 M27 50v4 M5 28H1 M49 28h4 M11 12l-3-3 M43 12l3-3 M11 44l-3 3" />
          </g>
          <path d="M20 61a13 13 0 0 1 0-26 18 18 0 0 1 34-3 14 14 0 1 1 4 29Z" fill="#edf0ff" />
        </svg>
        <text :x="widget.height" :y="widget.height * .55" :font-size="profile === 'large' ? 44 : 24" font-weight="600">70°F</text>
        <text :x="widget.height" :y="widget.height * .88" :font-size="profile === 'large' ? 16 : 8" fill="#c7aef7">Open-Meteo</text>
      </g>
      <template v-else-if="widget.kind === 'clock'">
        <text :x="widget.width / 2" :y="widget.height / 2" text-anchor="middle" dominant-baseline="middle"
          :font-size="profile === 'large' ? 64 : 18" font-weight="600"
          style="filter: drop-shadow(2px 2px 1px #000000aa)">{{ clock24Hour ? '18:00' : '12:00 PM' }}</text>
      </template>
      <g v-else-if="widget.kind === 'now_playing' && widget.size === 'big'">
        <defs><linearGradient id="gx-np-wash" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#8a3a52" /><stop offset=".45" stop-color="#5a2350" /><stop offset="1" stop-color="#22143f" /></linearGradient></defs>
        <rect x="0" y="0" :width="widget.width" :height="widget.height" rx="40" fill="url(#gx-np-wash)" :fill-opacity="(widget.opacity ?? 85) / 100" />
        <rect x="40" y="20" width="138" height="36" rx="18" fill="#000000" fill-opacity=".35" stroke="#ffffff" stroke-opacity=".12" />
        <path d="M61 47 V29 H69 V32 H63.6 V45" fill="#c7aef7" /><circle cx="61" cy="46" r="4.3" fill="#c7aef7" />
        <text x="82" y="44" font-size="18" font-weight="600" fill="#f5f2fc">StarPilot</text>
        <text :x="widget.width - 40" y="44" text-anchor="end" font-size="18" fill="#d6d2e0">Spotify</text>
        <text :x="widget.width / 2" y="92" text-anchor="middle" font-size="30" font-weight="600" fill="#f5f2fc">Midnight City<tspan font-weight="400" fill="#d6d2e0">  •  M83</tspan></text>
        <rect x="40" y="112" :width="widget.width - 80" height="10" rx="5" fill="#ffffff" fill-opacity=".18" />
        <rect x="40" y="112" :width="(widget.width - 80) * .38" height="10" rx="5" fill="#ffffff" />
        <text x="40" y="144" font-size="16" fill="#b8b2c8">1:32</text>
        <text :x="widget.width - 40" y="144" text-anchor="end" font-size="16" fill="#b8b2c8">4:03</text>
        <g :transform="'translate(' + (widget.width / 2 - 192) + ' 208)'" fill="none" stroke="#d6d2e0" stroke-width="3.5" stroke-linecap="round">
          <path d="M-16 -10 C0 -10 0 10 18 10 M-16 10 C0 10 0 -10 18 -10 M13 -16 L19 -10 L13 -4 M13 4 L19 10 L13 16" />
        </g>
        <g :transform="'translate(' + (widget.width / 2 - 96) + ' 208)'"><circle r="32" fill="#ffffff" fill-opacity=".14" /><path d="M9 -12 L9 12 L-9 0 Z M-14 -12 H-9 V12 H-14 Z" fill="#f5f2fc" /></g>
        <g :transform="'translate(' + widget.width / 2 + ' 208)'"><circle r="36" fill="#f5f2fc" /><path d="M-10 -13 H-3 V13 H-10 Z M3 -13 H10 V13 H3 Z" fill="#0f0d17" /></g>
        <g :transform="'translate(' + (widget.width / 2 + 96) + ' 208)'"><circle r="32" fill="#ffffff" fill-opacity=".14" /><path d="M-9 -12 L-9 12 L9 0 Z M9 -12 H14 V12 H9 Z" fill="#f5f2fc" /></g>
        <g :transform="'translate(' + (widget.width / 2 + 192) + ' 208)'" fill="none" stroke="#d6d2e0" stroke-width="4" stroke-linecap="round">
          <path d="M-14 -9 H12 M14 9 H-12 M-16 -11 V4 M16 11 V-4" /><path d="M10 -16 L19 -9 L10 -2 Z M-10 16 L-19 9 L-10 2 Z" fill="#d6d2e0" stroke="none" />
        </g>
      </g>
      <g v-else-if="widget.kind === 'now_playing'">
        <defs><linearGradient id="gx-np-wash-small" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#8a3a52" /><stop offset=".45" stop-color="#5a2350" /><stop offset="1" stop-color="#22143f" /></linearGradient></defs>
        <rect x="0" y="0" :width="widget.width" :height="widget.height" :rx="widget.height / 2" fill="url(#gx-np-wash-small)" :fill-opacity="(widget.opacity ?? 85) / 100" />
        <circle :cx="widget.height / 2" :cy="widget.height / 2" r="36" fill="#f5f2fc" />
        <rect :x="widget.height / 2 - 10" :y="widget.height / 2 - 13" width="7" height="26" rx="3" fill="#0f0d17" />
        <rect :x="widget.height / 2 + 3" :y="widget.height / 2 - 13" width="7" height="26" rx="3" fill="#0f0d17" />
        <text :x="widget.height + 4" y="42" font-size="26" font-weight="600" fill="#f5f2fc">Midnight City</text>
        <text :x="widget.height + 4" y="71" font-size="19" fill="#d6d2e0">M83</text>
        <g :transform="'translate(' + (widget.width - 42) + ' ' + widget.height / 2 + ') scale(1.3)'" fill="#c7aef7">
          <path d="M0 7 V-11 H8 V-7.8 H2.6 V7" /><circle cx="-3" cy="7" r="5" />
        </g>
      </g>
      <g v-else-if="widget.kind === 'network_signal' && !['horizontal', 'vertical'].includes(widget.size)" :transform="'scale(' + widget.width / 112 + ')'">
        <rect width="112" :height="(widget.bluetooth === false ? 102 : 140) + (widget.wifiName ? 22 : 0)" rx="24" fill="#0f0d17" :fill-opacity="235 / 255 * (widget.opacity ?? 85) / 100" />
        <text v-if="widget.wifiName" x="56" y="21" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">Home Wi-Fi</text>
        <g :transform="widget.wifiName ? 'translate(0 22)' : null">
          <g>
            <path d="M17.0 78.5A45 45 0 0 1 11.2 60.7" fill="none" stroke="#f5f2fc" stroke-width="7" />
            <path d="M95.0 78.5A45 45 0 0 0 100.8 60.7" fill="none" stroke="#a480f2" stroke-width="7" />
            <path d="M11.0 56.8A45 45 0 0 1 14.6 38.4" fill="none" stroke="#f5f2fc" stroke-width="7" />
            <path d="M101.0 56.8A45 45 0 0 0 97.4 38.4" fill="none" stroke="#a480f2" stroke-width="7" />
            <path d="M16.3 34.9A45 45 0 0 1 28.3 20.5" fill="none" stroke="#ffffff2b" stroke-width="7" />
            <path d="M95.7 34.9A45 45 0 0 0 83.7 20.5" fill="none" stroke="#a480f2" stroke-width="7" />
            <path d="M31.5 18.3A45 45 0 0 1 49.0 11.6" fill="none" stroke="#ffffff2b" stroke-width="7" />
            <path d="M80.5 18.3A45 45 0 0 0 63.0 11.6" fill="none" stroke="#a480f2" stroke-width="7" />
          </g>
          <g :transform="widget.bluetooth === false ? 'translate(0 8)' : null">
            <rect x="34.0" y="48" width="3" height="4" fill="#b8b2c8" />
            <rect x="38.5" y="44" width="3" height="8" fill="#b8b2c8" />
            <rect x="43.0" y="40" width="3" height="12" fill="#b8b2c8" />
            <rect x="47.5" y="36" width="3" height="16" fill="#b8b2c8" />
            <circle cx="69" cy="50" r="2" fill="#a480f2" />
            <path d="M64.2 45.7A6.5 6.5 0 0 1 73.8 45.7" fill="none" stroke="#a480f2" stroke-width="2.4" />
            <path d="M60.5 42.3A11.5 11.5 0 0 1 77.5 42.3" fill="none" stroke="#a480f2" stroke-width="2.4" />
          </g>
          <g v-if="widget.bluetooth !== false">
            <path d="M56 66V80M56 66L60.5 69.5L51.5 76M51.5 70L60.5 76.5L56 80" fill="none" stroke="#6eafff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            <text x="56" y="106" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">iPhone 15</text>
            <text x="56" y="126" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">AirPods</text>
          </g>
          <text v-else x="56" y="84" text-anchor="middle" font-size="14" font-weight="600" fill="#f5f2fc">Wi-Fi</text>
        </g>
      </g>
      <g v-else-if="widget.kind === 'network_signal' && widget.size === 'horizontal'" :transform="'scale(' + widget.width / 268 + ')'">
        <rect width="268" :height="112 + (widget.wifiName ? 22 : 0)" rx="28" fill="#0f0d17" :fill-opacity="235 / 255 * (widget.opacity ?? 85) / 100" />
        <text v-if="widget.wifiName" x="24" y="23" font-size="16" font-weight="600" fill="#f5f2fc">Home Wi-Fi</text>
        <g :transform="widget.wifiName ? 'translate(0 22)' : null">
          <g :transform="widget.bluetooth === false ? 'translate(0 11)' : null">
            <rect x="24" y="29" width="3" height="4" fill="#b8b2c8" />
            <rect x="28.5" y="25" width="3" height="8" fill="#b8b2c8" />
            <rect x="33" y="21" width="3" height="12" fill="#b8b2c8" />
            <rect x="37.5" y="17" width="3" height="16" fill="#b8b2c8" />
            <rect x="56" y="22" width="41" height="8" rx="4" fill="#f5f2fc" />
            <rect x="105" y="22" width="41" height="8" rx="4" fill="#f5f2fc" />
            <rect x="154" y="22" width="41" height="8" rx="4" fill="#ffffff2b" />
            <rect x="203" y="22" width="41" height="8" rx="4" fill="#ffffff2b" />
          </g>
          <g :transform="widget.bluetooth === false ? 'translate(0 19)' : null">
            <circle cx="33" cy="61" r="2" fill="#a480f2" />
            <path d="M28.17 56.65A6.5 6.5 0 0 1 37.83 56.65" fill="none" stroke="#a480f2" stroke-width="2.4" />
            <path d="M24.45 53.30A11.5 11.5 0 0 1 41.55 53.30" fill="none" stroke="#a480f2" stroke-width="2.4" />
            <rect x="56" y="52" width="41" height="8" rx="4" fill="#a480f2" />
            <rect x="105" y="52" width="41" height="8" rx="4" fill="#a480f2" />
            <rect x="154" y="52" width="41" height="8" rx="4" fill="#a480f2" />
            <rect x="203" y="52" width="41" height="8" rx="4" fill="#a480f2" />
          </g>
          <g v-if="widget.bluetooth !== false">
            <path d="M33 79V93M33 79L37.5 82.5L28.5 89M28.5 83L37.5 89.5L33 93" fill="none" stroke="#6eafff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            <text x="56" y="92" font-size="16" font-weight="600" fill="#f5f2fc">iPhone 15, AirPods</text>
          </g>
        </g>
      </g>
      <g v-else-if="widget.kind === 'network_signal' && widget.size === 'vertical'" :transform="'scale(' + widget.width / 112 + ')'">
        <rect width="112" :height="196 + (widget.wifiName ? 22 : 0)" rx="24" fill="#0f0d17" :fill-opacity="235 / 255 * (widget.opacity ?? 85) / 100" />
        <text v-if="widget.wifiName" x="56" y="21" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">Home Wi-Fi</text>
        <g :transform="widget.wifiName ? 'translate(0 22)' : null">
          <g :transform="widget.bluetooth === false ? 'translate(0 32)' : null">
            <circle cx="34" cy="85" r="8" fill="#f5f2fc" />
            <circle cx="34" cy="64" r="8" fill="#f5f2fc" />
            <circle cx="34" cy="43" r="8" fill="#ffffff2b" />
            <circle cx="34" cy="22" r="8" fill="#ffffff2b" />
            <rect x="25.75" y="114" width="3" height="4" fill="#b8b2c8" />
            <rect x="30.25" y="110" width="3" height="8" fill="#b8b2c8" />
            <rect x="34.75" y="106" width="3" height="12" fill="#b8b2c8" />
            <rect x="39.25" y="102" width="3" height="16" fill="#b8b2c8" />
            <circle cx="78" cy="85" r="8" fill="#a480f2" />
            <circle cx="78" cy="64" r="8" fill="#a480f2" />
            <circle cx="78" cy="43" r="8" fill="#a480f2" />
            <circle cx="78" cy="22" r="8" fill="#a480f2" />
            <circle cx="78" cy="116" r="2" fill="#a480f2" />
            <path d="M73.17 111.65A6.5 6.5 0 0 1 82.83 111.65" fill="none" stroke="#a480f2" stroke-width="2.4" />
            <path d="M69.45 108.30A11.5 11.5 0 0 1 86.55 108.30" fill="none" stroke="#a480f2" stroke-width="2.4" />
          </g>
          <g v-if="widget.bluetooth !== false">
            <line x1="14" y1="128" x2="98" y2="128" stroke="#ffffff2b" stroke-width="1.5" />
            <path d="M56 135V149M56 135L60.5 138.5L51.5 145M51.5 139L60.5 145.5L56 149" fill="none" stroke="#6eafff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            <text x="56" y="167" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">iPhone 15</text>
            <text x="56" y="186" text-anchor="middle" font-size="15" font-weight="600" fill="#f5f2fc">AirPods</text>
          </g>
        </g>
      </g>
      <g v-else-if="widget.kind === 'uniden_alerts'">
        <g :transform="'scale(' + (widget.scale ?? 100) / 100 + ')'">
        <rect x="1" y="1" width="458" height="74" rx="14" :stroke="palette.cardBorder || '#9d72ff'" stroke-width="2" :fill="palette.cardFill || '#10191f'" :fill-opacity="(100 - (widget.transparency ?? 8)) / 100" />
        <text x="24" y="51" font-size="36" font-weight="600" fill="#ff5b65">KA</text>
        <text x="97" y="48" font-size="28" font-weight="600" :fill="palette.text || '#ffffff'">35.500 GHz</text>
        <rect v-for="i in 8" :key="i" :x="283 + (i - 1) * 11" :y="53 - (8 + (i - 1) * 3)" width="8" :height="8 + (i - 1) * 3"
          :fill="i > 6 ? '#35434d' : unidenSignal(6, i - 1)" />
        <path d="M411 25 L426 51 L396 51 Z" fill="#ff5b65" />
        </g>
      </g>
      <g v-else-if="widget.kind === 'jetlink_status'">
        <rect x="0" y="0" :width="widget.width" :height="widget.height" :rx="widget.height / 2" fill="#0f0d17" :fill-opacity="(widget.opacity ?? 85) / 100 * .92" />
        <circle cx="40" cy="30" r="7.5" fill="#46c86e" />
        <text x="58" y="36" font-size="20" font-weight="700" letter-spacing="0.6" fill="#d6d2e0">BIG • JETLINK</text>
        <text :x="widget.width - 62" y="37" text-anchor="end" font-size="24" font-weight="700" fill="#f5f2fc">24.6</text>
        <text :x="widget.width - 32" y="37" text-anchor="end" font-size="18" fill="#d6d2e0">ms</text>
        <text x="32" y="75" font-size="28" font-weight="600" fill="#f5f2fc">Cinque v3</text>
      </g>
      <template v-else-if="widget.kind === 'speed_limit'">
        <text x="0" y="10" font-size="24" font-weight="500">LIMIT</text>
        <path v-if="pending(scene)" d="M90 12 V-8 M84 -2 L90 -8 L96 -2" fill="none" :stroke="palette.text || '#ffffff'" stroke-width="2" />
        <text x="0" y="66" font-size="58" font-weight="700">45<tspan dx="10" font-size="36" font-weight="500">+5</tspan></text>
      </template>
      <g v-else-if="widget.kind === 'torque_bar'" fill="none" stroke="white" stroke-linecap="round">
        <path :d="'M 12 ' + widget.height * .8 + ' Q ' + widget.width / 2 + ' ' + widget.height * .55 + ' ' + (widget.width - 12) + ' ' + widget.height * .8" :stroke-width="widget.height * .18" opacity=".3" />
        <path :d="'M ' + widget.width / 2 + ' ' + widget.height * .68 + ' Q ' + widget.width * .65 + ' ' + widget.height * .68 + ' ' + widget.width * .8 + ' ' + widget.height * .74" :stroke-width="widget.height * .18" opacity=".9" />
      </g>
      <g v-else-if="widget.kind === 'pip_camera'">
        <rect v-if="widget.width !== widget.height" x="0" y="0" :width="widget.width" :height="widget.height" :rx="Math.min(widget.width, widget.height) * .22" fill="#152c39" fill-opacity=".35" stroke="#5ee5ee" stroke-width="3" />
        <circle v-else :cx="widget.width / 2" :cy="widget.height / 2" :r="widget.width / 2 - 3" fill="#152c39" fill-opacity=".35" stroke="#5ee5ee" stroke-width="3" />
        <text :x="widget.width / 2" :y="widget.height / 2" text-anchor="middle" :font-size="widget.height / 10">{{ widget.label }}</text>
      </g>
      <g v-else-if="['nav_home', 'nav_work', 'bookmark'].includes(widget.kind)" :opacity="(widget.opacity ?? 100) / 100">
        <rect v-if="widget.background !== false" x="1" y="1" :width="widget.width - 2" :height="widget.height - 2" rx="17" fill="#0f0d17f5" stroke="#c7aef7" stroke-width="3" />
        <g v-if="widget.display === 'icons'" transform="translate(23 23) scale(2.6667)" fill="none" stroke="#c7aef7" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path v-if="widget.kind === 'nav_home'" d="M3 11 L12 3 L21 11 M5 9 V21 H10 V14 H14 V21 H19 V9" />
          <path v-else-if="widget.kind === 'bookmark'" d="M6 3 H18 V21 L12 16 L6 21 Z" />
          <path v-else d="M8 7 V4 H16 V7 M3 7 H21 V21 H3 Z M3 12 L10 15 H14 L21 12 M10 13 V17 H14 V13" />
        </g>
        <template v-else>
        <text :x="widget.width / 2" :y="widget.kind === 'bookmark' ? 48 : 43" text-anchor="middle" :font-size="widget.kind === 'bookmark' ? 34 : 25" :font-weight="widget.kind === 'bookmark' ? 600 : 400" fill="#c7aef7">{{ widget.kind === 'bookmark' ? widget.label : 'Navigate' }}</text>
        <text :x="widget.width / 2" :y="widget.kind === 'bookmark' ? 89 : 88" text-anchor="middle" :font-size="widget.kind === 'bookmark' ? 25 : 34" :font-weight="widget.kind === 'bookmark' ? 400 : 600" fill="#c7aef7">{{ widget.kind === 'bookmark' ? 'Save event' : widget.label }}</text>
        </template>
      </g>
      <g v-else-if="widget.kind === 'car_exit'" :opacity="(widget.opacity ?? 100) / 100">
        <rect v-if="widget.background !== false" x="1" y="1" :width="widget.width - 2" :height="widget.height - 2" rx="15" fill="#0f0d17a6" stroke="#c7aef7c8" stroke-width="3" />
        <g data-preview-icon="door-exit" fill="none" stroke="#c7aef7e6" stroke-width="5" stroke-linecap="round" stroke-linejoin="round">
          <path d="M54 20 H24 V76 H54" />
          <path d="M38 48 H78 M67 37 L78 48 L67 59" />
        </g>
      </g>
      <svg v-else-if="widget.kind === 'signal_prompt'" :width="widget.width" :height="widget.height" viewBox="0 0 480 240">
        <rect x="4" y="4" width="472" height="232" rx="24" fill="#1c1334" fill-opacity=".92" stroke="#c4aaff" stroke-width="2" :stroke-dasharray="widget.size === 'full' ? '10 8' : undefined" />
        <path d="M157 128 V101 Q157 58 200 58 H282" fill="none" stroke="#b296ff" stroke-width="36" /><path d="M344 58 L276 12 V104 Z" fill="#b296ff" />
        <text x="240" y="174" text-anchor="middle" font-size="38" font-weight="700" fill="white">TURN RIGHT - SIGNAL</text>
        <text x="240" y="216" text-anchor="middle" font-size="30" font-weight="700" fill="#c7aef7">{{ widget.size === 'full' ? 'Covers the whole screen' : 'in 250 ft' }}</text>
      </svg>
      <g v-else-if="widget.kind === 'nav_chip'">
        <circle :cx="widget.width / 2" :cy="widget.height / 2" :r="widget.width / 2 - 1" fill="#0c0a16c8" stroke="#c4aaff6e" stroke-width="1.5" />
        <path d="M36 52 V22 M24 33 L36 21 L48 33" fill="none" stroke="white" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" />
      </g>
      <g v-else-if="widget.kind === 'nav_card' && profile === 'compact'">
        <rect x="1" y="1" :width="widget.width - 2" :height="widget.height - 2" rx="20" fill="#0f0d17" stroke="#a07edcbe" stroke-width="2" />
        <path d="M42 78 V42 Q42 32 52 32 H78 M64 18 L78 32 L64 46" fill="none" stroke="white" stroke-width="7" stroke-linecap="round" stroke-linejoin="round" />
        <text x="104" y="46" font-size="28" font-weight="700" fill="white">500 ft</text>
        <text x="104" y="74" font-size="18" font-weight="600" fill="#ded6f4">Turn right onto Main St</text>
        <text x="18" y="118" font-size="16" fill="#ebe1ff">2.4 mi · 6 min</text>
        <text :x="widget.width - 18" y="118" text-anchor="end" font-size="16" fill="#ebe1ff">ETA 3:51 PM</text>
      </g>
      <svg v-else-if="widget.kind === 'nav_card'" :width="widget.width" :height="widget.height" viewBox="0 0 560 255">
        <rect x="1" y="1" :width="560 - 2" :height="253" rx="39" fill="#0f0d17f5" stroke="#a07edcbe" stroke-width="2" />
        <path transform="translate(506 26)" d="M0 4.2 L9.9 0 L20.1 4.2 L30 0 V25.8 L20.1 30 L9.9 25.8 L0 30 Z M9.9 0 V25.8 M20.1 4.2 V30" fill="none" stroke="#a07edce6" stroke-width="2.7" stroke-linejoin="round" />
        <text v-if="!googleRoutes" x="24" y="66" font-size="54" font-weight="700" fill="white">500 ft</text>
        <text v-if="!googleRoutes" x="24" y="100" font-size="30" font-weight="600" fill="#ded6f4">Turn right onto Las Vegas Blvd</text>
        <template v-if="!googleRoutes">
        <g v-for="(lane, i) in [['S', 0], ['S', 0], ['S', 0], ['R', 1], ['R', 1]]" :key="i" :transform="'translate(' + ((560 - 320) / 2 + i * 66) + ' 116)'">
          <rect width="56" height="44" rx="13" :fill="lane[1] ? '#4e3e80' : '#222030'" />
          <g transform="translate(28 22)" fill="none" :stroke="lane[1] ? '#ffffff' : '#70688a'" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round">
            <path v-if="lane[0] === 'S'" d="M0 13 V-12 M-8 -4 L0 -12 L8 -4" />
            <path v-else d="M-8 13 V0 Q-8 -7 -1 -7 H10 M4 -13 L10 -7 L4 -1" />
          </g>
        </g>
        </template>
        <template v-else>
          <g transform="translate(24 28)" fill="none" stroke="white" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 56 V28 Q12 18 22 18 H48 M34 4 L48 18 L34 32" /></g>
          <text x="104" y="66" font-size="54" font-weight="700" fill="white">500 ft</text>
          <text x="104" y="100" font-size="30" font-weight="600" fill="#ded6f4">Las Vegas Blvd</text>
          <text :x="560 - 24" y="150" text-anchor="end" font-size="27" font-weight="500" fill="#d6d2e2">2.4 mi | 6 min</text>
        </template>
        <rect x="24" y="171" :width="560 - 48 - 190" height="6" rx="3" fill="#a07edc3c" />
        <rect x="24" y="171" :width="(560 - 48 - 190) * .35" height="6" rx="3" fill="#b296ff" />
        <text :x="560 - 24" y="182" text-anchor="end" font-size="22" font-weight="600" fill="#ebe1ff">ETA 3:51 PM</text>
      </svg>
      <g v-else-if="widget.kind === 'nav_map'">
        <defs>
          <radialGradient id="gx-nav-map-fade" cx=".5" cy=".55" r=".75"><stop offset=".55" stop-color="white" /><stop offset="1" stop-color="white" stop-opacity="0" /></radialGradient>
          <mask id="gx-nav-map-mask"><rect :width="widget.width" :height="widget.height" :rx="Math.min(widget.width, widget.height) * .08" fill="url(#gx-nav-map-fade)" /></mask>
        </defs>
        <g mask="url(#gx-nav-map-mask)" :transform="'scale(' + widget.width / 600 + ' ' + widget.height / 450 + ')'" fill="none" stroke-linecap="round" stroke-linejoin="round">
          <g :opacity="(widget.opacity ?? 50) / 100">
          <template v-if="googleMap">
            <rect width="600" height="450" fill="#e8eaed" />
            <path d="M440 -20 L640 -20 L640 200 Q540 170 440 -20 Z" fill="#aadaff" />
            <path d="M-20 120 Q200 150 640 90 M90 -20 L130 480 M430 -20 Q400 200 470 480 M-20 330 L640 360 M260 -20 L250 480" stroke="#ffffff" stroke-width="12" vector-effect="non-scaling-stroke" />
            <path d="M-20 120 Q200 150 640 90" stroke="#34a853" stroke-width="5" vector-effect="non-scaling-stroke" />
            <path d="M-20 330 L640 360" stroke="#ea4335" stroke-width="5" vector-effect="non-scaling-stroke" />
            <path d="M260 -20 L250 480" stroke="#fbbc04" stroke-width="5" vector-effect="non-scaling-stroke" />
          </template>
          <template v-else>
          <rect width="600" height="450" fill="#0b0f16" opacity=".45" />
          <g stroke="#000000a8" vector-effect="non-scaling-stroke">
            <path d="M-20 120 Q200 150 640 90 M90 -20 L130 480 M430 -20 Q400 200 470 480 M-20 330 L640 360 M260 -20 L250 480" stroke-width="11" vector-effect="non-scaling-stroke" />
          </g>
          <path d="M-20 120 Q200 150 640 90 M-20 330 L640 360" stroke="#ebf0f5" stroke-width="6" vector-effect="non-scaling-stroke" />
          <path d="M90 -20 L130 480 M430 -20 Q400 200 470 480" stroke="#bec8d2" stroke-width="4" vector-effect="non-scaling-stroke" />
          <path d="M260 -20 L250 480" stroke="#ffc45c" stroke-width="8" vector-effect="non-scaling-stroke" />
          </template>
          </g>
          <path d="M300 330 Q258 300 254 250 L262 -20" stroke="#8f6bff55" stroke-width="20" vector-effect="non-scaling-stroke" />
          <path d="M300 330 Q258 300 254 250 L262 -20" stroke="#a98bff" stroke-width="9" vector-effect="non-scaling-stroke" />
        </g>
        <g :transform="'translate(' + widget.width / 2 + ' ' + widget.height * .7 + ')'">
          <circle r="22" fill="#8f6bff40" /><path d="M0 -17 L13 13 L0 6 L-13 13 Z" fill="white" stroke="#6e4fe0" stroke-width="3" stroke-linejoin="round" />
        </g>
        <g :transform="'translate(' + widget.width / 2 + ' ' + (widget.height * .68 + 38) + ')'">
          <rect :x="-roadNameSize * 4.4" y="0" :width="roadNameSize * 8.8" :height="roadNameSize * 1.55" :rx="roadNameSize * .78" fill="#080c14be" />
          <text x="0" :y="roadNameSize * 1.12" text-anchor="middle" :font-size="roadNameSize" fill="#eceef6">Desert Inn Road</text>
        </g>
        <text v-if="googleMap" x="16" :y="widget.height - 12" :font-size="Math.max(14, Math.min(widget.width, widget.height) * .04)" font-weight="600" fill="#f0f2fa">Google Maps</text>
      </g>
      <template v-else>
        <rect :width="widget.width" :height="widget.height" :fill="palette.cardFill" :stroke="palette.cardBorder" />
        <text :x="widget.width / 2" :y="widget.height / 2" text-anchor="middle" :font-size="Math.min(32, widget.width / 10)">{{ widget.label }}</text>
      </template>
      </g>
    </g>`,
}

export const OnroadLayoutPage = {
  components: { WikiHelp, GxCollapse, GxState, LayoutWidgetPreview, GalaxySelect, GxNotice, GxDialog, GalaxySettingRow },
  props: {
    projection: { type: Boolean, default: false }, mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    initialPanel: { type: String, default: "widgets" }
  },
  emits: ["close", "target"],
  setup(props) {
    const state = reactive({
      status: "idle", data: null, draft: null, needsReload: false, error: "", notice: "",
      profile: "large", scene: "general", selected: null, layerDrag: null, drag: null, discard: null, leavePresentation: null, removeConfirm: null, pipUnlocked: {}, pipUnlockConfirm: null, colorError: "", placementError: "", fileError: "", fileWarning: "",
      inspectorPanel: ["widgets", "edit", "road", "display"].includes(props.initialPanel) && !props.projection ? props.initialPanel : "widgets", showFavoriteZones: false, showEditingAids: loadAidsPreference(),
      aboutOpen: false, tipsOpen: false, moreOpen: false, widgetsHelpOpen: false, stuck: { leaveBar: false, pinned: false, sections: false }, shrunk: false, touchArmed: null, openColor: null, art: { status: "idle", error: "", denied: false, url: null, sprites: null }, backdrop: { status: "idle", error: "", denied: false, url: null },
      hiddenPreviewWidgets: loadPreviewVisibility(props.projection), sceneHiddenPreviewWidgets: {}, snapEnabled: loadSnapPreference(), snapGuides: [], history: { undo: [], redo: [], group: null }
    })
    let deferred = null
    const apply = (update) => {
      if (state.drag || state.layerDrag) { deferred = { ...deferred, ...update }; return }
      if (deferred) {
        update = { ...deferred, ...update }
        deferred = null
        if (state.draft && state.data && JSON.stringify(state.draft) !== JSON.stringify(state.data.document)) {
          update = { ...update }
          delete update.draft
          if (update.data && update.data.revision !== state.data.revision) {
            update.needsReload = true
            update.error = "Saved values changed while editing. Your edits are kept here. Reload before saving again."
          }
        }
      }

      if (update.data && state.data && !Object.hasOwn(update, "draft") && JSON.stringify(update.data.document) !== JSON.stringify(state.data.document)) {
        if (JSON.stringify(state.draft) !== JSON.stringify(state.data.document)) {
          update.needsReload = true
          update.error = "Saved values changed while editing. Your edits are kept here. Reload saved to review them."
        } else update.draft = clone(update.data.document)
      }
      if (state.needsReload && update.data && !Object.hasOwn(update, "draft")) {
        update.needsReload = true
        update.error = state.error
      }
      if (update.data) {
        if (!state.data && update.data.activeProfile) state.profile = update.data.activeProfile
        if (!update.data.metadata.profiles[state.profile]) state.profile = Object.keys(update.data.metadata.profiles)[0]
        if ((!state.data || state.selected != null) && (!Object.hasOwn(update.data.metadata.profiles[state.profile].widgets, state.selected) ||
            update.data.metadata.profiles[state.profile].widgets[state.selected]?.hidden === true))
          state.selected = Object.keys(update.data.metadata.profiles[state.profile].widgets)[0] || null
        state.colorError = ""
        state.placementError = ""
        state.fileError = state.fileWarning = ""
      }
      const draftChanged = Object.hasOwn(update, "draft") && JSON.stringify(state.draft) !== JSON.stringify(update.draft)
      for (const [key, value] of Object.entries(update)) {
        if (JSON.stringify(state[key]) !== JSON.stringify(value)) state[key] = value
      }
      if (draftChanged || ["Colors and both layouts saved.", "StarPort layout saved."].some(saved => update.notice?.startsWith(saved))) state.history = { undo: [], redo: [], group: null }
    }
    const feed = new OnroadLayoutFeed({ projection: props.projection, unauthorized: props.unauthorized, publish: apply })
    watch(() => !!state.drag || !!state.layerDrag, (dragging) => { if (!dragging && deferred) apply({}) }, { flush: "sync" })
    const queue = new PreviewQueue()
    const backdropFeed = new LayoutPreviewFeed({ backdrop: true, unauthorized: props.unauthorized, queue,
      publish: update => Object.assign(state.backdrop, update) })
    const artFeed = new LayoutPreviewFeed({ art: true, unauthorized: props.unauthorized, queue,
      publish: update => Object.assign(state.art, update) })
    const widgetArtDraft = () => {
      if (!state.draft || props.projection) return state.draft
      const { borderWidth, ...document } = state.draft
      return document
    }
    watch(() => [state.draft && JSON.stringify(widgetArtDraft()), state.profile, state.scene, !!state.drag,
                 !!state.layerDrag, state.data?.revision, state.data?.editable], () => {
      if (props.mode !== "local" || !state.data?.editable || !state.draft) {
        artFeed.stop()
        return
      }
      if (!artFeed.active) artFeed.start()
      const document = props.projection ? projectionPayload({document: state.draft}, state.data.metadata).document : previewDocument(widgetArtDraft())
      artFeed.update(document, props.projection ? "projection" : state.profile, state.scene, !!state.drag || !!state.layerDrag)
    }, {flush: "sync"})
    // The real screen behind the arrangement: status border, road, alerts and sidebar, without the movable widgets.
    watch(() => [state.draft && JSON.stringify(backdropKey(state.draft)), state.profile, state.scene,
                 state.data?.revision, state.data?.editable], () => {
      if (props.mode !== "local" || !state.data?.editable || !state.draft) {
        backdropFeed.stop()
        return
      }
      if (!backdropFeed.active) backdropFeed.start()
      const document = props.projection ? projectionPayload({document: state.draft}, state.data.metadata).document : previewDocument(state.draft)
      backdropFeed.update(document, props.projection ? "projection" : state.profile, state.scene, false, backdropKey(state.draft))
    }, {flush: "sync"})
    watch(() => props.mode, (mode) => {
      if (mode !== "local") { backdropFeed.stop(); artFeed.stop() }
    })
    // Coming back to Widgets returns to where the list was left.
    let widgetsScroll = null
    watch(() => state.inspectorPanel, (panel, previous) => {
      if (typeof window === "undefined") return
      if (previous === "widgets") widgetsScroll = window.scrollY
      if (panel === "widgets" && widgetsScroll != null) {
        const y = widgetsScroll
        nextTick(() => window.scrollTo(0, y))
      }
    }, { flush: "sync" })
    return { state, feed, backdropFeed, artFeed, scenes: PREVIEW_SCENES, projectionWordmark: PROJECTION_WORDMARK, speedDisplayChoices: SPEED_DISPLAY_CHOICES }
  },
  computed: {
    busy() { return ["loading", "saving"].includes(this.state.status) },
    editAvailable() { return !!this.state.data?.editable && !this.state.error && !this.state.needsReload && !this.state.discard },
    editable() { return this.editAvailable && !this.busy },
    dirty() { return !!this.state.draft && JSON.stringify(this.state.draft) !== JSON.stringify(this.state.data.document) },
    stockChanged() { return !!this.state.draft && JSON.stringify(this.state.draft) !== JSON.stringify(this.state.data.defaults) },
    canUndo() { return this.state.history.undo.length > 0 },
    canRedo() { return this.state.history.redo.length > 0 },
    speedDisplay() { return speedDisplay(this.state.draft) },
    pendingLeave() { return typeof this.state.discard === "function" || ["back", "device", "projection"].includes(this.state.discard) },
    inlineLeavePrompt() { return (this.pendingLeave || this.state.discard === "reload") && this.state.leavePresentation !== "modal" },
    modalLeavePrompt() { return this.pendingLeave && this.state.leavePresentation === "modal" },
    saveAvailable() { return !!this.state.data?.editable && !this.state.error && !this.state.needsReload && this.dirty && !this.state.drag && !this.state.layerDrag },
    canSavePending() { return this.saveAvailable && !this.busy },
    profile() {
      const raw = this.state.data?.metadata.profiles[this.state.profile]
      const profile = this.projection ? raw : stackProfile(raw, this.state.profile === 'compact')
      const cruise = profile?.widgets?.cruise_limits
      // Speed-limit sources draw inside the cruise card or as a small card under it, so its box grows to match.
      if (!cruise?.sourcesExtent || this.state.draft?.speedSources !== true) return withSpeedDisplay(profile, this.state.draft)
      const grow = this.state.draft.speedSourcesCard === true ? cruise.sourcesExtent.card : cruise.sourcesExtent.inline
      const sizes = cruise.sizes && Object.fromEntries(Object.entries(cruise.sizes).map(([key, [w, h]]) => [key, [w, h + grow]]))
      return withSpeedDisplay({
        ...profile,
        widgets: { ...profile.widgets, cruise_limits: { ...cruise, height: cruise.height + grow, ...(sizes ? { sizes } : {}) } }
      }, this.state.draft)
    },
    // Only the scenes that look different on this screen.
    availableScenes() {
      const screen = this.projection ? "projection" : this.state.profile
      return this.scenes.filter(scene => !scene.hiddenOn?.includes(screen))
    },
    sceneGroups() {
      return [["Edit everything", scene => scene.id === "general"], ["Preview driving scenario", scene => scene.id !== "general" && !/^(cem|slc)_/.test(scene.id)],
        ["Preview Automatic End to End scenario", scene => scene.id.startsWith("cem_")], ["Preview speed limit scenario", scene => scene.id.startsWith("slc_")]].map(([label, test]) => ({ label, scenes: this.availableScenes.filter(test) }))
    },
    layoutName() { return this.projection ? "StarPort layout" : this.state.profile === "compact" ? "Small layout" : "Big layout" },
    sceneBorder() { return previewScene(this.state.scene).border },
    fallbackBorderStops() {
      if (this.projection) return null
      return { '#167f40': ['#D7FF60', '#65D527', '#07863C', '#0A3F25'], '#0abab5': ['#77FFF0', '#00CFD7', '#007FA4', '#07364D'],
        '#da6f25': ['#FFDA65', '#FF9718', '#F34B0D', '#B92B0C'], '#ff69b4': ['#FFACDA', '#F16BB3', '#B84088', '#832667'] }[this.sceneBorder]
    },
    borderWidth() { return this.projection ? this.state.data?.colors?.borderWidth ?? 100 : this.state.draft?.borderWidth ?? (this.state.profile === "compact" ? 80 : 100) },
    borderStroke() { return Math.round((this.state.profile === "compact" ? 7 : 30) * this.borderWidth / 100) },
    borderInset() { return this.borderStroke / 2 },
    borderFrame() {
      const compact = this.state.profile === "compact"
      const width = compact ? this.profile.width : this.roadBounds.width + 60
      const height = this.profile.height
      const radius = compact ? 36.53333333333333 : (height - 2 * this.borderStroke) * .06 + this.borderStroke
      return {width, height, radius}
    },
    expandedRoad() { return !this.projection && this.state.profile === "large" && this.displayValue("DeveloperSidebar") !== "On" },
    roadBounds() { return this.expandedRoad ? { ...this.profile.bounds, width: this.profile.bounds.width + 300 } : this.profile.bounds },
    favoriteZones() {
      const zones = this.profile?.inputZones || []
      if (this.state.profile !== "large" || this.projection) return zones
      const height = 180 * Math.max(.35, Math.min(this.roadBounds.width / 2160, this.roadBounds.height / 1080))
      return zones.map(zone => ({ ...zone, y: this.roadBounds.y + this.roadBounds.height - height, height }))
    },
    quickSelectShelves() {
      if (this.projection || this.state.profile !== 'large') return []
      return (this.profile?.quickSelectShelves || []).map(zone => ({ ...zone,
        conflicts: ['current_speed', 'cruise_limits'].filter(id => {
          const widget = this.widgets.find(widget => widget.id === id)
          const at = this.layout?.[id]
          if (!widget || !at?.enabled) return false
          const [width, height] = widgetSize(widget, at)
          const x = this.previewX(id)
          return x < zone.x + zone.width && zone.x < x + width && at.y < zone.y + zone.height && zone.y < at.y + height
        }) }))
    },
    quickSelectBlocked() { return this.quickSelectShelves.length === 2 && this.quickSelectShelves.every(zone => zone.conflicts.length) },
    // Widgets reach the whole screen only while the developer sidebar is hidden; otherwise the road beside it.
    limitProfile() {
      if (this.projection || !this.profile) return this.profile
      const widgets = Object.fromEntries(Object.entries(this.profile.widgets).map(([id, widget]) => {
        if (!widget.expandable) return [id, widget]
        if (this.expandedRoad) {
          if (id === 'current_speed' && !this.state.draft?.centerSpeedDisplay)
            return [id, { ...widget, bounds: { ...widget.bounds, x: this.profile.bounds.x } }]
          return [id, widget]
        }
        const { bounds, ...narrow } = widget
        return [id, narrow]
      }))
      const speedPair = this.state.profile === 'large' && this.profile.widgets.cruise_limits?.scale ? {
        right: this.roadBounds.x + this.roadBounds.width,
        current_speed: this.previewShift('current_speed'),
        cruise_limits: this.previewShift('cruise_limits')
      } : null
      return { ...this.profile, widgets, speedPair }
    },
    artLoading() {
      return this.mode === 'local' && !!this.state.data?.editable && !this.layers.art.url &&
        ['idle', 'updating'].includes(this.state.art.status)
    },
    // Widget art and the backdrop always come from the same scene, so a half-switched pair never overlaps.
    layers() {
      const { art, backdrop } = this.state, profile = this.projection ? "projection" : this.state.profile
      if (!art.url || !backdrop.url || art.profile !== profile || backdrop.profile !== profile || art.scene === backdrop.scene) return { art, backdrop }
      const cached = (feed, scene) => feed.artCache.get(profile + "\n" + scene)
      const sheet = cached(this.artFeed, backdrop.scene)
      if (sheet) return { art: { ...art, url: sheet.url, sprites: sheet.sprites, scene: sheet.scene }, backdrop }
      const screen = cached(this.backdropFeed, art.scene)
      if (screen) return { art, backdrop: { ...backdrop, url: screen.url, scene: screen.scene } }
      return { art: { ...art, url: null, sprites: null }, backdrop }
    },
    previewDenied() { return [this.state.art, this.state.backdrop].some(feed => feed.status === 'unavailable' && feed.denied) },
    // The last screen for this profile stays up while the next scene renders, instead of flashing the sketch.
    nativeBackdropReady() { return !!this.layers.backdrop.url && this.layers.backdrop.profile === (this.projection ? "projection" : this.state.profile) },
    layout() {
      const raw = this.state.draft?.layouts[this.state.profile]
      return raw?.[STACK] && !this.projection ? stackLayout(raw, this.state.profile === 'compact') : raw
    },
    projectionHasPipWidget() {
      return ["pip_left", "pip_right"].some(id => this.state.draft?.layouts?.large?.[id]?.enabled === true)
    },
    widgets() { return Object.entries(this.profile?.widgets || {})
      .filter(([id, widget]) => widget.hidden !== true && (widget.available !== false || this.layout?.[id]?.enabled))
      .map(([id, widget]) => ({ id, ...widget })) },
    layerWidgets() {
      return orderedWidgetIds(this.state.draft, this.state.data.metadata, this.state.profile)
        .slice().reverse().map(id => this.widgets.find(widget => widget.id === id)).filter(widget => widget && this.layout[widget.id].enabled)
    },
    cameraIds() { return CAMERA_IDS.filter(id => Object.hasOwn(this.profile?.widgets || {}, id)) },
    // Cameras directly below the frontmost controls.
    camerasOnTop() {
      const order = orderedWidgetIds(this.state.draft, this.state.data.metadata, this.state.profile)
        .filter(id => !this.profile.widgets[id]?.frontmost)
      const top = []
      for (let index = order.length - 1; index >= 0 && this.cameraIds.includes(order[index]); index--) top.push(order[index])
      return top
    },
    lockedCameraIds() { return this.camerasOnTop.filter(id => !this.state.pipUnlocked[id]) },
    listWidgets() { return this.state.layerDrag ? this.state.layerDrag.rows.map(id => this.widgets.find(widget => widget.id === id)) : this.layerWidgets },
    selectionBox() {
      if (!this.state.layerDrag) return null
      const widget = this.renderWidgets.find(widget => widget.id === this.state.selected)
      if (!widget) return null
      return {
        ...widget.outline, x: this.previewX(this.state.selected) + widget.outline.x, y: this.selectedPosition.y + widget.outline.y
      }
    },
    // On touch, a magnified copy of the area around the dragged widget sits clear of the finger.
    loupe() {
      const drag = this.state.drag
      if (!drag?.touch || !drag.moved || drag.resize || (drag.fromTray && !drag.inside) || drag.clientX == null || !this.$refs.preview) return null
      const rect = this.$refs.preview.getBoundingClientRect(), viewWidth = window.innerWidth, viewHeight = window.innerHeight
      if (!rect.width) return null
      const gap = 48, edge = 8, x = drag.clientX, y = drag.clientY
      let width = Math.round(Math.max(150, Math.min(240, viewWidth / 2 - 8))), height = Math.round(width * .62)
      let left = Math.max(edge, Math.min(viewWidth - width - edge, x - width / 2)), top = y - gap - height
      if (top < edge) {
        // No room above: sit beside the finger on the roomier side, narrower if needed, before falling back to below.
        const right = x < viewWidth / 2, beside = Math.min(width, Math.floor((right ? viewWidth - x : x) - 24 - edge))
        if (beside >= 140) {
          width = beside
          height = Math.round(width * .62)
          left = right ? x + 24 : x - 24 - width
          top = Math.max(edge, Math.min(viewHeight - height - edge, y - height / 2))
        } else top = Math.min(viewHeight - height - edge, y + gap)
      }
      const [widgetWidth, widgetHeight] = widgetSize(this.profile.widgets[drag.id], this.layout[drag.id])
      const span = Math.max(width / (rect.width / this.profile.width * 2), widgetWidth * 1.5, widgetHeight * 1.5 * width / height)
      const spanY = span * height / width
      const centerX = this.previewX(drag.id) + widgetWidth / 2, centerY = this.layout[drag.id].y + widgetHeight / 2
      return {
        viewBox: [centerX - span / 2, centerY - spanY / 2, span, spanY].map(value => Math.round(value * 10) / 10).join(" "),
        style: { left: Math.round(left) + "px", top: Math.round(top) + "px", width: width + "px", height: height + "px" }
      }
    },
    activeWidgets() { return this.widgets.filter(({ id }) => this.layout[id].enabled) },
    renderWidgets() {
      const items = this.layerWidgets.filter(item => !this.previewHidden(item.id)).reverse()
      // General shows both camera placeholders simultaneously, covering the entire default dock.
      // Lift the stack for editing without changing the saved camera layer priority.
      if (this.state.scene === 'general' || this.state.drag?.id === STACK || this.state.selected === STACK) {
        const index = items.findIndex(item => item.stack)
        if (index >= 0) items.push(...items.splice(index, 1))
      }
      const prompt = items.findIndex(item => item.kind === 'signal_prompt')
      if (prompt >= 0 && this.layout[items[prompt].id].size === 'full' && this.state.selected !== items[prompt].id) items.unshift(...items.splice(prompt, 1))
      return items.map((item) => {
        const below = item.visualInsetTop && this.layout[item.id].y < item.visualInsetTop
        const widget = {
          ...item, visualInsetTop: below ? 0 : item.visualInsetTop || 0,
          visualInsetBottom: below ? item.visualInsetTop : 0, visualHeaderY: below ? item.height + 8 : -(item.visualInsetTop || 0)
        }
        const [width, height] = widgetSize(widget, this.layout[widget.id])
        if (widget.stack) return { ...widget, outline: { x: 0, y: 0, width, height } }
        if (item.speedRects) {
          widget.speedLayouts = item.speedRects[this.state.draft.centerSpeedDisplay ? "centered" : "left"]
          widget.speedRect = speedDisplayRect(item, this.state.draft)
          widget.scale = this.layout[item.id].scale
        }
        const sprite = previewSprite(widget, this.layers?.art?.sprites?.sprites?.[item.id])
        const ink = sprite?.ink
        const outline = Array.isArray(ink) && ink.length === 4 && ink.every(Number.isInteger) &&
          ink[0] >= 0 && ink[1] >= 0 && ink[2] > 0 && ink[3] > 0 && ink[0] + ink[2] <= sprite.width && ink[1] + ink[3] <= sprite.height
          ? { x: (sprite.offsetX || 0) + ink[0] - 2, y: (sprite.offsetY || 0) + ink[1] - 2, width: ink[2] + 4, height: ink[3] + 4 }
          : { x: 0, y: -widget.visualInsetTop, width, height: height + widget.visualInsetTop + widget.visualInsetBottom }
        return {
          ...widget, width, height, outline,
          hitBands: item.speedRects && sprite?.visible ? [outline] : sprite?.horizon && sprite.visible ? (sprite.hitBands || [[0, sprite.width]]).map(([x, width]) =>
            ({ x: sprite.offsetX + x, y: sprite.offsetY, width, height: sprite.height })) : null, ...(widget.iconSize ? { display: this.layout[widget.id].display } : {}),
          ...(widget.kind === "uniden_alerts" ? { transparency: this.layout[widget.id].transparency, scale: this.layout[widget.id].scale } : {}),
          ...(widget.opacity ? { opacity: this.layout[widget.id].opacity } : {}),
          ...(widget.backgroundToggle ? { background: this.layout[widget.id].background } : {}),
          ...(widget.collapseToggle ? { collapse: this.layout[widget.id].collapse } : {}),
          ...(widget.bluetoothToggle ? { bluetooth: this.layout[widget.id].bluetooth } : {}),
          ...(widget.wifiNameHeight ? { wifiName: this.layout[widget.id].wifiName } : {}),
          ...(widget.sizes ? { size: this.layout[widget.id].size } : {}),
          ...(widget.scale ? { scale: this.layout[widget.id].scale } : {})
        }
      })
    },
    inactiveWidgets() { return this.widgets.filter(({ id, available }) => available !== false &&
      (!this.layout[id].enabled || (this.state.drag?.fromTray && this.state.drag.id === id))) },
    layoutScreen() { return this.projection ? "projection" : this.state.profile },
    availableProfiles() { return this.state.data?.supportedProfiles || (this.state.data?.activeProfile ? [this.state.data.activeProfile] : []) },
    selectedWidget() { return this.profile?.widgets[this.state.selected] },
    roadCardWarning() {
      if (this.selectedWidget?.kind !== "zerog_card" || !this.selectedPosition?.enabled) return ""
      const { selected, profile } = this.state
      const left = this.previewX(selected), top = this.selectedPosition.y
      const [width, height] = this.selectedSize
      const overlaps = Object.entries(this.profile.widgets).filter(([id, widget]) => {
        if (id === selected || !this.layout[id].enabled || ["phone_notification", "signal_prompt"].includes(id) || (profile === "compact" && id === "pip_left")) return false
        const [w, h] = widgetSize(widget, this.layout[id])
        const x = this.previewX(id), y = this.layout[id].y
        return left < x + w && x < left + width && top < y + h && y < top + height
      })
      const blocked = overlaps.find(([id, widget]) => widget.kind !== "zerog_card" && !["nav_card", "nav_chip"].includes(id))
      if (blocked) return "Move this card clear of " + blocked[1].label + " to see it on the road."
      if (overlaps.some(([, widget]) => widget.kind === "zerog_card")) return "These cards overlap. Only the top card will show."
      return overlaps.length ? "This card will hide during navigation." : ""
    },
    canRotateWheel() {
      return wheelRotationAvailable(this.selectedWidget, this.state.profile,
        this.projection || this.state.data?.metadata?.projection === true)
    },
    sizeChoice() {
      const kind = this.selectedWidget?.kind
      if (kind === 'signal_prompt') return { label: 'Size', options: Object.keys(this.selectedWidget.sizes) }
      if (kind === 'network_signal') return { label: 'Style', options: Object.keys(this.selectedWidget.sizes) }
      return { label: 'Size', options: ['big', 'small'] }
    },
    selectedPosition() { return this.layout?.[this.state.selected] },
    selectedSize() { return this.selectedWidget ? widgetSize(this.selectedWidget, this.selectedPosition) : [0, 0] },
    // A finger covers the preview chip, so touch drags show the alignment in the sticky save bar.
    snapInBar() { return !!(this.state.drag?.touch && this.state.snapGuides.length) },
    snapSummary() {
      const guides = this.state.snapGuides, centered = new Set(guides.filter(guide => guide.kind === "center").map(guide => guide.axis))
      if (centered.size === 2) return "Centered on the screen"
      // A centered axis is described once; the other axis still says what it lines up with.
      const labels = [...new Set(guides.filter(guide => !centered.has(guide.axis)).map(guide => guide.label))]
      const others = labels.filter(label => label !== "the edge").slice(0, 2)
      const text = [centered.has("x") ? "centered across" : centered.has("y") ? "centered top to bottom" : "",
        labels.includes("the edge") ? "at the edge" : "", others.length ? "lined up with " + others.join(" and ") : ""].filter(Boolean).join(", ")
      return text && text[0].toUpperCase() + text.slice(1)
    },
    selectedColors() { return this.selectedWidget ? this.widgetColors(this.state.selected) : {} },
    colorFields() {
      return (this.state.data?.metadata.paletteFields || []).filter((field) =>
        Object.hasOwn(this.selectedWidget?.colors || {}, field.id))
    },
    roadStyle() { return this.state.draft?.roadColors[this.state.profile] || {} },
    roadMode() { const mode = this.roadStyle.pathMode || 'acceleration'; return mode === 'default' ? 'acceleration' : mode },
    roadColors() { return { ...Object.fromEntries((this.state.data?.metadata.roadColorFields || []).map(field => [field.id, field.default])), ...this.roadStyle } },
    roadGradient() {
      if (this.roadMode === 'rainbow') return Array.from({ length: 12 }, (_, i) => ({
        offset: i / 11,
        color: 'hsl(' + i / 11 * 120 + ',100%,50%)', alpha: .5 - .4 * i / 11
      }))
      if (this.roadMode === 'color') return [1, .55, .10].map((factor, i) => ({
        offset: 1 - i / 2,
        color: this.roadColors.path.slice(0, 7), alpha: Math.floor(this.alpha(this.roadColors.path) * factor) / 255
      }))
      return [{ offset: 0, color: '#72ff5c', alpha: 0 }, { offset: .5, color: '#72ff5c', alpha: 89 / 255 },
      { offset: 1, color: '#0df87a', alpha: 102 / 255 }]
    },
    limits() { return this.selectedWidget ? placementLimits(this.limitProfile, this.state.selected, this.layout) : null },
    leadRows() { return ["HideLeadMarker", "LeadInfo"].map(key => this.displayRow(key)).filter(Boolean) },
    leadColor() { return this.roadStyle.leadMarker || "#FFFFFFFF" },
    leadPreviewLabel() {
      return this.displayValue("HideLeadMarker") === "On" ?
        ({ Distance: "82 ft", Speed: "42 mph", "Relative speed": "+4 mph" }[this.displayValue("LeadInfo")] || "") : ""
    },
    displayGroups() {
      const groups = []
      for (const row of this.state.data?.display || []) {
        if (row.group === "widget" || ["HideLeadMarker", "LeadInfo"].includes(row.key)) continue
        const group = groups.find(item => item.name === row.group) || groups[groups.push({ name: row.group, rows: [] }) - 1]
        group.rows.push(row)
      }
      return groups
    },
    stockConfidence() { return this.displayValue("StockConfidenceBallWidget") === "Off" },
  },
  mounted() {
    if (this.mode === "local") { this.feed.start(); loadNavLook() }
    this._stopUnloadGuard = guardUnload(() => this.dirty || this.state.status === "saving")
    // Double-tap zoom stays off across the whole page, app bar included, while a maker page is open.
    if (makerPagesOpen++ === 0) document.documentElement.classList.add("gx-maker-open")
    this.observePinned()
    this._onOutsideClick = (event) => {
      const target = event.target
      if (event.composedPath().includes(this.$el) || !target?.closest ||
          target.closest(".gx-select-menu, [role='listbox'], [role='dialog'], dialog, .gx-dialog")) return
      this.deselectWidget()
    }
    document.addEventListener("click", this._onOutsideClick)
  },
  updated() { this.observePinned() },
  beforeUnmount() { this.cancelDrag(); this.feed.stop(); this.backdropFeed.stop(); this.artFeed.stop(); this._stopUnloadGuard(); this._pinObserver?.disconnect(); this.unwatchRelease(); this._closeFloating?.()
    if (--makerPagesOpen === 0) document.documentElement.classList.remove("gx-maker-open")
    if (this._onPinScroll) window.removeEventListener("scroll", this._onPinScroll, { capture: true })
    this._touchHost?.removeEventListener("touchmove", this._touchGuard)
    if (this._onOutsideClick) document.removeEventListener("click", this._onOutsideClick)
  },
  methods: {
    previewShift(id) {
      if (id === 'current_speed' && !this.state.draft?.centerSpeedDisplay) return 0
      return this.expandedRoad ? (this.profile.widgets[id]?.anchorShift || 0) * 300 : 0
    },
    // A position saved for the wider screen is shown pulled inside the road that is showing, as the device does.
    previewX(id) {
      const x = this.layout[id].x + this.previewShift(id), widget = this.profile.widgets[id]
      if (!widget?.expandable) return x
      const road = this.roadBounds
      return Math.max(road.x, Math.min(x, road.x + road.width - widgetSize(widget, this.layout[id])[0]))
    },
    speedOutline() {
      return this.renderWidgets.find(widget => widget.speedRects)?.outline
    },
    previewSnapTargets(id) {
      const speed = this.speedOutline()
      if (!this.expandedRoad) return snapTargets(this.limitProfile, this.layout, id, key => !this.previewHidden(key), speed)
      const widget = this.profile.widgets[id], bounds = widget.bounds || this.profile.bounds, shift = this.previewShift(id)
      const profile = { ...this.profile, widgets: { ...this.profile.widgets, [id]: { ...widget, bounds: { ...bounds, x: bounds.x + shift } } } }
      const layout = Object.fromEntries(Object.entries(this.layout).map(([key, at]) => [key, { ...at, x: this.previewX(key) }]))
      return snapTargets(profile, layout, id, key => !this.previewHidden(key), speed)
        .map(target => ({ ...target, value: target.value - (target.axis === "x" ? shift : 0) }))
    },
    switchRow,
    sliderFill,
    toggleSnap() {
      if (this.state.drag || this.state.layerDrag) return
      this.state.snapEnabled = !this.state.snapEnabled
      try { localStorage.setItem(snapPreferenceKey, this.state.snapEnabled ? "1" : "0") } catch { }
    },
    toggleEditingAids() {
      this.state.showEditingAids = !this.state.showEditingAids
      try { localStorage.setItem(aidsPreferenceKey, this.state.showEditingAids ? "1" : "0") } catch { }
    },
    sceneHidden(id) {
      const { scene, profile, art } = this.state
      const sprites = art?.status === "ready" && art.scene === scene && art.profile === (this.projection ? "projection" : profile) ?
        art.sprites?.sprites : undefined
      return sceneHidesWidget(scene, profile, id, this.layout, this.profile?.widgets, sprites)
    },
    previewHidden(id) {
      if (this.profile?.widgets[id]?.hidden) return true
      if (this.projection && id === "car_exit") return false
      if (this.sceneHidden(id)) return true
      const hidden = this.state.scene === "general" ? this.state.hiddenPreviewWidgets : this.state.sceneHiddenPreviewWidgets[this.state.scene]
      return hidden?.[this.state.profile]?.[id] === true
    },
    visibilityTitle(id, label) {
      return this.sceneHidden(id) ? label + ' is hidden in this scenario. Choose General preview to arrange it.' :
        (this.previewHidden(id) ? 'Show ' : 'Hide ') + label + ' in this preview only'
    },
    togglePreviewVisibility(id) {
      if (this.state.drag || this.state.layerDrag || (this.projection && id === "car_exit") || this.sceneHidden(id)) return
      const preferences = this.state.scene === "general" ? this.state.hiddenPreviewWidgets :
        (this.state.sceneHiddenPreviewWidgets[this.state.scene] ||= {})
      const hidden = preferences[this.state.profile] ||= {}
      hidden[id] = !hidden[id]
      if (this.state.scene === "general") {
        try { localStorage.setItem(previewVisibilityKey(this.projection), JSON.stringify(this.state.hiddenPreviewWidgets)) } catch { }
      }
    },
    selectWidget(id) {
      this.state.selected = id
      this.state.touchArmed = id
      this.openEditPanel()
    },
    // Tapping empty preview space or anywhere outside the editor lets go of the selected widget.
    deselectWidget() {
      if (this.state.drag || this.state.layerDrag || (this.state.selected == null && this.state.touchArmed == null)) return
      this.finishColorEdit()
      this.state.selected = null
      this.state.touchArmed = null
    },
    previewPointerDown(event) {
      // Pointer capture retargets the subsequent click to the canvas.
      if (event.button === 0 && !event.target?.closest?.(".gx-layout__widget")) this.deselectWidget()
    },
    openEditPanel() {
      if (this.state.selected == null) this.state.selected = this.activeWidgets?.[0]?.id || this.widgets?.[0]?.id || null
      this.state.inspectorPanel = "edit"
      this.revealEditPanel()
    },
    openLeadEditor() {
      if (this.projection || this.state.drag || this.state.layerDrag) return
      this.deselectWidget()
      this.state.inspectorPanel = "lead"
      this.revealEditPanel()
    },
    openBorderEditor() {
      if (this.projection || this.state.drag || this.state.layerDrag) return
      this.deselectWidget()
      this.state.inspectorPanel = "border"
      this.revealEditPanel()
    },
    // On narrow screens the edit controls always open with their top just under the pinned tabs.
    revealEditPanel() {
      if (typeof window === "undefined") return
      const align = () => {
        const section = this.state.inspectorPanel
        if (!["edit", "lead", "border"].includes(section)) return
        const tabs = this.$refs.sections, panel = this.$refs[section + "Panel"]
        if (!tabs || !panel || getComputedStyle(tabs).position !== "sticky") return
        const gap = panel.getBoundingClientRect().top - tabs.getBoundingClientRect().bottom - 8
        if (Math.abs(gap) >= 1) window.scrollBy(0, gap)
      }
      this.$nextTick(() => { align(); setTimeout(align, 220) })
    },
    toggleColor(key) {
      this.finishColorEdit()
      this.state.openColor = this.state.openColor === key ? null : key
      // Bring an opened color's picker fully into view.
      if (this.state.openColor) this.$nextTick?.(() => this.$el?.querySelector?.(".gx-layout__color.is-open")?.scrollIntoView?.({ block: "nearest", behavior: "smooth" }))
    },
    // The more menu and the widget help close on any press outside them, including the app bar.
    toggleFloating(key, ref) {
      this.state[key] = !this.state[key]
      this._closeFloating?.()
      if (!this.state[key] || typeof document === "undefined") return
      const outside = (event) => { if (!this.$refs[ref]?.contains(event.target)) { this.state[key] = false; this._closeFloating?.() } }
      document.addEventListener("pointerdown", outside, true)
      this._closeFloating = () => { document.removeEventListener("pointerdown", outside, true); this._closeFloating = null }
    },
    closeFloating(key) {
      this.state[key] = false
      this._closeFloating?.()
    },
    // Keeps a focused editor field clear of the pinned save bar, preview and tabs once the keyboard opens.
    revealField(event) {
      const field = event.target
      if (!field?.matches?.("input:not([type=range]):not([type=checkbox]), .gx-field")) return
      setTimeout(() => {
        const tabs = this.$el?.querySelector?.(".gx-layout__sections")?.getBoundingClientRect()
        const view = window.visualViewport, top = (tabs?.bottom || 0) + 12
        const rect = field.getBoundingClientRect(), bottom = (view ? view.height + view.offsetTop : window.innerHeight) - 12
        if (rect.top < top) window.scrollBy(0, rect.top - top)
        else if (rect.bottom > bottom) window.scrollBy(0, rect.bottom - bottom)
      }, 350)
    },
    // Narrow screens pin the save bar and preview; the editor tabs stick just below their measured height.
    observePinned() {
      this.guardPreviewTouch()
      if (typeof ResizeObserver === "undefined" || !this.$el?.style) return
      this._pinObserver ||= new ResizeObserver(() => {
        for (const [name, ref] of [["--layout-bar-h", "leaveBar"], ["--layout-pin-h", "pinned"]])
          if (this.$refs[ref]) this.$el.style.setProperty(name, this.$refs[ref].getBoundingClientRect().height + "px")
      })
      // Page-colored fills only appear while a piece is actually pinned, so they never show over the backdrop otherwise.
      if (!this._onPinScroll) {
        this._onPinScroll = () => {
          const y = window.scrollY
          if (y > 24 !== this.state.shrunk && (y > 24 || y < 8)) this.state.shrunk = y > 24
          for (const ref of ["leaveBar", "pinned", "sections"]) {
            const element = this.$refs[ref], style = element && getComputedStyle(element)
            const stuck = style?.position === "sticky" && element.getBoundingClientRect().top <= (parseFloat(style.top) || 0) + 1
            if (this.state.stuck[ref] !== stuck) this.state.stuck[ref] = stuck
          }
        }
        window.addEventListener("scroll", this._onPinScroll, { passive: true, capture: true })
        this._onPinScroll()
      }
      for (const ref of ["leaveBar", "pinned"]) {
        const element = this.$refs[ref]
        if (element && this._pinned?.[ref] !== element) {
          if (this._pinned?.[ref]) this._pinObserver.unobserve(this._pinned[ref])
          this._pinObserver.observe(element)
          this._pinned = { ...this._pinned, [ref]: element }
        }
      }
    },
    // Once a drag owns the finger, the page must not scroll under it.
    guardPreviewTouch() {
      const preview = this.$refs.preview
      if (preview === this._touchHost) return
      this._touchGuard ||= (event) => { if (this.state.drag?.touch && event.cancelable) event.preventDefault() }
      this._touchHost?.removeEventListener("touchmove", this._touchGuard)
      preview?.addEventListener?.("touchmove", this._touchGuard, { passive: false })
      this._touchHost = preview
    },
    clearPendingTouch() {
      if (this._pendingTouch) clearTimeout(this._pendingTouch.timer)
      this._pendingTouch = null
    },
    promotePendingTouch() {
      const pending = this._pendingTouch
      if (!pending) return
      this._pendingTouch = null
      this.state.touchArmed = pending.id
      try { navigator.vibrate?.(10) } catch { }
      this.startDrag(pending.id, { ...pending, button: 0, preventDefault() { } })
    },
    cameraLocked(id) { return this.lockedCameraIds.includes(id) },
    layerFixed(id) { return this.profile.widgets[id]?.frontmost || this.cameraLocked(id) },
    // Keeps the locked cameras directly under the frontmost controls, in their current relative order.
    pinLockedCameras(order, locked) {
      const front = order.filter(id => this.profile.widgets[id]?.frontmost)
      return [...order.filter(id => !front.includes(id) && !locked.includes(id)), ...order.filter(id => locked.includes(id)), ...front]
    },
    toggleCameraLock(id) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.cameraIds.includes(id)) return
      if (this.cameraLocked(id)) { this.state.pipUnlockConfirm = id; return }
      const locked = [...this.lockedCameraIds, id]
      this.state.pipUnlocked = { ...this.state.pipUnlocked, [id]: false }
      const order = orderedWidgetIds(this.state.draft, this.state.data.metadata, this.state.profile)
      const pinned = this.pinLockedCameras(order, locked)
      if (pinned.every((key, index) => key === order[index])) return
      const before = clone(this.state.draft)
      this.state.draft.widgetOrder ||= {}
      this.state.draft.widgetOrder[this.state.profile] = pinned
      this.recordChange(before)
    },
    cancelCameraUnlock() { this.state.pipUnlockConfirm = null },
    confirmCameraUnlock() {
      const id = this.state.pipUnlockConfirm
      this.state.pipUnlockConfirm = null
      if (id) this.state.pipUnlocked = { ...this.state.pipUnlocked, [id]: true }
    },
    reorderLayer(id, target) {
      if (!this.editable || this.state.drag || id === target || this.layerFixed(id) || this.layerFixed(target)) return
      const order = [...orderedWidgetIds(this.state.draft, this.state.data.metadata, this.state.profile)]
      const from = order.indexOf(id), to = order.indexOf(target)
      if (from < 0 || to < 0) return
      const before = clone(this.state.draft), locked = this.lockedCameraIds
      order.splice(from, 1)
      order.splice(to, 0, id)
      this.state.draft.widgetOrder ||= {}
      this.state.draft.widgetOrder[this.state.profile] = this.pinLockedCameras(order, locked)
      this.state.selected = id
      this.recordChange(before)
    },
    startLayerDrag(event, id) {
      if (!this.editable || this.state.drag || this.state.layerDrag || event.button !== 0 || this.layerFixed(id)) return
      this._suppressLayerClick = false
      event.preventDefault()
      event.currentTarget.setPointerCapture(event.pointerId)
      const rect = event.currentTarget.closest("[data-layer-id]").getBoundingClientRect()
      this.state.selected = id
      this.state.layerDrag = {
        id, pointerId: event.pointerId, target: null, startX: event.clientX, startY: event.clientY,
        x: rect.x, y: rect.y, width: rect.width, offsetX: event.clientX - rect.x, offsetY: event.clientY - rect.y,
        rows: this.layerWidgets.map(widget => widget.id), before: clone(this.state.draft), locked: [...this.lockedCameraIds], moved: false
      }
      this._layerTarget = event.currentTarget
      this.watchRelease()
    },
    // A lost pointerup (capture dropped, native gesture, re-render) must never leave a drag active,
    // since an active drag disables the tabs, preview switcher and navigation.
    watchRelease() {
      if (this._onRelease || typeof window === "undefined") return
      this._onRelease = (event) => {
        if (this.state.layerDrag?.pointerId === event.pointerId) this.endLayerDrag(event, event.type === "pointercancel")
        if (this.state.drag?.pointerId === event.pointerId) event.type === "pointercancel" ? this.cancelDrag() : this.endDrag(event)
        if (!this.state.drag && !this.state.layerDrag) this.unwatchRelease()
      }
      window.addEventListener("pointerup", this._onRelease)
      window.addEventListener("pointercancel", this._onRelease)
    },
    unwatchRelease() {
      if (!this._onRelease) return
      window.removeEventListener("pointerup", this._onRelease)
      window.removeEventListener("pointercancel", this._onRelease)
      this._onRelease = null
    },
    moveLayerDrag(event) {
      const drag = this.state.layerDrag
      if (!drag || drag.pointerId !== event.pointerId) return
      if (!drag.moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 8) return
      drag.moved = true
      drag.x = event.clientX - drag.offsetX
      drag.y = event.clientY - drag.offsetY
      this._layerPoint = [event.clientX, event.clientY]
      this.retargetLayer(event.clientX, event.clientY)
      this.autoScrollLayer()
    },
    retargetLayer(clientX, clientY) {
      const drag = this.state.layerDrag
      if (!drag) return
      // A finger held over the pinned tabs or preview targets the first row visible under them.
      const tabs = this.$el?.querySelector?.(".gx-layout__sections")?.getBoundingClientRect()
      const row = document.elementFromPoint(clientX, tabs ? Math.max(clientY, tabs.bottom + 6) : clientY)?.closest('[data-layer-id]')
      const target = row?.dataset.layerId
      if (target && target !== drag.target && !this.layerFixed(target)) {
        drag.target = target
        const order = [...orderedWidgetIds(drag.before, this.state.data.metadata, this.state.profile)]
        const from = order.indexOf(drag.id), to = order.indexOf(target)
        drag.after = drag.rows.indexOf(target) > drag.rows.indexOf(drag.id)
        order.splice(from, 1)
        order.splice(to, 0, drag.id)
        this.state.draft.widgetOrder ||= {}
        this.state.draft.widgetOrder[this.state.profile] = this.pinLockedCameras(order, drag.locked || [])
      }
    },
    // Scrolls while a dragged row is held near the visible edges; the top edge is the bottom of the pinned tabs.
    autoScrollLayer() {
      if (this._layerScroll || typeof requestAnimationFrame === "undefined") return
      const step = () => {
        this._layerScroll = null
        const drag = this.state.layerDrag, point = this._layerPoint
        if (!drag?.moved || !point) return
        const tabs = this.$el?.querySelector?.(".gx-layout__sections")?.getBoundingClientRect()
        const top = Math.max(60, tabs ? tabs.bottom : 0) + 40, bottom = window.innerHeight - 60
        const speed = point[1] < top ? -Math.min(24, 6 + (top - point[1]) / 3) : point[1] > bottom ? Math.min(24, 6 + (point[1] - bottom) / 3) : 0
        if (!speed) return
        const before = window.scrollY
        window.scrollBy(0, speed)
        if (window.scrollY !== before) this.retargetLayer(point[0], point[1])
        this._layerScroll = requestAnimationFrame(step)
      }
      this._layerScroll = requestAnimationFrame(step)
    },
    endLayerDrag(event, cancel = false) {
      const drag = this.state.layerDrag
      if (!drag || drag.pointerId !== event.pointerId) return
      if (cancel) this.state.draft = drag.before
      else if (drag.moved) this.recordChange(drag.before)
      this.state.layerDrag = null
      this._layerPoint = null
      if (this._layerScroll) { cancelAnimationFrame(this._layerScroll); this._layerScroll = null }
      if (this._layerTarget?.hasPointerCapture(event.pointerId)) this._layerTarget.releasePointerCapture(event.pointerId)
      this._layerTarget = null
      this._suppressLayerClick = cancel || drag.moved
    },
    layerClick(event, id) {
      if (event.detail === 0 || !this._suppressLayerClick) this.selectWidget(id)
      this._suppressLayerClick = false
    },
    layerKey(event, id) {
      if (event.key === 'Escape' && this.state.layerDrag) {
        event.preventDefault()
        this.endLayerDrag({ pointerId: this.state.layerDrag.pointerId }, true)
        return
      }
      if (this.state.layerDrag) return
      const direction = event.key === 'ArrowUp' ? -1 : event.key === 'ArrowDown' ? 1 : 0
      if (!direction) return
      event.preventDefault()
      const index = this.layerWidgets.findIndex(widget => widget.id === id)
      const target = this.layerWidgets[index + direction]
      if (target) this.reorderLayer(id, target.id)
    },
    finishColorEdit() { this.state.history.group = null },
    recordChange(before, group = null) {
      if (JSON.stringify(before) === JSON.stringify(this.state.draft)) return
      const history = this.state.history
      if (!group || history.group !== group) {
        history.undo.push(before)
        if (history.undo.length > 50) history.undo.shift()
      }
      history.redo = []
      history.group = group
    },
    undo() {
      if (!this.editable || this.state.drag || !this.canUndo) return
      this.finishColorEdit()
      const history = this.state.history
      history.redo.push(clone(this.state.draft))
      this.state.draft = history.undo.pop()
      this.state.colorError = this.state.placementError = this.state.notice = this.state.fileWarning = ""
    },
    redo() {
      if (!this.editable || this.state.drag || !this.canRedo) return
      this.finishColorEdit()
      const history = this.state.history
      history.undo.push(clone(this.state.draft))
      this.state.draft = history.redo.pop()
      this.state.colorError = this.state.placementError = this.state.notice = this.state.fileWarning = ""
    },
    resetToStock() {
      if (!this.editable || this.state.drag || !this.stockChanged) return
      const before = clone(this.state.draft)
      this.state.draft = clone(this.state.data.defaults)
      this.recordChange(before)
      this.state.colorError = this.state.placementError = ""
      this.state.notice = "Stock StarPilot colors and both layouts are restored in your draft. Save to apply them."
    },
    async exportLayoutFile() {
      if (!this.state.draft || this.state.drag || this.state.layerDrag) return
      this.state.fileError = this.state.fileWarning = ""
      try {
        const screen = this.layoutScreen
        downloadText(layoutFileName(screen), await encodeLayoutBackup(screen, exportLayout(this.state.draft, screen, this.state.data.metadata)))
        this.state.notice = LAYOUT_SCREENS[screen] + " layout exported."
      } catch (error) { this.state.fileError = error.message || "Could not export the layout." }
    },
    async importLayoutFile(event) {
      const file = event.target.files?.[0]
      event.target.value = ""
      if (!file || !this.editable || this.state.drag || this.state.layerDrag) return
      this.state.fileError = this.state.fileWarning = ""
      try {
        if (file.size > MAX_LAYOUT_BACKUP_BYTES) throw new Error("Layout file is too large.")
        const screen = this.layoutScreen, imported = await decodeLayoutBackup(await file.text())
        const result = importLayout(this.state.draft, this.state.data.defaults, screen, this.state.data.metadata, imported)
        if (!this.editable || this.layoutScreen !== screen) return
        const before = clone(this.state.draft)
        this.state.draft = result.document
        this.recordChange(before)
        this.state.fileWarning = importWarning(result)
        this.state.colorError = this.state.placementError = ""
        this.state.notice = LAYOUT_SCREENS[screen] + " layout imported into your draft. Save to apply it."
      } catch (error) { this.state.fileError = error.message || "Could not import the layout." }
    },
    selectProfile(profile) {
      if (!this.availableProfiles.includes(profile) || this.state.drag) return
      this.state.snapGuides = []
      this.finishColorEdit()
      this.state.profile = profile
      this.state.fileError = this.state.fileWarning = ""
      this.state.pipUnlocked = {}
      this.state.touchArmed = null
      this.state.selected = Object.keys(this.profile.widgets)[0] || null
      this.state.placementError = ""
      if (!this.availableScenes.some(scene => scene.id === this.state.scene)) this.state.scene = "general"
    },
    changePosition(id, x, y) {
      if (!this.editable) return
      const position = clampPlacement(this.limitProfile, id, x, y, this.layout)
      if (position) {
        const before = this.state.drag ? null : clone(this.state.draft)
        placeWidget(this, id, position)
        if (before) this.recordChange(before)
        this.state.placementError = ""
      } else {
        const speedWidget = this.limitProfile.speedPair && ["current_speed", "cruise_limits"].includes(id)
        this.state.placementError = speedWidget ? "Keep the speed widgets separate and clear of the torque bar." :
          "Speed-limit confirmation overlaps set speed, torque, or screen bounds"
      }
      this.state.notice = ""
    },
    add(id) {
      if (!this.editable || this.state.drag || !Object.hasOwn(this.profile.widgets, id) || this.profile.widgets[id].available === false) return
      const before = clone(this.state.draft)
      placeWidget(this, id, { enabled: true })
      if (this.sceneHidden(id)) this.state.scene = "general"
      this.recordChange(before)
      this.state.selected = id
      this.state.notice = ""
    },
    remove(id = this.state.selected) {
      if (!this.editable || this.state.drag || !Object.hasOwn(this.profile.widgets, id) || this.profile.widgets[id].required) return
      const before = clone(this.state.draft)
      placeWidget(this, id, { enabled: false })
      this.recordChange(before)
      this.state.notice = ""
    },
    requestRemove(id = this.state.selected) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.layout?.[id]?.enabled ||
        !Object.hasOwn(this.profile.widgets, id) || this.profile.widgets[id].required) return
      this.state.selected = id
      this.state.removeConfirm = id
    },
    cancelRemove() { this.state.removeConfirm = null },
    confirmRemove() {
      const id = this.state.removeConfirm
      this.state.removeConfirm = null
      this.remove(id)
    },
    setClock24Hour(event) {
      if (!this.editable || this.state.drag || this.state.layerDrag || this.selectedWidget?.kind !== "clock") return
      const before = clone(this.state.draft)
      this.state.draft.clock24Hour = event.target.checked
      this.recordChange(before)
      this.state.notice = ""
      showDraftChange()
    },
    setBorderWidth(value) {
      if (!this.editable || this.projection || this.state.drag || this.state.layerDrag ||
          !Number.isInteger(value) || value < 50 || value > 100 || value % 5) return
      const before = clone(this.state.draft)
      this.state.draft.borderWidth = value
      this.recordChange(before, "borderWidth")
      this.state.notice = ""
      showDraftChange()
    },
    setWidgetBarAutoHide(enabled) {
      if (typeof enabled !== 'boolean' || !["large", "compact"].includes(this.state.profile) || !this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (!enabled) this.state.draft.autoHideWidgetBar = false
      else delete this.state.draft.autoHideWidgetBar
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setPipHighlight(enabled) {
      if (typeof enabled !== 'boolean' || this.state.profile !== 'large' || !this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (enabled) this.state.draft.pipHighlight = true
      else delete this.state.draft.pipHighlight
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setNavAutoHide(enabled) {
      if (!this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (enabled) this.state.draft.navAutoHide = true
      else delete this.state.draft.navAutoHide
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setNavPopout(value) {
      if (this.state.profile !== 'compact' || !this.editable || this.projection || this.state.drag || this.state.layerDrag || !['card', 'pill'].includes(value)) return
      const before = clone(this.state.draft)
      if (value === 'pill') this.state.draft.navPopout = 'pill'
      else delete this.state.draft.navPopout
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setMapNorthUp(enabled) {
      if (this.projection) return this.setProjectionDisplay('mapNorthUp', enabled ? 'On' : 'Off')
      if (!this.editable || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (enabled) this.state.draft.mapNorthUp = true
      else delete this.state.draft.mapNorthUp
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setBorderMotion(key, enabled) {
      if (!['reduceBorderAnimations', 'disableBorderAnimations'].includes(key) || typeof enabled !== 'boolean') return
      if (!this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (enabled) this.state.draft[key] = true
      else delete this.state.draft[key]
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setBlindSpotLaneShading(enabled) {
      if (!this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      if (enabled) this.state.draft.blindSpotLaneShading = true
      else delete this.state.draft.blindSpotLaneShading
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    setBigDisplayPreference(key, value) {
      if (!['reduceMotion', 'centerSpeedDisplay'].includes(key)) return
      if (this.state.profile !== 'large' || !this.editable || this.projection || this.state.drag || this.state.layerDrag || typeof value !== 'boolean') return
      const before = clone(this.state.draft)
      this.state.draft[key] = value
      if (key === 'centerSpeedDisplay') {
        const widget = this.profile.widgets.current_speed
        const speed = this.layout.current_speed
        const centered = this.profile.bounds.x + (this.profile.bounds.width - widgetSize(widget, speed)[0]) / 2
        speed.x = value ? centered : widget.default.x
      }
      this.recordChange(before)
      this.state.notice = ''
      showDraftChange()
    },
    displayRow(key) { return this.state.data?.display?.find(row => row.key === key) },
    displayValue(key) { return this.state.draft?.display?.[key] },
    displayAvailable(row) { return !!row?.available && (!row.requires || this.displayValue(row.requires) === "On") },
    displaySettingRow(row) {
      const blocked = row.requires && this.displayValue(row.requires) !== "On"
      return {
        label: row.key === "HideLeadMarker" ? "Show Lead Indicator" : row.key === "LeadInfo" ? "Lead readout" : row.label,
        value: this.displayValue(row.key), choices: row.choices, available: this.displayAvailable(row),
        reason: blocked ? "Turn on Lead Indicator first" : row.reason, action: true
      }
    },
    setDisplay(key, value) {
      const row = this.displayRow(key)
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.displayAvailable(row) || !row.choices.includes(value)) return
      const before = clone(this.state.draft)
      this.state.draft.display[key] = value
      const other = { ShowBrakeStatus: "WheelBrakeLights", WheelBrakeLights: "ShowBrakeStatus" }[key]
      if (value === "On" && other && this.displayRow(other)) this.state.draft.display[other] = "Off"
      this.recordChange(before)
      this.state.notice = ""
    },
    setSpeedDisplay(choice) {
      if (!this.editable || this.state.drag || this.state.layerDrag || this.selectedWidget?.kind !== "current_speed" ||
        !SPEED_DISPLAY_CHOICES.some(item => item.id === choice)) return
      const before = clone(this.state.draft), speed = this.layout.current_speed
      const widget = this.state.data.metadata.profiles[this.state.profile].widgets.current_speed
      this.state.draft.showMaxSpeed = choice !== "speed"
      this.state.draft.hideCurrentSpeed = choice === "max"
      // Move the box with the new choice so what is drawn stays put.
      const [from, to] = [speedDisplayRect(widget, before), speedDisplayRect(widget, this.state.draft)]
      if (from && to) {
        const scale = Number.isInteger(speed.scale) ? speed.scale / 100 : 1
        speed.x += Math.round(to[0] * scale) - Math.round(from[0] * scale)
        speed.y += Math.round(to[1] * scale) - Math.round(from[1] * scale)
      }
      if (!fitChangedPlacement(this, "current_speed", before)) return
      this.recordChange(before)
      this.state.notice = ""
      showDraftChange()
    },
    setSpeedSources(key, value) {
      if (!this.editable || this.state.drag || this.state.layerDrag || this.selectedWidget?.kind !== "cruise_limits" ||
        !["speedSources", "speedSourcesCard"].includes(key)) return
      const before = clone(this.state.draft)
      this.state.draft[key] = value === true
      // The card grows with its sources; keep it on screen and clear of the torque bar.
      if (!fitChangedPlacement(this, "cruise_limits", before)) return
      this.recordChange(before)
      this.state.notice = ""
    },
    setLargeUiGammaTrial(value) {
      if (!this.projection || !this.editable || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      this.state.draft.largeUiGammaTrial = value === "On"
      this.recordChange(before)
      this.state.notice = "Save to apply the camera effect on StarPort."
    },
    setProjectionDisplay(key, value) {
      if (!this.projection || !this.editable || this.state.drag || this.state.layerDrag || !PROJECTION_DISPLAY_SWITCHES.includes(key)) return
      if (key === "blindSpotCamera" && !this.projectionHasPipWidget) return
      const before = clone(this.state.draft)
      this.state.draft[key] = value === "On"
      this.recordChange(before)
      this.state.notice = "Save to apply the screen options on StarPort."
    },
    setProjectionLeadInfo(value) {
      if (!this.projection || !this.editable || this.state.drag || this.state.layerDrag ||
        this.state.draft.leadIndicator !== true || !LEAD_INFO.includes(value)) return
      const before = clone(this.state.draft)
      this.state.draft.leadInfo = value
      this.recordChange(before)
      this.state.notice = "Save to apply the screen options on StarPort."
    },
    projectionLeadInfoRow() {
      const marker = this.state.draft.leadIndicator === true
      return { label: "Lead Info", value: LEAD_INFO.includes(this.state.draft.leadInfo) ? this.state.draft.leadInfo : "Off",
        choices: LEAD_INFO, available: marker, reason: marker ? "" : "Turn on Lead Indicator first", action: true }
    },
    setFavoriteDisplay(display) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.selectedWidget?.iconSize ||
        !["words", "icons"].includes(display)) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      const [oldWidth] = widgetSize(this.selectedWidget, this.selectedPosition)
      this.selectedPosition.display = display
      if (["nav_home", "nav_work"].includes(this.selectedWidget.kind)) {
        const [newWidth] = widgetSize(this.selectedWidget, this.selectedPosition)
        this.selectedPosition.x += (oldWidth - newWidth) / 2
      }
      Object.assign(this.selectedPosition, clampPlacement(this.limitProfile, this.state.selected,
        this.selectedPosition.x, this.selectedPosition.y, this.layout))
      this.recordChange(before)
      this.state.notice = ""
    },
    positionInput(axis, event) {
      const number = event.target.value.trim() === "" ? NaN : Number(event.target.value)
      if (Number.isFinite(number)) this.changePosition(this.state.selected,
        axis === "x" ? number : this.selectedPosition.x, axis === "y" ? number : this.selectedPosition.y)
      event.target.value = this.selectedPosition[axis]
    },
    resizeSelected(event) {
      if (!this.editable || this.state.drag || !this.selectedWidget?.resizable) return
      const size = Number(event.target.value), range = this.selectedWidget.resizable
      if (!Number.isInteger(size) || size < range.min || size > range.max) {
        event.target.value = this.selectedPosition.size
        return
      }
      const before = clone(this.state.draft), position = this.selectedPosition
      position.size = size
      const next = clampPlacement(this.limitProfile, this.state.selected, position.x, position.y, this.layout)
      if (next) {
        Object.assign(position, next)
        this.recordChange(before)
        this.state.placementError = ""
      } else {
        Object.assign(position, before.layouts[this.state.profile][this.state.selected])
        this.state.placementError = "Invalid widget size"
      }
      event.target.value = position.size
    },
    onKey(id, event) {
      if (!this.editable) return
      const movement = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key]
      if (movement) {
        event.preventDefault()
        const step = event.shiftKey ? 10 : 1, position = this.layout[id]
        this.changePosition(id, position.x + movement[0] * step, position.y + movement[1] * step)
      } else if (["Delete", "Backspace"].includes(event.key) && !this.profile.widgets[id]?.required) { event.preventDefault(); this.requestRemove(id) }
      else if (["Enter", " "].includes(event.key)) { event.preventDefault(); this.state.selected = id }
    },
    startDrag(id, event, fromTray = false) {
      if (!this.editable || event.button > 0 || this.state.drag || !Object.hasOwn(this.profile.widgets, id)) return
      if (fromTray && this.profile.widgets[id].available === false) return
      // Unarmed widgets need a tap or hold before dragging.
      if (event.pointerType === "touch" && !fromTray && this.state.touchArmed !== id) {
        this.clearPendingTouch()
        this._pendingTouch = { id, pointerId: event.pointerId, pointerType: "touch", clientX: event.clientX, clientY: event.clientY }
        this._pendingTouch.timer = setTimeout(() => this.promotePendingTouch(), HOLD_MS)
        try { this.$refs.preview?.setPointerCapture?.(event.pointerId) } catch { }
        return
      }
      if (fromTray && this.sceneHidden(id)) this.state.scene = "general"
      const point = previewPoint(event, this.$refs.preview.getBoundingClientRect(), this.profile)
      if (!point) return
      const position = this.layout[id], widget = this.profile.widgets[id]
      const [width, height] = widgetSize(widget, position)
      this.state.selected = id
      this.finishColorEdit()
      this.state.drag = {
        id, pointerId: event.pointerId, touch: event.pointerType === "touch", fromTray, before: { ...position }, historyBefore: clone(this.state.draft), inside: !fromTray,
        startX: event.clientX, startY: event.clientY, moved: false,
        offsetX: fromTray ? width / 2 + this.previewShift(id) : point.x - (this.previewX(id) - this.previewShift(id)),
        offsetY: fromTray ? height / 2 : point.y - position.y
      }
      this._dragTarget = this.$refs.preview
      this.watchRelease()
      try { this._dragTarget.setPointerCapture?.(event.pointerId) } catch { }
      event.preventDefault()
    },
    startResize(id, event) {
      const widget = this.profile.widgets[id]
      if (!this.editable || event.button > 0 || this.state.drag || !widget?.box) return
      const point = previewPoint(event, this.$refs.preview.getBoundingClientRect(), this.profile)
      if (!point) return
      const position = this.layout[id]
      this.state.selected = id
      this.finishColorEdit()
      this.state.drag = {
        id, pointerId: event.pointerId, touch: event.pointerType === "touch", resize: true, before: { ...position }, historyBefore: clone(this.state.draft),
        inside: true, offsetX: point.x - position.width, offsetY: point.y - position.height
      }
      this._dragTarget = this.$refs.preview
      this.watchRelease()
      try { this._dragTarget.setPointerCapture?.(event.pointerId) } catch { }
      event.stopPropagation()
      event.preventDefault()
    },
    resizeBox(id, width, height, group = null) {
      if (!this.editable) return false
      const position = this.layout[id], next = clampBox(this.limitProfile, id, position, width, height)
      if (!next) return false
      const before = this.state.drag ? null : clone(this.state.draft)
      Object.assign(position, next)
      if (before) this.recordChange(before, group)
      this.state.placementError = this.state.notice = ""
      return true
    },
    boxSlider(axis, event) {
      const number = Number(event.target.value)
      if (!Number.isFinite(number) || this.state.drag || this.state.layerDrag) return
      this.resizeBox(this.state.selected, axis === "width" ? number : this.selectedPosition.width,
        axis === "height" ? number : this.selectedPosition.height, this.state.profile + ":" + this.state.selected + ":" + axis)
    },
    sizeSlider(event) {
      const size = Number(event.target.value), range = this.selectedWidget?.resizable
      if (!this.editable || this.state.drag || this.state.layerDrag || !range || !Number.isInteger(size) || size < range.min || size > range.max) return
      const before = clone(this.state.draft), position = this.selectedPosition, previous = position.size
      position.size = size
      const next = clampPlacement(this.limitProfile, this.state.selected, position.x, position.y, this.layout)
      if (next) {
        Object.assign(position, next)
        this.recordChange(before, this.state.profile + ":" + this.state.selected + ":size")
        this.state.placementError = ""
      } else {
        position.size = previous
        event.target.value = previous
        this.state.placementError = "Invalid widget size"
      }
    },
    boxInput(axis, event) {
      const number = event.target.value.trim() === "" ? NaN : Number(event.target.value)
      if (Number.isFinite(number)) this.resizeBox(this.state.selected, axis === "width" ? number : this.selectedPosition.width,
        axis === "height" ? number : this.selectedPosition.height)
      event.target.value = this.selectedPosition[axis]
    },
    scaleInput(event) {
      const value = Number(event.target.value), range = this.selectedWidget?.scale
      if (!this.editable || this.state.drag || this.state.layerDrag || !range || !Number.isInteger(value) || value < range.min || value > range.max) return
      const before = clone(this.state.draft)
      this.selectedPosition.scale = value
      // Growing back toward full size may overhang the screen edge or hit an obstacle; pull it back in.
      if (!fitChangedPlacement(this, this.state.selected, before)) return
      this.recordChange(before, this.state.profile + ":" + this.state.selected + ":scale")
      this.state.notice = ""
    },
    setUnidenDisplay(field, value) {
      if (!this.editable || this.state.drag || this.state.layerDrag || this.selectedWidget?.kind !== 'uniden_alerts') return
      const range = { transparency: [0, 100], scale: [50, 150] }[field]
      if (range ? !Number.isInteger(value) || value < range[0] || value > range[1] :
          field !== 'hide_when_no_alert' || typeof value !== 'boolean') return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition[field] = value
      this.recordChange(before, this.state.profile + ":" + this.state.selected + ":" + field)
      this.state.notice = ""
    },
    opacityInput(event) {
      const value = Number(event.target.value), range = this.selectedWidget?.opacity
      if (!this.editable || this.state.drag || this.state.layerDrag || !range || !Number.isInteger(value) || value < range.min || value > range.max) return
      const before = clone(this.state.draft)
      this.selectedPosition.opacity = value
      this.recordChange(before, this.state.profile + ":" + this.state.selected + ":opacity")
    },
    setWheelRotation(value) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.canRotateWheel ||
        !this.selectedPosition?.enabled || !["On", "Off"].includes(value)) return
      const rotate = value === "On"
      if ((this.selectedPosition.rotate === true) === rotate) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition.rotate = rotate
      this.recordChange(before)
      this.state.notice = ""
    },
    setWidgetBackground(value) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.selectedWidget?.backgroundToggle) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition.background = value === 'On'
      this.recordChange(before)
      this.state.notice = ""
    },
    setWidgetSize(size) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.selectedWidget?.sizes ||
        !Object.hasOwn(this.selectedWidget.sizes, size)) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition.size = size
      const scaleRange = this.selectedWidget.scale
      if (scaleRange) {
        const bounds = this.selectedWidget.bounds || this.limitProfile.bounds
        while (this.selectedPosition.scale > scaleRange.min) {
          const [w, h] = widgetSize(this.selectedWidget, this.selectedPosition)
          if (w <= bounds.width && h <= bounds.height) break
          this.selectedPosition.scale = Math.max(scaleRange.min, this.selectedPosition.scale - 5)
        }
      }
      if (!fitChangedPlacement(this, this.state.selected, before)) return
      this.recordChange(before)
      this.state.notice = ""
    },
    setWidgetCollapse(value) {
      if (!this.editable || this.state.drag || this.state.layerDrag || !this.selectedWidget?.collapseToggle) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition.collapse = value === 'On'
      this.recordChange(before)
      this.state.notice = ""
    },
    setWidgetToggle(field, value) {
      const flag = { bluetooth: 'bluetoothToggle', wifiName: 'wifiNameHeight', turns: 'promptToggles', lanes: 'promptToggles', chime: 'promptToggles' }[field]
      if (!this.editable || this.state.drag || this.state.layerDrag || !flag || !this.selectedWidget?.[flag]) return
      this.finishColorEdit()
      const before = clone(this.state.draft)
      this.selectedPosition[field] = value === 'On'
      Object.assign(this.selectedPosition, clampPlacement(this.limitProfile, this.state.selected,
        this.selectedPosition.x, this.selectedPosition.y, this.layout))
      this.recordChange(before)
      this.state.notice = ""
    },
    moveDrag(event) {
      const pending = this._pendingTouch
      if (pending?.pointerId === event.pointerId) {
        if (Math.hypot(event.clientX - pending.clientX, event.clientY - pending.clientY) >= DRAG_SLOP) this.clearPendingTouch()
        return
      }
      const drag = this.state.drag
      if (!drag || drag.pointerId !== event.pointerId) return
      const rect = this.$refs.preview.getBoundingClientRect(), point = previewPoint(event, rect, this.profile)
      this.state.snapGuides = []
      if (!point) return
      const snapping = this.state.snapEnabled && !event.altKey
      if (drag.resize) {
        const raw = { width: point.x - drag.offsetX, height: point.y - drag.offsetY }, position = this.layout[drag.id]
        if (snapping) {
          drag.targets ||= this.previewSnapTargets(drag.id)
          const snapped = snapResize({ x: position.x, y: position.y, ...raw }, drag.targets, snapThreshold(this.profile, rect, event.pointerType))
          if (this.resizeBox(drag.id, snapped.width, snapped.height)) {
            if (position.width === snapped.width && position.height === snapped.height) this.state.snapGuides = snapped.guides
            return
          }
        }
        this.resizeBox(drag.id, raw.width, raw.height)
        return
      }
      // A finger wobbles a few pixels on every tap; only a deliberate move drags the widget.
      if (!drag.moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < DRAG_SLOP) return
      drag.moved = true
      drag.clientX = event.clientX
      drag.clientY = event.clientY
      drag.inside = point.x >= 0 && point.y >= 0 && point.x <= this.profile.width && point.y <= this.profile.height
      if (!drag.fromTray || drag.inside) {
        const raw = { x: point.x - drag.offsetX, y: point.y - drag.offsetY }
        let next = raw
        if (snapping) {
          const [width, height] = widgetSize(this.profile.widgets[drag.id], this.layout[drag.id])
          drag.targets ||= this.previewSnapTargets(drag.id)
          // Pushing past an edge parks the widget on it, so snap from where the clamp will leave it.
          const { minX, maxX, minY, maxY } = placementLimits(this.limitProfile, drag.id, this.layout)
          const inside = { x: Math.max(minX, Math.min(maxX, raw.x)), y: Math.max(minY, Math.min(maxY, raw.y)) }
          const snapped = snapMove({ ...inside, width, height }, drag.targets, snapThreshold(this.profile, rect, event.pointerType),
            drag.id === "current_speed" ? this.speedOutline() : null)
          const clamped = clampPlacement(this.limitProfile, drag.id, snapped.x, snapped.y, this.layout)
          if (clamped) {
            next = snapped
            if (clamped.x === Math.round(snapped.x) && clamped.y === Math.round(snapped.y)) this.state.snapGuides = snapped.guides
          }
        }
        if (drag.fromTray) drag.inside = clampPlacement(this.limitProfile, drag.id, next.x, next.y, this.layout) !== null
        this.changePosition(drag.id, next.x, next.y)
      }
      if (drag.fromTray) placeWidget(this, drag.id, { enabled: drag.inside })
    },
    endDrag(event) {
      if (this._pendingTouch?.pointerId === event.pointerId) {
        const { id } = this._pendingTouch
        this.clearPendingTouch()
        this.state.touchArmed = id
        this.state.selected = id
        this.finishColorEdit()
        this.openEditPanel()
        return
      }
      const drag = this.state.drag
      if (!drag || drag.pointerId !== event.pointerId) return
      this.moveDrag(event)
      if (drag.fromTray && !drag.inside) restoreDrag(this, drag)
      const before = drag.historyBefore, position = this.layout[drag.id]
      if (!drag.fromTray && !drag.resize && !drag.moved) this.openEditPanel()
      this.releaseDrag()
      this.recordChange(before)
    },
    releaseDrag() {
      this.clearPendingTouch()
      const id = this.state.drag?.pointerId
      this.state.snapGuides = []
      this.state.drag = null
      if (this._dragTarget?.hasPointerCapture?.(id)) this._dragTarget.releasePointerCapture(id)
      this._dragTarget = null
    },
    cancelDrag() {
      if (this.state.layerDrag) this.endLayerDrag({ pointerId: this.state.layerDrag.pointerId }, true)
      const drag = this.state.drag
      if (drag) restoreDrag(this, drag)
      this.releaseDrag()
    },
    resetLayout() {
      if (!this.editable || this.state.drag) return
      const before = clone(this.state.draft)
      this.state.draft.layouts[this.state.profile] = clone(this.state.data.defaults.layouts[this.state.profile])
      if (!this.projection && this.state.profile === 'large') delete this.state.draft.centerSpeedDisplay
      if (this.state.draft.widgetOrder) {
        delete this.state.draft.widgetOrder[this.state.profile]
        if (!Object.keys(this.state.draft.widgetOrder).length) delete this.state.draft.widgetOrder
      }
      this.recordChange(before)
      this.state.placementError = ""
      this.state.notice = "This layout is reset in your draft. Save to apply it."
    },
    resetColors() {
      if (!this.editable || this.state.drag || !this.colorFields.length) return
      const before = clone(this.state.draft)
      const profile = this.state.profile, id = this.state.selected
      delete this.state.draft.widgetColors[profile][id]
      const inherited = this.selectedColors
      const stock = widgetPalette(this.state.data.defaults, this.state.data.metadata, profile, id)
      const overrides = Object.fromEntries(Object.entries(stock).filter(([key, value]) => value !== inherited[key]))
      if (Object.keys(overrides).length) this.state.draft.widgetColors[profile][id] = overrides
      this.recordChange(before)
      this.state.colorError = ""
      this.state.notice = "This widget’s colors are reset in your draft. Save to apply them."
    },
    roadPoints(points) {
      const r = this.state.profile === 'compact' ? {...this.roadBounds,width:this.profile.width} : this.roadBounds
      return points.map(([x, y]) => (r.x + x * r.width) + ',' + (r.y + y * r.height)).join(' ')
    },
    roadLabel(id) {
      if (id === 'pathEdge') return this.state.profile === 'large' ? 'Path border' : 'Closest lane markings'
      if (id === 'laneLines') return this.state.profile === 'large' ? 'Lane lines' : 'Outer lane lines'
      return 'Path'
    },
    setRoadMode(mode) {
      if (!this.editable || this.state.drag || !PATH_MODES.includes(mode)) return
      const before = clone(this.state.draft)
      this.state.draft.roadColors[this.state.profile].pathMode = mode
      this.recordChange(before)
    },
    roadColor(id, value, group = null) {
      if (!this.editable || this.state.drag || !ROAD_COLORS.includes(id) && (id !== "leadMarker" || this.projection)) return
      if (!HEX.test(value)) { this.state.colorError = "Use eight hex digits, for example #30FF9CFF."; return }
      const before = clone(this.state.draft)
      this.state.draft.roadColors[this.state.profile][id] = value.toUpperCase()
      if (id === 'path') this.state.draft.roadColors[this.state.profile].pathMode = 'color'
      this.recordChange(before, group && this.state.profile + ':road:' + group)
      this.state.colorError = this.state.notice = ''
    },
    roadRgb(id, event) {
      const alpha = this.roadColors[id].slice(7)
      this.roadColor(id, event.target.value + (alpha === '00' ? 'FF' : alpha), 'rgb:' + id)
    },
    roadAlpha(id, event) {
      const value = Number(event.target.value)
      if (Number.isInteger(value) && value >= 0 && value <= 255)
        this.roadColor(id, this.roadColors[id].slice(0, 7) + value.toString(16).padStart(2, '0'), 'alpha:' + id)
    },
    resetRoad() {
      if (!this.editable || this.state.drag) return
      const before = clone(this.state.draft)
      const marker = this.roadStyle.leadMarker
      this.state.draft.roadColors[this.state.profile] = marker ? { leadMarker: marker } : {}
      this.recordChange(before)
      this.state.colorError = ''
    },
    resetLeadColor() {
      if (!this.editable || this.projection || this.state.drag || this.state.layerDrag) return
      const before = clone(this.state.draft)
      delete this.state.draft.roadColors[this.state.profile].leadMarker
      this.recordChange(before)
    },
    widgetColors(id) { return widgetPalette(this.state.draft, this.state.data.metadata, this.state.profile, id) },
    color(id, value, group = null) {
      if (!this.editable || this.state.drag || !Object.hasOwn(this.selectedWidget?.colors || {}, id)) return
      if (!HEX.test(value)) { this.state.colorError = "Use eight hex digits, for example #000000A6. The last two digits set opacity."; return }
      const before = clone(this.state.draft)
      const profile = this.state.profile, widget = this.state.selected
      this.state.draft.widgetColors[profile][widget] ||= {}
      this.state.draft.widgetColors[profile][widget][id] = value.toUpperCase()
      this.recordChange(before, group && profile + ':' + widget + ':' + group)
      this.state.colorError = this.state.notice = ""
    },
    colorText(id, event) { this.color(id, event.target.value.trim()); this.finishColorEdit(); event.target.value = this.selectedColors[id] },
    colorRgb(id, event) {
      const alpha = this.selectedColors[id]?.slice(7)
      if (alpha) this.color(id, event.target.value + (alpha === '00' ? (id === 'cardFill' ? 'A6' : 'FF') : alpha), "rgb:" + id)
    },
    colorAlpha(id, event) {
      const value = Number(event.target.value)
      if (Number.isInteger(value) && value >= 0 && value <= 255)
        this.color(id, this.selectedColors[id].slice(0, 7) + value.toString(16).padStart(2, "0"), "alpha:" + id)
    },
    alpha(color) { return parseInt(color.slice(7), 16) },
    flashLeavePrompt() {
      const bar = this.$refs.leaveBar
      if (!bar) return
      const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      bar.scrollIntoView({ block: 'nearest', behavior: reduced ? 'instant' : 'smooth' })
      bar.querySelector('button')?.focus({ preventScroll: true })
    },
    requestLeave(action, presentation = "inline") {
      if (this.inlineLeavePrompt) { this.flashLeavePrompt(); return }
      // Saving must finish first; a load or a stray drag must not swallow navigation.
      if (this.state.status === "saving") return
      if (this.state.drag || this.state.layerDrag) this.cancelDrag()
      this.state.removeConfirm = null
      if (this.dirty) {
        this.state.discard = action
        this.state.leavePresentation = (typeof action === "function" || ["back", "device", "projection"].includes(action)) ? presentation : "inline"
      }
      else this.leave(action)
    },
    cancelLeave() {
      if (this.busy) return
      this.state.discard = null
      this.state.leavePresentation = null
    },
    leave(action) {
      this.state.discard = null
      this.state.leavePresentation = null
      if (typeof action === "function") action()
      else if (action === "back") this.$emit("close")
      else if (["projection", "device"].includes(action)) this.$emit("target", action)
      else this.feed.load()
    },
    save() { if (this.editable && this.dirty && !this.state.drag && !this.state.layerDrag) return this.feed.save(this.state.draft) },
    async saveAndLeave() {
      if (!this.canSavePending || !this.pendingLeave) return false
      const action = this.state.discard
      const saved = await this.feed.save(this.state.draft)
      if (saved && this.state.discard === action) this.leave(action)
      return saved
    },
  },
  template: ONROAD_LAYOUT_TEMPLATE,
}
