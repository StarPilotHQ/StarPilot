import { widgetArtMetadata } from "./widget-art.js"
import { speedDisplay, widgetSize } from "./onroad-layout-document.js"
export const PREVIEW_SCENES = [
  { id: "general", shortLabel: "General preview", label: "General preview (all widgets)" },
  { id: "engaged", label: "Engaged" },
  { id: "aol", label: "Lateral only" },
  { id: "long_only", label: "Longitudinal only" },
  { id: "experimental", label: "End to End" },
  { id: "braking", label: "Braking" },
  { id: "stopped", label: "Stopped timer" },
  { id: "cem_stop_light", shortLabel: "Traffic light", label: "CEM · Traffic light" },
  { id: "cem_lead", shortLabel: "Stopped lead", label: "CEM · Stopped lead" },
  { id: "cem_curve", label: "CEM · Curve" },
  { id: "slc_notice", shortLabel: "New limit", label: "New Limit notice" },
  { id: "slc_pending", shortLabel: "Confirm limit", label: "Confirmation choices" },
  { id: "slc_max", label: "Using set speed" },
  { id: "slc_equal", shortLabel: "Equal limits", label: "Equal speed limits" },
  { id: "slc_pedal", shortLabel: "Accelerator", label: "Using accelerator" },
  { id: "slc_retained", shortLabel: "Speed override", label: "Set-speed override" },
  { id: "slc_disengaged", label: "Cruise off" },
  { id: "slc_unavailable", shortLabel: "Limit unavailable", label: "Unavailable speed limit" },
  { id: "slc_display", shortLabel: "Display only", label: "Display-only speed limit" },
]
const SCENES = PREVIEW_SCENES.map(({ id }) => id)
const E2E_PREVIEW_REASONS = { cem_stop_light: "Stopping", cem_lead: "Lead vehicle", cem_curve: "Curve" }

// Keep the sketch and its eye controls aligned with sample_state and the native onroad view.
export function previewScene(scene) {
  const off = scene === "slc_disengaged"
  const lateral = !off && scene !== "long_only"
  const longitudinal = !off && scene !== "aol"
  const slowdown = E2E_PREVIEW_REASONS[scene]
  const experimental = scene === "experimental" || Boolean(slowdown)
  return { lateral, longitudinal, experimental,
    border: off ? "#122839" : scene === "slc_pedal" ? "#919b95" : slowdown ? "#da6f25" : !longitudinal ? "#0abab5" : !lateral ? "#ff69b4" : "#167f40",
    mode: off ? "Disengaged" : scene === "slc_pedal" ? "ACC - Override" : !longitudinal ? "Always On Lateral" : slowdown ? `E2E · ${slowdown}` : experimental ? "ACC - End to End" : "ACC - Chill" }
}

export function sceneHidesWidget(scene, profile, id, layout = {}, widgets = {}, sprites = {}) {
  if (scene === "general") return false
  if (layout?.[id]?.enabled && typeof sprites[id]?.visible === "boolean") return !sprites[id].visible
  const { lateral, longitudinal } = previewScene(scene)
  if (id === "stopped_timer") return scene !== "stopped"
  if (id === "cem_gauge") return !scene.startsWith("cem_")
  if (id === "torque_bar" || profile === "compact" && id === "steering_wheel") return !lateral
  if (profile === "compact" && id === "max_speed") return !longitudinal
  const overlaps = (a, b) => a && b && a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y
  const box = key => {
    if (!layout[key]?.enabled || !widgets[key]) return null
    const [width, height] = widgetSize(widgets[key], layout[key])
    return { ...widgets[key], ...layout[key], width, height }
  }
  if (profile === "compact" && id === "driver_monitor" && longitudinal) return !!overlaps(box(id), box("max_speed"))
  if (profile === "compact" && id === "speed_limit") {
    return scene === "slc_unavailable"
  }
  return false
}

// The device renders one preview at a time and answers a second request with 429.
// Feeds sharing a queue take turns instead, the backdrop before widget art.
// Allow for Galaxy tunnel latency.
const PREVIEW_TIMEOUT_MS = 20000

