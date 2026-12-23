import { WikiHelp } from './wiki-help.js'
import { GxSaveDialog } from "./dialog.js"
import { GxState } from "./state.js"
import { reactive } from "../vendor/vue/vue.esm-browser.js"
import { SettingsFeed, settingsBusy } from "./settings.js"
import { mountCameraEditor, drawCameraFrame, cameraEditorLifecycle, CameraSnapshotStatus, CameraEditorSettings } from "./camera-editor.js"
import { supportedCameraFormat } from "./camera-geometry.js"
import { whiteBalancePref } from "./white-balance.js"
import { GxNotice } from "./notice.js"
import { BluetoothNotice, bluetoothConnection } from "./bluetooth-notice.js"
import { FORMATS, annotationDraft, displaySide, sourcePoint } from "./vasm-geometry.js"

export const VasmPage = {
  name: "VasmPage",
  components: { WikiHelp, GxSaveDialog, GxState, CameraEditorSettings, CameraSnapshotStatus, GxNotice, BluetoothNotice },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    go: { type: Function, required: true } },
  setup(props) {
    const state = reactive({ status: "idle", data: null, pending: null, error: "", width: 1928, height: 1208,
      cameraLeft: [], cameraRight: [], activeSide: "cameraRight", localNote: "", cameraError: "", imageName: "", reviewing: false })
    let lastEditor = null
    const feed = new SettingsFeed({ unauthorized: props.unauthorized, publish: (update) => {
      Object.assign(state, update)
      if (update.status === "ready" && update.data?.view && JSON.stringify(update.data.editor) !== lastEditor) {
        lastEditor = JSON.stringify(update.data.editor)
        const editor = update.data.editor
        if (!editor || !Array.isArray(editor.cameraLeft) || !Array.isArray(editor.cameraRight)) {
          state.localNote = "Camera regions are unavailable. Restore the saved settings before editing."
          return
        }
        state.width = editor.width
        state.height = editor.height
        state.cameraLeft = editor.cameraLeft.map((point) => [...point])
        state.cameraRight = editor.cameraRight.map((point) => [...point])
        state.localNote = supportedCameraFormat(editor.width, editor.height) ? "" :
          "This saved camera size cannot be edited here. Choose a supported size and redraw the regions."
      }
    } })
    return { state, feed, FORMATS, displaySide, bluetooth: bluetoothConnection(), pref: whiteBalancePref }
  },
  mounted() {
    mountCameraEditor(this, "vasm")
  },
  ...cameraEditorLifecycle,
  computed: {
    controls() { return (this.state.data?.rows || []).map((row, index) => ({ row, index }))
      .filter(({ index }) => index !== this.state.data?.editorRow && !["Saved spot-monitor settings"].includes(this.state.data.rows[index].label)) },
    busy() { return settingsBusy(this.state) },
    editable() { return this.mode === "local" && !!this.state.data?.parked && this.state.data?.editorRow >= 0 &&
      !!this.state.data.rows[this.state.data.editorRow]?.available && !this.state.error },
    canEdit() { return this.editable && !this.busy && this.state.status === "ready" },
    drawable() { return this.editable && this.supportedFormat && !!this.state.imageName },
    supportedFormat() { return supportedCameraFormat(this.state.width, this.state.height) },
    canDraw() { return this.canEdit && this.supportedFormat && !!this.state.imageName },
  },
  methods: {
    point(event) {
      const canvas = this.$refs.canvas
      return canvas ? sourcePoint(event.clientX, event.clientY, canvas.getBoundingClientRect(),
                                  this.state.width, this.state.height) : null
    },
    pointerDown(event) {
      if (!this.canDraw || !this.state.activeSide) return
      const point = this.point(event)
      if (!point) return
      const side = this.state.activeSide
      const points = this.state[side]
      const rect = this.$refs.canvas.getBoundingClientRect()
      const radius = 16 * this.state.width / rect.width
      const index = points.findIndex(([x, y]) => Math.hypot(x - point[0], y - point[1]) <= radius)
      if (index >= 0) {
        this._dragIndex = index
        this._dragSide = side
        event.currentTarget.setPointerCapture?.(event.pointerId)
      } else if (points.length < 32) {
        this.state[side] = [...points, point]
        this.state.localNote = "Draft only; review the regions before saving."
      } else this.state.localNote = "Each side allows at most 32 vertices."
      this.redraw()
    },
    pointerMove(event) {
      if (this._dragIndex < 0 || !this._dragSide) return
      if (!this.canDraw) { this._dragIndex = -1; this._dragSide = null; return }
      const point = this.point(event)
      if (!point) return
      const points = [...this.state[this._dragSide]]
      points[this._dragIndex] = point
      this.state[this._dragSide] = points
      this.redraw()
    },
    pointerUp(event) {
      this._dragIndex = -1
      this._dragSide = null
      if (event.currentTarget.hasPointerCapture?.(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
    },
    undo(side) {
      this.state[side] = this.state[side].slice(0, -1)
      this.redraw()
    },
    clear(side) {
      this.state[side] = []
      this.redraw()
    },
    async saveRegions() {
      if (!this.canDraw) return
      const draft = annotationDraft(this.state.width, this.state.height,
                                    this.state.cameraLeft, this.state.cameraRight)
      if (!draft) {
        this.state.localNote = "Draw 3–32 vertices around at least one window. Regions cannot cross or leave the frame."
        return
      }
      this.state.localNote = ""
      this.state.reviewing = true
      try {
        await this.feed.preview(this.state.data.editorRow, 0, draft)
      } finally {
        this.state.reviewing = false
      }
    },
    redraw() {
      const frame = drawCameraFrame(this.$refs.canvas, this.state, this.liveCamera?.image, true)
      if (!frame) return
      const { ctx, width: w } = frame
      for (const [side, color] of [["cameraRight", "#5ee5ee"], ["cameraLeft", "#ffb865"]]) {
        const points = this.state[side]
        if (!points.length) continue
        ctx.beginPath()
        ctx.moveTo(w - points[0][0], points[0][1])
        for (const [x, y] of points.slice(1)) ctx.lineTo(w - x, y)
        if (points.length >= 3) ctx.closePath()
        ctx.lineWidth = Math.max(2, w / 640)
        ctx.strokeStyle = color
        ctx.fillStyle = side === "cameraRight" ? "#5ee5ee38" : "#ffb86538"
        if (points.length >= 3) ctx.fill()
        ctx.stroke()
        for (const [x, y] of points) {
          ctx.beginPath()
          ctx.arc(w - x, y, Math.max(5, w / 320), 0, Math.PI * 2)
          ctx.fillStyle = color
          ctx.fill()
        }
      }
    },
  },
  template: `
    <section class="gx-settings gx-vasm" aria-label="V-ASM saved settings" :inert="busy" :aria-busy="busy || undefined">
      <header class="gx-settings__header gx-page-header"><div><h1>V-ASM Spot Monitoring</h1>
        <p>Highlight the side windows a driver would check in the cabin camera, and tune visual spot-monitoring options.</p></div>
        <div class="gx-actions"><WikiHelp path="/cameras/vasm" />
          <button type="button" class="gx-btn gx-btn--tonal" :disabled="bluetooth || state.cameraWarming" @click="liveCamera.refresh()"><i class="bi bi-camera" aria-hidden="true"></i> Take new snapshot</button></div></header>
      <GxNotice v-if="mode === 'local' && state.data && !state.data.parked" tone="warn">Turn the vehicle off to change these settings.</GxNotice>
      <GxState v-if="mode !== 'local'">Local saved settings are unavailable in preview.</GxState>
      <template v-else>
        <GxState v-if="state.status === 'loading'" loading>Reading camera regions and spot-monitoring preferences…</GxState>
        <GxNotice tone="danger" v-else-if="state.status === 'unavailable' && !state.error">The device could not read camera regions or spot-monitoring preferences. Reconnecting automatically…</GxNotice>
        <GxNotice tone="danger" v-if="state.error">{{ state.error }}</GxNotice>
        <BluetoothNotice v-if="bluetooth" feature="Cabin camera preview">Saved settings remain available.</BluetoothNotice>
        <GxNotice tone="danger" v-else-if="state.cameraError">{{ state.cameraError }}</GxNotice>
        <div v-if="state.data" class="gx-settings__body">
          <CameraEditorSettings :state="state" :controls="controls" :feed="feed" />
          <section class="gx-card gx-vasm__editor gx-card--flush-header" aria-label="Camera window region editor">
            <div class="gx-section__header"><i class="bi bi-bounding-box" aria-hidden="true"></i><span class="gx-section__title">Camera Window Regions</span></div>
            <p>The display is mirrored: vehicle left is camera right; vehicle right is camera left. Trace visible side glass, leaving pillars and interior out.</p>
            <CameraSnapshotStatus v-if="!bluetooth" :state="state" />
            <div class="gx-actions">
              <button v-for="side in ['cameraRight', 'cameraLeft']" :key="side" type="button" class="gx-btn gx-btn--tonal" :aria-pressed="state.activeSide === side" :disabled="!drawable" :aria-label="displaySide(side)" @click="state.activeSide=side">{{ side === 'cameraRight' ? 'Left' : 'Right' }}</button>
              <button type="button" class="gx-icon-btn" :disabled="!drawable || !state[state.activeSide]?.length" aria-label="Undo last region point" title="Undo last point" @click="undo(state.activeSide)"><i class="bi bi-arrow-counterclockwise"></i></button>
              <button type="button" class="gx-icon-btn" :disabled="!drawable || !state[state.activeSide]?.length" aria-label="Clear selected window region" title="Clear region" @click="clear(state.activeSide)"><i class="bi bi-eraser"></i></button>
              <button type="button" class="gx-btn" :disabled="!drawable" aria-label="Save Regions" @click="saveRegions">Save</button>
            </div>
            <canvas ref="canvas" class="gx-vasm__canvas" :aria-label="'Mirrored camera window canvas, editing ' + displaySide(state.activeSide)"
              @pointerdown="pointerDown" @pointermove="pointerMove" @pointerup="pointerUp" @pointercancel="pointerUp"></canvas>
            <p v-if="state.localNote" class="gx-note" role="status">{{ state.localNote }}</p>
            <p class="gx-note">A saved choice alone does not activate monitoring.</p>
          </section>
        </div>
        <GxSaveDialog v-if="state.pending" labelledby="gx-vasm-confirm-title" title="Save changes?" :question="state.pending.question" @cancel="feed.cancel()" @save="feed.confirm()" />
      </template>
    </section>`,
}
