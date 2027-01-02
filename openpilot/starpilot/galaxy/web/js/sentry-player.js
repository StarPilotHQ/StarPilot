import { markRaw } from "../vendor/vue/vue.esm-browser.js"
import { ClipStream, clipLayout } from "./clip-stream.js"
import { GxIconButton } from "./icon-button.js"
import { replayTime } from "./replay.js"
import { GxDialog } from "./dialog.js"
import { PATH_LABELS } from "./live-camera.js"
import { ReplayChannel, loadFootage } from "./replay-channel.js"

const CONTROLS_MS = 1500
export const cameraName = camera => camera === "cabin" ? "Cabin" : "Road"
export const imageUrl = (event, camera) => "./api/sentry/image/" + event.eventId + "/" + camera
export const clipUrl = (event, camera) => "./api/sentry/" + (event.media[camera] === "mp4" ? "video/" : "clip/") + event.eventId + "/" + camera
export const clipName = (event, camera) => event.eventId + "-" + camera + "." + event.media[camera]
export const playable = event => ["wide", "cabin"].filter(camera => event.media?.[camera] === "mp4")

// Plays one event's saved clips. Away from the comma's network they arrive over the video channel, never the Galaxy tunnel.
export const SentryPlayer = {
  name: "SentryPlayer",
  components: { GxDialog, GxIconButton },
  props: { event: { type: Object, required: true }, title: { type: String, required: true }, time: { type: String, required: true },
    initialCamera: { type: String, required: true }, remote: Boolean, unauthorized: { type: Function, required: true } },
  emits: ["close"],
  data() {
    return { generation: 0, camera: this.initialCamera, src: "", waiting: true, error: "", relayError: "", loading: null, paused: true, position: 0, length: 0, scrub: null, controls: true, videoPath: "", blobs: {} }
  },
  computed: {
    cameras() { return ["wide", "cabin"].filter(camera => playable(this.event).includes(camera) || this.event.recording?.includes(camera)) },
    poster() { return this.event.images?.includes(this.camera) ? imageUrl(this.event, this.camera) : undefined },
    saveUrl() { return this.remote ? this.blobs[this.camera] : clipUrl(this.event, this.camera) },
    problem() { return this.relayError || this.error },
    pathLabel() { return PATH_LABELS[this.videoPath] || "" },
    status() {
      if (this.src && !(this.loading?.received < this.loading?.size)) return "Loading clip…"
      return this.loading?.size ? "Loading clip · " + Math.floor(this.loading.received * 100 / this.loading.size) + "%" : "Connecting to the comma…"
    },
  },
  mounted() { this.start() },
  beforeUnmount() {
    this.retire()
    clearTimeout(this.hiding)
    this.channel?.close()
    for (const url of Object.values(this.blobs)) URL.revokeObjectURL(url)
  },
  methods: {
    cameraName, clipName, playable, replayTime,
    // Browsers keep downloading a removed video until its source is cleared.
    retire() {
      this.generation++  // A new key gives a retry of the same address a fresh video.
      this.request?.abort()
      this.request = null
      this.stream?.close()
      this.stream = null
      const video = this.$refs.video
      if (video) { video.pause(); video.removeAttribute("src"); video.load() }
      this.src = this.error = this.relayError = ""
      this.loading = this.scrub = null
      this.waiting = this.paused = true
      this.position = this.length = 0
      this.showControls()
    },
    // Controls stay up while paused or scrubbing and get out of the way soon after playback starts.
    showControls() {
      clearTimeout(this.hiding)
      this.controls = true
      if (!this.paused && this.scrub === null) this.hiding = setTimeout(() => { this.controls = false }, CONTROLS_MS)
    },
    sync(event) {
      const video = event.currentTarget
      if (video !== this.$refs.video) return
      this.position = video.currentTime
      this.length = Number.isFinite(video.duration) ? video.duration : 0
      if (this.paused !== video.paused) { this.paused = video.paused; this.showControls() }
    },
    togglePlay() {
      const video = this.$refs.video
      if (video.paused) video.play().catch(() => {})
      else video.pause()
    },
    tap(event) {
      if (event.pointerType === "mouse") { if (event.button === 0) this.togglePlay() }
      else if (this.controls && !this.paused) { clearTimeout(this.hiding); this.controls = false }
      else this.showControls()
    },
    preview(event) { this.scrub = Number(event.target.value); this.showControls() },
    seek(event) {
      this.$refs.video.currentTime = this.position = Number(event.target.value)
      this.scrub = null
      this.showControls()
    },
    fullscreen() {
      const { frame, video } = this.$refs
      if (document.fullscreenElement) document.exitFullscreen()
      else if (frame.requestFullscreen) frame.requestFullscreen().catch(() => {})
      else video.webkitEnterFullscreen?.()  // iPhone only opens the video itself.
    },
    choose(camera) {
      if (camera === this.camera) return
      this.camera = camera
      this.start()
    },
    start() {
      this.retire()
      if (!this.remote) this.src = clipUrl(this.event, this.camera)
      else if (this.blobs[this.camera]) this.src = this.blobs[this.camera]
      else return this.loadRemote()
    },
    async connect() {
      if (this.channel) return this.channel
      const probe = new ReplayChannel()
      let lan = false
      try { await probe.openPeer([], { probe: true }); lan = true }
      catch (error) { if (error.status === 401) throw error }
      finally { probe.close() }
      return markRaw(new ReplayChannel({ lan, publish: update => Object.assign(this.$data, update) }))
    },
    // Starts playing as soon as the clip's header is here; the rest follows while it plays.
    receive(received, size, part) {
      if (!this.loading) this.bytes = new Uint8Array(size)
      this.bytes.set(new Uint8Array(part), received - part.byteLength)
      if (!this.loading) {
        const layout = clipLayout(this.bytes.subarray(0, received))
        const stream = layout && ClipStream.open(layout, { video: () => this.$refs.video, failed: () => this.failed() })
        if (stream) { this.stream = markRaw(stream); this.src = stream.url }
      }
      this.loading = { received, size }
      this.stream?.receive(this.bytes, received)
    },
    async loadRemote() {
      const generation = this.generation, camera = this.camera
      const controller = this.request = new AbortController()
      try {
        const channel = await this.connect()
        if (generation !== this.generation) return
        this.channel = channel
        const clips = { footage: (...args) => channel.sentry(...args) }
        const blob = await loadFootage(clips, this.event.eventId, camera, { signal: controller.signal,
          progress: (received, size, part) => { if (generation === this.generation) this.receive(received, size, part) } })
        if (generation !== this.generation) return
        this.blobs[camera] = URL.createObjectURL(blob)
        if (!this.stream) this.src = this.blobs[camera]
      } catch (error) {
        if (generation !== this.generation || controller.signal.aborted) return
        // The viewer may have left the comma's network; trying again picks LAN or relay afresh.
        this.channel?.close()
        this.channel = null
        if (error.status === 401) { this.$emit("close"); this.unauthorized(); return }
        this.error = error.message || "This clip could not load."
      }
    },
    videoError(event) { if (event.currentTarget === this.$refs.video && this.src) this.failed() },
    failed() {
      this.request?.abort()
      this.error = "This clip could not play. Check the connection to the comma and try again."
    },
  },
  template: `<GxDialog labelledby="sentry-play-title" class="gx-sentry-photo" persistent @close="$emit('close')">
    <div class="gx-sentry-clip__head">
      <div><h3 id="sentry-play-title">{{ title }}</h3><p class="gx-note">{{ time }}</p></div>
      <button type="button" class="gx-icon-btn" aria-label="Close clip" @click="$emit('close')"><i class="bi bi-x-lg" aria-hidden="true"></i></button>
    </div>
    <div ref="frame" class="gx-live__frame gx-sentry-clip__frame" @pointermove="$event.pointerType === 'mouse' && showControls()">
      <video v-if="src" v-show="!problem" ref="video" :key="generation" :disableRemotePlayback="remote" playsinline muted autoplay preload="auto" :src="src" :poster="poster" :aria-label="cameraName(camera) + ' camera clip'"
        @waiting="waiting = true" @playing="waiting = false" @canplay="waiting = false" @timeupdate="stream?.pump(); sync($event)" @play="sync" @pause="sync" @ended="sync" @durationchange="sync" @pointerup="tap" @seeking="waiting = true; stream?.pump()" @seeked="waiting = false" @error="videoError"></video>
      <img v-else-if="poster && !problem" :src="poster" alt="" class="gx-media">
      <div v-if="problem" class="gx-live__placeholder" role="alert"><i class="bi bi-camera-video-off" aria-hidden="true"></i><span>{{ problem }}</span>
        <div class="gx-actions"><button type="button" class="gx-btn gx-btn--tonal" @click="start">Try again</button>
          <a v-if="relayError" class="gx-btn gx-btn--tonal" href="#/cameras/live">Relay settings</a></div></div>
      <div v-else-if="waiting" class="gx-sentry-clip__status" role="status"><span class="gx-spinner gx-spinner--lg" aria-hidden="true"></span>{{ status }}</div>
      <div v-if="src && !problem" class="gx-sentry-clip__controls" :class="{ 'is-hidden': !controls }">
        <GxIconButton :label="paused ? 'Play' : 'Pause'" :icon="paused ? 'bi-play-fill' : 'bi-pause-fill'" @click="togglePlay" />
        <span>{{ replayTime(scrub ?? position) }} / {{ replayTime(length) }}</span>
        <input type="range" aria-label="Clip position" :aria-valuetext="replayTime(scrub ?? position)" min="0" :max="length" step="0.1" :value="scrub ?? position" @input="preview" @change="seek" @pointercancel="scrub = null; showControls()">
        <GxIconButton label="Fullscreen video" icon="bi-fullscreen" @click="fullscreen" />
      </div>
      <span v-if="remote && pathLabel && !src && !problem" class="gx-live__badge gx-video-path gx-pill gx-pill--dot">{{ pathLabel }}</span>
    </div>
    <div class="gx-sentry-clip__bar">
      <div v-if="cameras.length > 1" class="gx-tabs gx-segmented" role="group" aria-label="Camera">
        <button v-for="option in cameras" :key="option" type="button" :aria-pressed="camera === option" :disabled="!playable(event).includes(option)" @click="choose(option)">
          {{ cameraName(option) }}{{ playable(event).includes(option) ? '' : ' · recording' }}</button></div>
      <span v-else class="gx-note">{{ cameraName(camera) }} camera</span>
      <a v-if="saveUrl" class="gx-btn gx-btn--tonal" :href="saveUrl" :download="clipName(event, camera)" :aria-label="'Save ' + cameraName(camera) + ' clip'"><i class="bi bi-download" aria-hidden="true"></i>Save</a>
    </div>
  </GxDialog>`,
}