export class PreviewQueue {
  constructor() { this.running = false; this.waiting = [] }

  acquire(priority, signal) {
    return new Promise((resolve, reject) => {
      const cancel = () => { this.waiting = this.waiting.filter(item => item !== entry); reject(new Error("Preview request cancelled")) }
      const entry = { priority, start: () => { signal.removeEventListener("abort", cancel); resolve() } }
      if (signal.aborted) { reject(new Error("Preview request cancelled")); return }
      signal.addEventListener("abort", cancel, { once: true })
      this.waiting.push(entry)
      this.waiting.sort((a, b) => a.priority - b.priority)
      this.next()
    })
  }

  next() {
    if (this.running || !this.waiting.length) return
    this.running = true
    this.waiting.shift().start()
  }

  release() { this.running = false; this.next() }
}

// Saved widget sheets per device path, profile and scene.
export function widgetArtStore(indexedDB = globalThis.indexedDB) {
  if (!indexedDB) return null
  let opened = null
  const database = () => opened ||= new Promise((resolve, reject) => {
    const request = indexedDB.open("galaxy-widget-art", 1)
    request.onupgradeneeded = () => request.result.createObjectStore("sheets")
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
    request.onblocked = () => reject(new Error("Widget art storage is blocked"))
  })
  const run = (mode, action) => database().then(db => new Promise((resolve, reject) => {
    const transaction = db.transaction("sheets", mode)
    const request = action(transaction.objectStore("sheets"))
    transaction.oncomplete = () => resolve(request.result)
    transaction.onerror = transaction.onabort = () => reject(transaction.error)
  }))
  return {
    load: key => run("readonly", store => store.get(key)),
    save: (key, value) => run("readwrite", store => store.put(value, key)),
    remove: key => run("readwrite", store => store.delete(key)),
  }
}

export class LayoutPreviewFeed {
  constructor({ publish, unauthorized = () => {}, fetcher = (...args) => fetch(...args),
                later = (fn, ms) => setTimeout(fn, ms), cancelTimer = (id) => clearTimeout(id),
                urls = URL, art = false, backdrop = false, queue = null,
                store = art && typeof window !== "undefined" ? widgetArtStore(window.indexedDB) : null }) {
    Object.assign(this, { publish, unauthorized, fetcher, later, cancelTimer, urls, art, backdrop, queue, store })
    this.active = false
    this.version = 0
    this.timer = null
    this.request = null
    this.currentUrl = null
    this.pending = null
    // Keep one image per profile and scene, so returning to either is instant.
    this.artCache = new Map()
    // The sheet last shown for a profile stands in for a scene that has not rendered yet.
    this.latestArt = new Map()
    this.failureKey = null
    this.failures = 0
  }

  pause() {
    this.active = false
    this.version++
    if (this.timer !== null) this.cancelTimer(this.timer)
    this.timer = null
    this.pending = null
    this.inputKey = null
    this.request?.abort()
    this.request = null
    this.last = null
  }

  stop() {
    this.pause()
    this.clearImage()
    this.failureKey = null
    this.failures = 0
  }

  clearImage() {
    const urls = new Set([...this.artCache.values()].map(item => item.url))
    if (this.currentUrl) urls.add(this.currentUrl)
    for (const url of urls) this.urls.revokeObjectURL(url)
    this.artCache.clear()
    this.latestArt.clear()
    this.currentUrl = null
    this.publish({ url: null, ...(this.art ? {sprites: null} : {}) })
  }

  start() { if (this.art || this.backdrop) this.pause(); else this.stop(); this.active = true }

