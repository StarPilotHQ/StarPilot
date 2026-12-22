import { WikiHelp } from './wiki-help.js'
import { GxSaveDialog } from "./dialog.js"
import { GxState } from "./state.js"
import { GxNotice } from "./notice.js"
import { reactive } from "../vendor/vue/vue.esm-browser.js"
import { mountCameraEditor, drawCameraFrame, cameraEditorLifecycle, CameraSnapshotStatus, CameraEditorSettings } from "./camera-editor.js"
import { supportedCameraFormat } from "./camera-geometry.js"
import { whiteBalancePref } from "./white-balance.js"
import { BluetoothNotice, bluetoothConnection } from "./bluetooth-notice.js"
import { SettingsFeed, isPipCropRow, settingsBusy } from "./settings.js"
import { displayPoint, FORMATS, maskDraft, sourcePoint } from "./pip-geometry.js"
import { sliderFill } from "./slider.js"

const SIDES = [
  { key: "centerRight", label: "Left camera", color: "#5ee5ee" },
  { key: "centerLeft", label: "Right camera", color: "#ffb865" },
]

export const PipPage = {
  name: "PipPage",
  components: { WikiHelp, GxSaveDialog, GxState, GxNotice, BluetoothNotice, CameraEditorSettings, CameraSnapshotStatus },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    go: { type: Function, required: true } },
  setup(props) {
    const state = reactive({ status: "idle", data: null, pending: null, error: "", width: 1928, height: 1208,
      cropSize: 580, centerLeft: null, centerRight: null, invert: null, activeSide: "centerRight",
      localNote: "", cameraWarming: false, cameraError: "", imageName: "", reviewing: false })
    let lastEditor = null
    const feed = new SettingsFeed({ unauthorized: props.unauthorized, publish: (update) => {
      Object.assign(state, update)
      if (update.status === "ready" && update.data?.view && JSON.stringify(update.data.editor) !== lastEditor) {
        lastEditor = JSON.stringify(update.data.editor)
        const editor = update.data.editor
        if (editor) {
          state.width = editor.width
          state.height = editor.height
          state.cropSize = editor.cropSize
          state.centerLeft = editor.centerLeft === null ? null : [...editor.centerLeft]
          state.centerRight = editor.centerRight === null ? null : [...editor.centerRight]
          state.invert = editor.invert
          state.localNote = ""
        } else {
          state.invert = null
          state.localNote = "Restore the invalid saved crop or mirror choice before editing."
        }
      }
    } })
    return { state, feed, FORMATS, SIDES, bluetooth: bluetoothConnection(), pref: whiteBalancePref }
  },
  mounted() {
    mountCameraEditor(this, "pip")
  },
  ...cameraEditorLifecycle,
  computed: {
    controls() { return (this.state.data?.rows || []).map((row, index) => ({ row, index }))
      .filter(({ row }) => !isPipCropRow(row)) },
    busy() { return settingsBusy(this.state) },
    editable() { return !!this.state.imageName && this.mode === "local" && !!this.state.data?.parked && this.state.data?.editorRow >= 0 &&
      !!this.state.data.rows[this.state.data.editorRow]?.available && !this.state.error && typeof this.state.invert === "boolean" &&
      supportedCameraFormat(this.state.width, this.state.height) },
    canEdit() { return this.editable && !this.busy && this.state.status === "ready" },
    cropLimit() {
      const frame = Math.min(this.state.width, this.state.height)
      const centers = [this.state.centerLeft, this.state.centerRight].filter(Boolean)
      const fromCenters = centers.map(([x, y]) => 2 * Math.min(x, this.state.width - x, y, this.state.height - y))
      return Math.max(20, Math.floor(Math.min(frame, ...fromCenters)))
    },
  },
  methods: {
    sliderFill,
    pointerDown(event) {
      if (!this.canEdit) return
      const canvas = this.$refs.canvas
      const point = sourcePoint(event.clientX, event.clientY, canvas.getBoundingClientRect(), this.state.width, this.state.height, this.state.invert)
      if (!point) return
      const tolerance = 16 * this.state.width / canvas.getBoundingClientRect().width
      const side = SIDES.find(side => this.state[side.key] && Math.hypot(point[0] - this.state[side.key][0], point[1] - this.state[side.key][1]) <= this.state.cropSize / 2 + tolerance)
      if (side) this.state.activeSide = side.key
      const center = this.state[this.state.activeSide]
      this._gesture = { pointerId: event.pointerId, resize: !!center && Math.abs(Math.hypot(point[0] - center[0], point[1] - center[1]) - this.state.cropSize / 2) <= tolerance }
      canvas.setPointerCapture(event.pointerId)
      this.pointerMove(event)
    },
    pointerMove(event) {
      if (!this._gesture || this._gesture.pointerId !== event.pointerId || !this.canEdit) return
      if (!this._gesture.resize) { this.place(event); return }
      const point = sourcePoint(event.clientX, event.clientY, this.$refs.canvas.getBoundingClientRect(), this.state.width, this.state.height, this.state.invert)
      const center = this.state[this.state.activeSide]
      if (point && center) this.resizeCrop(Math.round(2 * Math.hypot(point[0] - center[0], point[1] - center[1])))
    },
    pointerUp() { this._gesture = null },
    choose(side) { if (this.canEdit) this.state.activeSide = side },
    place(event) {
      if (!this.canEdit) return
      const canvas = this.$refs.canvas
      const point = sourcePoint(event.clientX, event.clientY, canvas?.getBoundingClientRect(),
                                this.state.width, this.state.height, this.state.invert)
      if (!point) return
      const nextLeft = this.state.activeSide === "centerLeft" ? point : this.state.centerLeft
      const nextRight = this.state.activeSide === "centerRight" ? point : this.state.centerRight
      if (!maskDraft(this.state.width, this.state.height, this.state.cropSize, nextLeft, nextRight)) {
        this.state.localNote = "Place the center far enough from the frame edge for the whole crop."
        return
      }
      this.state.centerLeft = nextLeft
      this.state.centerRight = nextRight
      this.state.localNote = "Draft only; review both centers and crop size before saving."
      this.redraw()
    },
    clear(side) {
      if (!this.canEdit) return
      this.state[side] = null
      this.redraw()
    },
    resizeCrop(value) {
      if (!this.canEdit || !Number.isFinite(value)) return
      value = Math.round(value)
      if (this.state.centerLeft || this.state.centerRight) {
        if (!maskDraft(this.state.width, this.state.height, value, this.state.centerLeft, this.state.centerRight)) {
          this.state.localNote = "That crop size would cross the image edge or leave no configured side."
          return
        }
      } else if (value < 20 || value > Math.min(this.state.width, this.state.height)) return
      this.state.cropSize = value
      this.state.localNote = "Draft only; review both centers and crop size before saving."
      this.redraw()
    },
    async saveCrop() {
      if (!this.canEdit) return
      const draft = maskDraft(this.state.width, this.state.height, this.state.cropSize,
                              this.state.centerLeft, this.state.centerRight)
      if (!draft) { this.state.localNote = "Keep at least one complete crop inside the image."; return }
      this.state.reviewing = true
      try { await this.feed.preview(this.state.data.editorRow, 0, draft) }
      finally { this.state.reviewing = false }
    },
    redraw() {
      const frame = drawCameraFrame(this.$refs.canvas, this.state, this.liveCamera?.image, this.state.invert)
      if (!frame) return
      const { ctx, width: w, height: h } = frame
      if (!this.liveCamera?.image) {
        ctx.strokeStyle = "#38404e"
        ctx.beginPath(); ctx.moveTo(w / 2, 0); ctx.lineTo(w / 2, h); ctx.stroke()
      }
      for (const side of SIDES) {
        const center = this.state[side.key]
        if (!center) continue
        const [x, y] = displayPoint(center, w, this.state.invert)
        const half = this.state.cropSize / 2
        ctx.strokeStyle = side.color
        ctx.lineWidth = Math.max(2, w / 640)
        ctx.beginPath(); ctx.arc(x, y, half, 0, Math.PI * 2); ctx.stroke()
        ctx.beginPath(); ctx.arc(x + half, y, Math.max(6, w / 160), 0, Math.PI * 2); ctx.fillStyle = side.color; ctx.fill()
        ctx.beginPath(); ctx.arc(x, y, Math.max(4, w / 320), 0, Math.PI * 2); ctx.fillStyle = side.color; ctx.fill()
      }
    },
  },
  template: `
    <section class="gx-settings gx-pip" aria-label="Adj Spot Camera & Preview saved settings" :inert="busy" :aria-busy="busy || undefined">
      <header class="gx-settings__header gx-page-header"><div><h1>Adj Spot Camera</h1>
        <p>Shows a close-up of the cabin window as you drive. Whether it appears on your turn signal or when a car is in your blind spot depends on your settings. Choose which window each side covers and how much to zoom in.</p></div>
        <div class="gx-actions"><WikiHelp path="/cameras/pip" />
          <button type="button" class="gx-btn gx-btn--tonal" :disabled="bluetooth || state.cameraWarming" @click="liveCamera.refresh()"><i class="bi bi-camera" aria-hidden="true"></i> Take new snapshot</button><button type="button" class="gx-btn gx-btn--tonal" title="Position Adj Spot Cameras" @click="go('/theme_maker')"><i class="bi bi-layout-wtf" aria-hidden="true"></i> Screen layout</button></div></header>
      <GxState v-if="mode !== 'local'">Local saved settings are unavailable in preview.</GxState>
      <template v-else>
        <GxNotice v-if="state.data && !state.data.parked" tone="warn">Turn the vehicle off to change these settings.</GxNotice>
        <GxState v-if="state.status === 'loading'" loading>Reading Adj Spot Camera preferences and crop positions…</GxState>
        <GxNotice tone="danger" v-else-if="state.status === 'unavailable' && !state.error">The device could not read Adj Spot Camera preferences or crop positions. Reconnecting automatically…</GxNotice>
        <GxNotice tone="danger" v-if="state.error">{{ state.error }}</GxNotice>
        <BluetoothNotice v-if="bluetooth" feature="Cabin camera preview">Saved settings remain available.</BluetoothNotice>
        <GxNotice tone="danger" v-else-if="state.cameraError">{{ state.cameraError }}</GxNotice>
        <div v-if="state.data" class="gx-settings__body">
          <CameraEditorSettings :state="state" :controls="controls" :feed="feed" />
          <section class="gx-card gx-vasm__editor gx-card--flush-header" aria-label="Adj Spot Camera crop editor">
            <div class="gx-section__header"><i class="bi bi-crop" aria-hidden="true"></i><span class="gx-section__title">Camera Crop</span></div>
            <p class="gx-note">Drag a circle onto the cabin window you want to watch. Both crops share one size.</p>
            <CameraSnapshotStatus v-if="!bluetooth" :state="state" />
            <div class="gx-actions">
              <button v-for="side in SIDES" :key="side.key" type="button" class="gx-btn gx-btn--tonal" :disabled="!editable" :aria-pressed="state.activeSide === side.key" :aria-label="side.label" @click="choose(side.key)">{{ side.key === "centerRight" ? "Left" : "Right" }}</button>
              <button type="button" class="gx-icon-btn" :disabled="!editable || !state[state.activeSide]" aria-label="Clear selected camera crop" title="Clear selected crop" @click="clear(state.activeSide)"><i class="bi bi-eraser"></i></button>
              <button type="button" class="gx-btn" :disabled="!editable" aria-label="Save Crop" @click="saveCrop">Save</button>
            </div>
            <canvas ref="canvas" class="gx-vasm__canvas" :aria-label="'Cabin source crop canvas, editing ' + (state.activeSide === 'centerRight' ? 'vehicle left' : 'vehicle right')" @pointerdown="pointerDown" @pointermove="pointerMove" @pointerup="pointerUp" @pointercancel="pointerUp" @lostpointercapture="pointerUp"></canvas>
            <label class="gx-slider-row"><span class="gx-row__label">Crop size <span class="gx-row__value">{{ state.cropSize }} px</span></span>
              <input type="range" class="gx-slider" :style="sliderFill(state.cropSize, 20, cropLimit)" min="20" :max="cropLimit" step="1" :value="state.cropSize" :disabled="!editable" aria-label="Camera crop size" @input="resizeCrop(Number($event.target.value))"></label>
            <p v-if="state.localNote" class="gx-note" role="status">{{ state.localNote }}</p>
          </section>
        </div>
        <GxSaveDialog v-if="state.pending" labelledby="gx-pip-confirm-title" title="Save changes?" :question="state.pending.question" @cancel="feed.cancel()" @save="feed.confirm()" />
      </template>
    </section>`,
}
