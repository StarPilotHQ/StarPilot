import { LiveCameraPreview } from "./cameras.js"
import { GalaxySettingRow } from "./galaxy-setting-row.js"
import { supportedCameraFormat } from "./camera-geometry.js"

// Both camera editors use the same snapshot lifecycle and frame rendering.
export function mountCameraEditor(page, settingsPage) {
  page.pref.load()
  page._dragIndex = -1
  page._dragSide = null
  page.liveCamera = new LiveCameraPreview({
    unauthorized: page.unauthorized, enabled: () => page.mode === "local",
    publish: update => Object.assign(page.state, update), redraw: () => page.redraw(),
  })
  if (page.mode === "local") page.feed.start(settingsPage)
  page.liveCamera.start()
  page.$nextTick(() => page.redraw())
}

export function drawCameraFrame(canvas, { width, height }, image, mirrored) {
  if (!canvas || !supportedCameraFormat(width, height)) return null
  if (canvas.width !== width) canvas.width = width
  if (canvas.height !== height) canvas.height = height
  const ctx = canvas.getContext("2d")
  if (!ctx) return null
  ctx.fillStyle = "#151821"
  ctx.fillRect(0, 0, width, height)
  if (image) {
    if (mirrored) {
      ctx.save()
      ctx.translate(width, 0)
      ctx.scale(-1, 1)
    }
    ctx.drawImage(image, 0, 0, width, height)
    if (mirrored) ctx.restore()
  }
  return { ctx, width, height }
}


export const cameraEditorLifecycle = {
  updated() { this.$nextTick(() => this.redraw()) },
  beforeUnmount() { this.liveCamera.stop(); this.feed.stop() },
  watch: { "pref.on"() { this.liveCamera?.refresh() } },
}

export const CameraSnapshotStatus = {
  props: { state: { type: Object, required: true } },
  template: `<p class="gx-note gx-camera-status" role="status">{{ state.cameraWarming ? "Warming up the camera · about 10 seconds…" : state.imageName ? "Snapshot ready" : "Take a cabin snapshot while parked." }}</p>`,
}

export const CameraEditorSettings = {
  components: { GalaxySettingRow },
  props: {
    state: { type: Object, required: true },
    controls: { type: Array, required: true },
    feed: { type: Object, required: true },
  },
  template: `<section class="gx-card gx-settings__section" aria-label="Saved settings">
    <GalaxySettingRow v-for="{ row, index } in controls" :key="state.data.page + ':' + index" :row="row" :index="index"
      :busy="state.status !== 'ready' || state.reviewing || !!state.pending" :disabled="!state.data.parked || !!state.error"
      :save-value="(index, value) => feed.previewValue(index, value)"
      @review="(index, direction) => feed.preview(index, direction)" @reset-default="index => feed.resetDefault(index)" />
  </section>`,
}
