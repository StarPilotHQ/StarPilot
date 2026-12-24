import { GxCollapse } from "./disclosure.js"
import { GxConfirmDialog } from "./dialog.js"
import { GxNotice } from "./notice.js"
import { requestJson } from "./startup.js"

export const MAX_FILE = 16 * 1024
const REFRESH_MS = 3000
const API = "./api/navigation/carplay"

export const validCarplay = (value) => !!value && typeof value.enabled === "boolean" && typeof value.running === "boolean" &&
  ["saved", "missing", "invalid"].includes(value.files) && typeof value.filesError === "string" && ["on", "starting", "off"].includes(value.hotspot) &&
  [value.now, value.lastConnection].every((record) => record === null || typeof record?.state === "string" && Array.isArray(record.stages) && Array.isArray(record.refused))

const LIVE = {
  starting: "Starting", stopped: "Stopped", noKey: "Waiting for the key and certificate", badKey: "The saved files can't be used",
  storageError: "The comma couldn't save its CarPlay identity", hotspotOff: "The comma hotspot is off", hotspotStarting: "Waiting for the comma hotspot",
  portBusy: "Another service is using the CarPlay port", bluetoothOff: "Bluetooth is off", bluetoothError: "Bluetooth had a problem. Trying again",
  noPhone: "No paired iPhone found", phoneAway: "The iPhone isn't answering. Trying again", phoneRefused: "The iPhone didn't offer CarPlay. Trying again",
  connecting: "Talking to the iPhone", joining: "Waiting for the iPhone to join the hotspot", connected: "Connected to the iPhone",
  disconnected: "The iPhone disconnected. Trying again",
}

export function base64(bytes) {
  let text = ""
  for (const byte of bytes) text += String.fromCharCode(byte)
  return btoa(text)
}

export function connectionLog(record) {
  if (!record) return ""
  const lines = [`Result: ${record.state}${record.detail ? ` (${record.detail})` : ""}`]
  if (record.sourceApp) lines.push(`App: ${record.sourceApp}`)
  if (typeof record.sourceSupportsGuidance === "boolean") lines.push(`App sends turns: ${record.sourceSupportsGuidance ? "yes" : "no"}`)
  for (const [seconds, name] of record.stages) lines.push(`${seconds}s  ${name}`)
  for (const row of record.refused) lines.push(`Refused on ${row.link}: ${row.parameters?.join(", ") || "unknown"}`)
  return lines.join("\n")
}