  // `key` stands in for the document when only part of it changes the image (the backdrop ignores positions).
  update(document, profile, scene, dragging = false, key = document) {
    if (!this.active || !document || !["large", "compact", "projection"].includes(profile) || !SCENES.includes(scene)) return
    const documentKey = JSON.stringify(key)
    const inputKey = JSON.stringify([documentKey, profile, scene, dragging])
    if (inputKey === this.inputKey) return
    this.inputKey = inputKey
    // Picking a scene or screen is one discrete change, so only document edits are debounced.
    const debounce = this.documentKey && documentKey !== this.documentKey ? (this.art ? 50 : 200) : 0
    this.documentKey = documentKey
    this.version++
    if (this.timer !== null) this.cancelTimer(this.timer)
    this.timer = null
    this.pending = null
    this.request?.abort()
    if (dragging) { this.publish({ status: "editing", error: "" }); return }
    const renderKey = JSON.stringify([documentKey, profile, scene])
    if (renderKey !== this.failureKey) { this.failureKey = renderKey; this.failures = 0 }
    if (this.art || this.backdrop) {
      const cacheKey = profile + "\n" + scene, cached = this.artCache.get(cacheKey)
      if (cached) this.latestArt.set(profile, cacheKey)
      const shown = cached || this.artCache.get(this.latestArt.get(profile))
      this.currentUrl = shown?.url || null
      this.publish({ url: this.currentUrl, ...(this.art ? {sprites: shown?.sprites || null} : {}), scene: shown?.scene || null, profile })
      if (cached?.key === renderKey) {
        this.publish({ status: "ready", error: "" })
        return
      }
    }
    this.pending = { document: JSON.parse(JSON.stringify(document)), key, profile, scene, version: this.version, renderKey }
    // Once a real outage is reported, keep the message stable through retries.
    if (!this.art || this.failures < 2) this.publish({ status: "updating", error: "" })
    this.timer = this.later(() => { this.timer = null; this.dispatch() }, debounce)
  }

  retry() {
    if (!this.active || !this.last) return
    this.inputKey = null
    this.update(this.last.document, this.last.profile, this.last.scene, false, this.last.key)
  }

