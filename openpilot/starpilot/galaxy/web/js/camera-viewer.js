import { markRaw } from "../vendor/vue/vue.esm-browser.js"
import { GxNotice } from "./notice.js"
import { GxState } from "./state.js"
import { recordingUrl } from "./recording-data.js"
import { PATH_LABELS } from "./live-camera.js"
import { ReplayChannel, loadFootage } from "./replay-channel.js"

export const CameraViewer = {
  components: { GxNotice, GxState },
  props: { segment: { type: Object, required: true }, camera: { type: String, required: true },
    unauthorized: { type: Function, required: true }, remote: { type: Boolean, default: false }, lan: Boolean },
  emits: ["ended"],
  data: () => ({ generation: 0, error: "", hidden: globalThis.document?.hidden === true,
    started: false, blobUrl: null, loading: null, videoPath: "", relayError: "" }),
  computed: {
    source() { return (this.remote || !this.hidden) && this.segment.files[this.camera] ? this.segment.segmentName + "/" + this.camera : null },
    url() { return !this.source ? null : this.remote ? this.blobUrl : recordingUrl(this.segment.segmentName, this.camera) },
    pathLabel() { return PATH_LABELS[this.videoPath] || "" },
    loadingLabel() { return this.loading?.size ? "Loading footage · " + Math.floor(this.loading.received * 100 / this.loading.size) + "%" : "Loading footage…" },
  },
  watch: {
    source() { this.retire(); if (this.remote && this.started && this.source) this.loadRemote() },
    hidden(hidden) { if (hidden) this.pause() },
  },
  mounted() {
    this.visibility = () => { this.hidden = document.hidden }
    document.addEventListener("visibilitychange", this.visibility)
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.retire(); this.channel?.close() },
  methods: {
    pause() { this.$refs.video?.pause() },
    retire() {
      this.generation++
      this.sessionProbe?.abort(); this.sessionProbe = null
      this.remoteLoad?.abort(); this.remoteLoad = null
      this.pause(); this.$refs.video?.removeAttribute("src"); this.$refs.video?.load()
      if (this.blobUrl) URL.revokeObjectURL(this.blobUrl)
      this.blobUrl = this.loading = null
      this.error = this.relayError = ""
    },
    async loadRemote() {
      this.retire()
      this.started = true
      const generation = this.generation, segment = this.segment.segmentName, camera = this.camera
      const controller = this.remoteLoad = new AbortController()
      this.channel ||= markRaw(new ReplayChannel({ lan: this.lan, publish: update => Object.assign(this.$data, update) }))
      this.loading = { received: 0, size: 0 }
      try {
        const blob = await loadFootage(this.channel, segment, camera, { signal: controller.signal,
          progress: (received, size) => { if (generation === this.generation) this.loading = { received, size } } })
        if (generation === this.generation) { this.loading = null; this.blobUrl = URL.createObjectURL(blob) }
      } catch (error) {
        if (generation !== this.generation || controller.signal.aborted) return
        this.loading = null
        if (error.status === 401) { this.retire(); this.unauthorized(); return }
        this.error = error.message || "Footage could not load. Try again."
      } finally { if (this.remoteLoad === controller) this.remoteLoad = null }
    },
    async videoError(event) {
      if (!this.url || event.currentTarget !== this.$refs.video ||
          Number(event.currentTarget.dataset.playerGeneration) !== this.generation) return
      const generation = this.generation
      this.error = "This camera recording could not play in this browser. Download the video to watch it in a compatible player."
      const controller = new AbortController()
      this.sessionProbe?.abort()
      this.sessionProbe = controller
      const deadline = setTimeout(() => controller.abort(), 4000)
      let revoke = false
      try {
        const response = await fetch("./api/auth/session", { credentials: "same-origin", cache: "no-store", signal: controller.signal })
        if (!this.url || generation !== this.generation || controller.signal.aborted) return
        const state = await response.json()
        if (!this.url || generation !== this.generation || controller.signal.aborted) return
        revoke = response.status === 401 || state.authenticated === false
      } catch { /* A media or session request may fail; keep the explicit playback error. */ }
      finally { clearTimeout(deadline); if (this.sessionProbe === controller) this.sessionProbe = null }
      if (revoke && this.url && generation === this.generation) { this.retire(); this.unauthorized() }
    },
  },
  template: `<div class="gx-route-workspace__camera">
    <video v-if="url" :key="generation" ref="video" :data-player-generation="generation" controls playsinline autoplay preload="metadata" :src="url" aria-label="Recorded camera footage" @error="videoError($event)" @ended="$emit('ended')"></video>
    <GxState v-else-if="remote && source && loading" class="gx-route-workspace__empty" loading>{{ loadingLabel }}</GxState>
    <GxState v-else-if="remote && source" class="gx-route-workspace__empty" :tone="error && !relayError ? 'danger' : 'info'">
      {{ relayError || error || "Footage loads from the comma, directly or through your Cloudflare relay." }}
      <template #actions>
        <button class="gx-btn gx-btn--tonal" type="button" @click="loadRemote">{{ error || relayError ? 'Try again' : 'Play footage' }}</button>
        <a v-if="relayError" class="gx-btn gx-btn--tonal" href="#/cameras/live">Relay settings</a>
      </template>
    </GxState>
    <GxState v-else class="gx-route-workspace__empty">{{ hidden ? 'Playback paused while Galaxy is in the background.' : 'This camera is not saved for this segment. Choose another camera or segment.' }}</GxState>
    <span v-if="remote && pathLabel && (url || loading)" class="gx-starport-pill gx-starport-pill--ready gx-live__badge gx-video-path gx-pill gx-pill--dot" role="status">{{ pathLabel }}</span>
    <GxNotice v-if="error && (!remote || url)" tone="danger">{{ error }}</GxNotice>
  </div>`,
}