export const CarplayGuidance = {
  name: "CarplayGuidance",
  components: { GxCollapse, GxConfirmDialog, GxNotice },
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true }, go: { type: Function, default: null },
    phoneDirections: { type: Boolean, default: false }, step: { type: Number, default: 4 } },
  emits: ["use-phone"],
  data() { return { data: null, open: false, key: null, certificate: null, replacing: false, removing: false, busy: false, error: "", saved: false,
    timer: null, active: false, generation: 0 } },
  computed: {
    ready() { return this.data?.files === "saved" },
    available() { return this.mode === "local" && !!this.data && !this.busy },
    live() { return this.data?.enabled && this.data.running ? this.data.now : null },
    receiving() { return this.live?.state === "connected" },
    pill() {
      if (!this.data) return { label: "Loading…", tone: "" }
      if (!this.ready) return { label: this.data.files === "invalid" ? "Files need replacing" : "Needs two files", tone: "gx-starport-pill--soon" }
      if (!this.data.enabled) return { label: "Off", tone: "" }
      return this.receiving ? { label: "Connected", tone: "gx-starport-pill--ready" } : { label: "On, not connected", tone: "gx-starport-pill--soon" }
    },
    liveLabel() {
      if (!this.data?.enabled) return ""
      return this.live ? LIVE[this.live.state] || this.live.state : "Starting"
    },
    hotspotLabel() { return ({ on: "On", starting: "Starting", off: "Off" })[this.data?.hotspot] },
    log() { return connectionLog(this.live?.stages.length ? this.live : this.data?.lastConnection) },
  },
  mounted() {
    if (this.mode !== "local") return
    this.visibility = () => document.visibilityState === "hidden" ? this.stop() : this.start()
    document.addEventListener("visibilitychange", this.visibility)
    this.start()
  },
  beforeUnmount() { document.removeEventListener("visibilitychange", this.visibility); this.stop(); this.key = this.certificate = null },
  methods: {
    start() { if (!this.active) { this.active = true; this.refresh() } },
    stop() { this.active = false; this.generation++; clearTimeout(this.timer) },
    adopt(value) {
      if (!validCarplay(value)) throw new Error("CarPlay status could not be read.")
      this.data = value
    },
    async refresh() {
      clearTimeout(this.timer)
      const generation = ++this.generation
      try {
        const value = await requestJson(API)
        if (generation !== this.generation) return
        this.adopt(value)
      } catch (error) {
        if (generation !== this.generation) return
        if (error.status === 401) { this.stop(); this.unauthorized(); return }
        if (!this.data) this.error = error.message
      }
      if (this.active) this.timer = setTimeout(() => this.refresh(), REFRESH_MS)
    },
    async send(body) {
      if (!this.available) return false
      clearTimeout(this.timer)
      this.generation++
      this.busy = true
      this.error = ""
      this.saved = false
      try {
        this.adopt(await requestJson(API, { request: { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } }))
        return true
      } catch (error) {
        if (error.status === 401) { this.stop(); this.unauthorized() }
        else this.error = error.message
        return false
      } finally {
        this.busy = false
        if (this.active) this.timer = setTimeout(() => this.refresh(), REFRESH_MS)
      }
    },
    async choose(event, slot) {
      const file = event.target.files?.[0]
      event.target.value = ""
      if (!file) return
      this.error = ""
      this.saved = false
      if (!file.size || file.size > MAX_FILE) {
        this[slot] = null
        this.error = `${file.name} is ${file.size ? "too big" : "empty"}. Key and certificate files are only a few KB.`
        return
      }
      try { this[slot] = { name: file.name, data: base64(new Uint8Array(await file.arrayBuffer())) } }
      catch { this.error = `${file.name} could not be opened. Choose it again.` }
    },
    async save() {
      if (!this.key || !this.certificate) return
      if (!await this.send({ action: "save", key: this.key.data, certificate: this.certificate.data })) return
      this.key = this.certificate = null
      this.replacing = false
      this.saved = true
    },
    async toggle(event) {
      const enabled = !this.data.enabled
      event.target.checked = this.data.enabled
      if (await this.send({ action: "enable", enabled }) && enabled && !this.phoneDirections) this.$emit("use-phone")
    },
    async remove() { this.removing = false; await this.send({ action: "remove" }) },
  },
  template: `
    <section class="gx-card gx-step gx-carplay" :class="{ 'gx-step--done': receiving }" aria-labelledby="carplay-heading">
      <div class="gx-step__head">
        <span class="gx-step__num" aria-hidden="true"><i v-if="receiving" class="bi bi-check-lg"></i><template v-else>{{ step }}</template></span>
        <div>
          <div class="gx-navigation__step-title"><h2 id="carplay-heading">Apple Maps and Waze from iPhone</h2><span class="gx-starport-pill gx-pill gx-pill--dot" :class="pill.tone" role="status">{{ pill.label }}</span></div>
          <p>Optional. Reads live turns over wireless CarPlay. Nothing is shown or played.</p>
        </div>
        <button type="button" class="gx-btn gx-btn--tonal" :aria-expanded="open" aria-controls="navigation-carplay" @click="open = !open">{{ open ? 'Hide' : ready ? 'Manage' : 'Set up' }}</button>
      </div>
      <GxCollapse><div id="navigation-carplay" v-show="open" class="gx-step__body">
        <p class="gx-note">Set this up while parked. Start with Apple Maps; Waze works only if it sends its turns to CarPlay.</p>
        <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>

        <div class="gx-step-card">
          <div class="gx-step-card__head"><span class="gx-step__num gx-step-card__num" aria-hidden="true"><i v-if="ready" class="bi bi-check-lg"></i><template v-else>1</template></span>
            <div class="gx-step-card__title"><strong>Add your key and certificate</strong><small>{{ ready ? 'Saved on this comma. The two files match.' : 'Two small files that belong together' }}</small></div></div>
          <div class="gx-step-card__body">
            <GxNotice v-if="data?.files === 'invalid'" tone="danger">{{ data.filesError }}. Add both files again.</GxNotice>
            <GxNotice v-if="saved" tone="success">Saved. The key and certificate match.</GxNotice>
            <template v-if="!ready || replacing">
              <p class="gx-note">An iPhone only talks CarPlay to an accessory that can prove who it is, and these files are that proof. StarPilot doesn't include them.</p>
              <details class="gx-starport-wiki gx-disclosure" open><summary>Where to get the files</summary>
                <ol>
                  <li><strong>Join Apple's MFi Program.</strong> It licenses CarPlay accessories. <a href="https://mfi.apple.com/en/enroll.html" target="_blank" rel="noopener noreferrer">Enroll ↗</a> as a company, organization or school. You need a legal entity, a D-U-N-S number, a work email and US$99 a year. It isn't open to people building for personal use.</li>
                  <li><strong>Submit a product plan</strong> for a wireless CarPlay accessory and ask Apple for an accessory key and certificate you can install as files. Apple usually supplies them inside a chip, and a chip can't be used here.</li>
                  <li><strong>Choose both files below.</strong> The comma checks that they match before saving.</li>
                </ol>
                <p>Not in the program? Use a maker or company that is, and only with files they are allowed to give you. <a href="https://mfi.apple.com/en/faqs.html" target="_blank" rel="noopener noreferrer">Apple's MFi questions ↗</a></p>
              </details>
              <div v-for="slot in [{ id: 'key', label: 'Private key', hint: 'Often ends in .key, .pem, .der or .pk8' }, { id: 'certificate', label: 'Certificate', hint: 'Often ends in .p7b, .cer, .crt, .pem or .der' }]"
                :key="slot.id" class="gx-carplay-file">
                <span><strong>{{ slot.label }}</strong><small>{{ $data[slot.id]?.name || slot.hint }}</small></span>
                <label class="gx-btn gx-btn--tonal" :class="{ 'gx-btn--disabled': !available }">{{ $data[slot.id] ? 'Change' : 'Choose file' }}
                  <input type="file" class="gx-sr-only" :aria-label="'Choose ' + slot.label.toLowerCase() + ' file'" :disabled="!available" @change="choose($event, slot.id)"></label>
              </div>
              <div class="gx-actions">
                <button type="button" class="gx-btn" :disabled="!available || !key || !certificate" @click="save">{{ busy ? 'Checking…' : 'Check and save' }}</button>
                <button v-if="replacing" type="button" class="gx-btn gx-btn--text" @click="replacing = false; key = certificate = null">Cancel</button>
              </div>
              <details class="gx-starport-wiki gx-disclosure"><summary>If your files aren't accepted</summary>
                <ul>
                  <li><strong>They must be a pair.</strong> The certificate has to be the one made for that key.</li>
                  <li><strong>Key:</strong> a P-256 private key, PEM or DER, without a password.</li>
                  <li><strong>Certificate:</strong> PKCS#7 or X.509, PEM or DER, with only that one certificate inside.</li>
                  <li><strong>Key has a password?</strong> Make an unlocked copy on a computer, then choose accessory.key:
                    <pre class="gx-carplay-log">openssl pkcs8 -topk8 -nocrypt -in locked.key -out accessory.key</pre></li>
                </ul>
              </details>
              <p class="gx-note">The files stay on your comma and Galaxy never shows them again. Keep your own copies somewhere private.</p>
            </template>
            <div v-else class="gx-actions">
              <button type="button" class="gx-btn gx-btn--tonal" :disabled="!available" @click="replacing = true; saved = false">Replace files</button>
              <button type="button" class="gx-btn gx-btn--text" :disabled="!available" @click="removing = true">Remove</button>
            </div>
          </div>
        </div>

        <div class="gx-step-card">
          <div class="gx-step-card__head"><span class="gx-step__num gx-step-card__num" aria-hidden="true"><i v-if="data?.hotspot === 'on'" class="bi bi-check-lg"></i><template v-else>2</template></span>
            <div class="gx-step-card__title"><strong>Turn on the comma hotspot</strong><small>{{ hotspotLabel ? 'Now: ' + hotspotLabel : '' }}</small></div></div>
          <div class="gx-step-card__body">
            <p class="gx-note">In Networks, turn on <strong>Broadcast hotspot automatically</strong> and press <strong>Save hotspot</strong>. The comma gives the iPhone the password itself.</p>
            <div class="gx-actions"><button type="button" class="gx-btn gx-btn--tonal" @click="go?.('/networks')">Open Networks</button></div>
          </div>
        </div>

        <div class="gx-step-card">
          <div class="gx-step-card__head"><span class="gx-step__num gx-step-card__num" aria-hidden="true">3</span>
            <div class="gx-step-card__title"><strong>Pair your iPhone over Bluetooth</strong><small>Skip this if it's already paired with the comma</small></div></div>
          <div class="gx-step-card__body">
            <ol class="gx-starport-mirror-steps">
              <li>While parked, open Bluetooth here, choose <strong>Add a device</strong>, then <strong>Pair phone</strong>.</li>
              <li>On the iPhone, turn on Wi-Fi, open <strong>Settings → Bluetooth</strong> and tap your comma.</li>
              <li>Check the iPhone is in the saved devices list. One that is only under <strong>App Pairings</strong> isn't paired for this.</li>
            </ol>
            <div class="gx-actions"><button type="button" class="gx-btn gx-btn--tonal" @click="go?.('/bluetooth')">Open Bluetooth</button></div>
          </div>
        </div>

        <div class="gx-step-card">
          <div class="gx-step-card__head"><span class="gx-step__num gx-step-card__num" aria-hidden="true"><i v-if="data?.enabled" class="bi bi-check-lg"></i><template v-else>4</template></span>
            <div class="gx-step-card__title"><strong>Turn on CarPlay guidance</strong><small>{{ ready ? 'Also sets Directions to Use navigation from phone' : 'Add the key and certificate first' }}</small></div>
            <label class="gx-switch gx-carplay-switch"><input type="checkbox" role="switch" aria-label="CarPlay guidance" :checked="!!data?.enabled" :disabled="!available || !ready && !data?.enabled" @change="toggle"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label></div>
          <div v-if="data?.enabled" class="gx-step-card__body">
            <p role="status"><span class="gx-starport-pill gx-pill gx-pill--dot" :class="receiving ? 'gx-starport-pill--ready' : 'gx-starport-pill--soon'">{{ liveLabel }}</span></p>
            <GxNotice v-if="!phoneDirections" tone="warn">Directions aren't set to your phone, so these turns are ignored.
              <template #actions><button type="button" class="gx-btn gx-btn--tonal" @click="$emit('use-phone')">Use navigation from phone</button></template></GxNotice>
          </div>
        </div>

        <div class="gx-step-card">
          <div class="gx-step-card__head"><span class="gx-step__num gx-step-card__num" aria-hidden="true">5</span>
            <div class="gx-step-card__title"><strong>Start a route on the iPhone</strong><small>Stay parked for the first try</small></div></div>
          <div class="gx-step-card__body">
            <p class="gx-note">If the iPhone asks about CarPlay, allow it. When step 4 says <strong>Connected to the iPhone</strong>, start a route in Apple Maps. The turn shows under <strong>Use navigation from phone</strong> above.</p>
            <p class="gx-note">End any route started on the comma first; it takes priority. An iPhone uses one CarPlay screen at a time, so your car's own CarPlay may not work while this is on.</p>
          </div>
        </div>

        <details v-if="log" class="gx-starport-wiki gx-disclosure"><summary>Last connection details</summary>
          <p class="gx-note">Useful if it doesn't connect. Contains no keys, passwords or destinations.</p>
          <pre class="gx-carplay-log">{{ log }}</pre>
        </details>
      </div></GxCollapse>
      <GxConfirmDialog v-if="removing" labelledby="carplay-remove-title" title="Remove the key and certificate?" question="This deletes both files from your comma and turns CarPlay guidance off."
        confirm-label="Remove" @cancel="removing = false" @confirm="remove" />
    </section>`,
}