  async dispatch() {
    if (!this.active || this.request || !this.pending) return
    const item = this.pending
    this.pending = null
    this.last = item
    const request = new AbortController()
    this.request = request
    // Queue time does not consume the response timeout.
    let timeout = null
    let rejectAborted
    const aborted = new Promise((_, reject) => { rejectAborted = () => reject(new Error("Preview request cancelled")) })
    request.signal.addEventListener("abort", rejectAborted, { once: true })
    let failure = "Preview is unavailable. Reconnecting automatically…"
    let forbidden = false, denied = false, busy = false
    const stale = () => !this.active || item.version !== this.version || request.signal.aborted
    const work = (async () => {
      const cacheKey = item.profile + "\n" + item.scene
      const slot = this.store && (typeof location !== "undefined" ? location.pathname : "") + (item.profile === "large" ? "\nhorizon-v2" : "") + (this.art ? "\nwidget-art-v2" : "") + "\n" + cacheKey
      let saved = null
      if (slot && !this.artCache.has(cacheKey)) {
        try {
          const record = await Promise.race([this.store.load(slot), new Promise(resolve => setTimeout(resolve, 80))])
          if (record?.digest && record.png instanceof ArrayBuffer) saved = { ...record, blob: new Blob([record.png], { type: "image/png" }) }
        } catch { /* Browser storage is optional in private sessions. */ }
        if (stale()) return
        // Show the last saved sheet at once; the device confirms or replaces it below.
        if (saved) {
          const sprites = await widgetArtMetadata(saved.blob, saved.art).catch(() => null)
          if (stale()) return
          if (sprites) {
            if (sprites.sprites.current_speed && saved.displayMode) sprites.sprites.current_speed.displayMode = saved.displayMode
            const url = this.urls.createObjectURL(saved.blob)
            this.artCache.set(cacheKey, { key: null, digest: saved.digest, url, sprites, scene: item.scene })
            this.latestArt.set(item.profile, cacheKey)
            this.currentUrl = url
            this.publish({ url, sprites, scene: item.scene, profile: item.profile })
          } else {
            this.store.remove(slot).catch(() => {})
          }
        }
      }
      const held = !!this.queue && await this.queue.acquire(this.art ? 1 : 0, request.signal).then(() => true)
      try {
        if (stale()) return
        timeout = this.later(() => request.abort(), PREVIEW_TIMEOUT_MS)
        const cachedSheet = this.artCache.get(cacheKey)
        const digest = cachedSheet?.digest
        const response = await this.fetcher("./api/ui/layout/preview", { method: "POST", credentials: "same-origin",
          cache: "no-store", headers: { "Content-Type": "application/json", ...(digest ? {"X-Widget-Digest": digest} : {}) },
          body: JSON.stringify({ document: item.document, profile: item.profile, scene: item.scene, ...(this.art ? {art: true} : this.backdrop ? {art: "backdrop"} : {}) }), signal: request.signal })
        if (stale()) return
        if (response.status === 401) { this.stop(); this.unauthorized(); return }
        if (response.status === 429) { busy = true; failure = "Preview is busy. Retrying automatically…"; throw new Error() }
        if (response.status === 204 && digest) {
          cachedSheet.key = item.renderKey
          this.failures = 0
          this.publish({ status: "ready", error: "", denied: false, url: cachedSheet.url, sprites: cachedSheet.sprites,
            scene: item.scene, profile: item.profile })
          return
        }
        if (!response.ok) {
          forbidden = response.status === 403
          const detail = await response.json().catch(() => null)
          denied = forbidden && detail?.code === "park_required"
          if (typeof detail?.error === "string" && detail.error) failure = detail.error
          throw new Error()
        }
        if (!response.headers.get("Content-Type")?.toLowerCase().startsWith("image/png")) throw new Error("Preview is unavailable. Reconnecting automatically…")
        const blob = await response.blob()
        if (stale()) return
        if (!blob.size || blob.size > 4 * 1024 * 1024) throw new Error("Preview is unavailable. Reconnecting automatically…")
        const art = response.headers.get("X-Widget-Art")
        const sprites = this.art ? await widgetArtMetadata(blob, art) : null
        if (sprites?.sprites.current_speed) sprites.sprites.current_speed.displayMode = speedDisplay(item.document)
        if (stale()) return
        const newDigest = slot && response.headers.get("X-Widget-Digest")
        if (newDigest) {
          blob.arrayBuffer().then(png => this.store.save(slot, { digest: newDigest, art, png, displayMode: sprites?.sprites.current_speed?.displayMode })).catch(() => {})
        }
        const cached = this.art || this.backdrop
        const previousUrl = cached ? this.artCache.get(cacheKey)?.url : this.currentUrl
        this.currentUrl = this.urls.createObjectURL(blob)
        if (cached) {
          this.artCache.set(cacheKey, { key: item.renderKey, digest: newDigest, url: this.currentUrl, sprites, scene: item.scene })
          this.latestArt.set(item.profile, cacheKey)
        }
        this.failures = 0
        this.publish({ status: "ready", error: "", denied: false, url: this.currentUrl, scene: item.scene, profile: item.profile, ...(this.art ? {sprites} : {}) })
        if (previousUrl) this.urls.revokeObjectURL(previousUrl)
      } finally {
        // Hold the queue until the device answers, so the other feed is not turned away as busy.
        if (held) this.queue.release()
      }
    })()
    work.catch(() => {})  // A cancelled request settles after the race below has moved on.
    try {
      await Promise.race([aborted, work])
    } catch {
      if (this.active && item.version === this.version) {
        this.inputKey = null
        this.failures = forbidden ? 2 : this.failures + 1
        if (forbidden && (this.art || this.backdrop)) this.clearImage()
        // Art and backdrop retry promptly, as does any feed turned away by a busy renderer; real outages back off.
        const recovering = (this.art || this.backdrop || busy) && this.failures < 2
        this.publish({ status: recovering ? "updating" : "unavailable", error: recovering ? "" : failure, denied })
        this.timer = this.later(() => { this.timer = null; this.retry() }, recovering ? 600 : 5000)
      }
    } finally {
      if (timeout !== null) this.cancelTimer(timeout)
      request.signal.removeEventListener("abort", rejectAborted)
      if (this.request === request) this.request = null
      if (this.active && this.pending && this.timer === null) this.dispatch()
    }
  }
}
