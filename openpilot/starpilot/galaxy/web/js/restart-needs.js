import { reactive } from "../vendor/vue/vue.esm-browser.js"
import { requestJson } from "./startup.js"
import { GxDialog } from "./dialog.js"

const ENDPOINT = "./api/settings/restart-needs"
const POLL_MS = 15000
const RESTART_WAIT_MS = 90000
const KINDS = new Set(["car", "comma"])

export const restartNeeds = reactive({ items: [], carOn: null })


// Alpha changes remain visible while parked because the controls still reflect the last car start.
export function restartLines(items, carOn) {
  const of = kind => items.filter(item => item.kind === kind)
  const lines = []
  const comma = of("comma"), car = of("car")
  const pending = carOn === true ? car : car.filter(item => item.key === "AlphaLongitudinalEnabled")
  if (pending.length) lines.push({ kind: "car", title: carOn === true ? "Restart car to apply settings:" : "Applies at the next car start", items: pending })
  if (comma.length) lines.push({ kind: "comma", title: "Restart comma to apply settings:", items: comma })
  return lines
}

let timer = null
let users = 0
let request = null
let again = false

// A refresh asked for while one is in flight runs again afterwards, so a save is never answered by an older read.
export async function refreshRestartNeeds() {
  if (request) {
    again = true
    return request
  }
  request = (async () => {
    do {
      again = false
      try {
        const data = await requestJson(ENDPOINT)
        if (again) continue
        if (Array.isArray(data?.items)) {
          restartNeeds.items = data.items.filter(item => typeof item?.label === "string" && KINDS.has(item.kind))
          restartNeeds.carOn = typeof data.carOn === "boolean" ? data.carOn : null
        } else {
          restartNeeds.carOn = null
        }
      } catch {
        // Keep the last list but don't offer a restart on stale state.
        restartNeeds.carOn = null
      }
    } while (again)
    request = null
  })()
  return request
}

function schedule() {
  clearTimeout(timer)
  timer = users > 0 ? setTimeout(async () => { if (!document.hidden) await refreshRestartNeeds(); schedule() }, POLL_MS) : null
}

// The comma reports the same waiting changes after the request: it never restarted, so offer the button again. While it
// cannot be reached it may still be restarting (or installing an update), so keep waiting.
function checkRestart(view, wait = RESTART_WAIT_MS) {
  clearTimeout(view.restartTimer)
  view.restartTimer = setTimeout(async () => {
    await refreshRestartNeeds()
    if (view.restartState !== "requested" || !view.hasComma) return
    if (restartNeeds.carOn === null) return checkRestart(view, POLL_MS)
    view.restartState = ""
    view.error = "The comma has not restarted. Try again."
  }, wait)
}

// Shown at the top of every page while saved changes wait for a restart; it clears itself once the restart happened.
export const RestartNeeds = {
  components: { GxDialog },
  data: () => ({ restartNeeds, confirming: false, restartState: "", error: "" }),
  computed: {
    lines() { return restartLines(this.restartNeeds.items, this.restartNeeds.carOn) },
    hasComma() { return this.lines.some(line => line.kind === "comma") },
    canRestart() { return this.hasComma && this.restartNeeds.carOn === false && !this.restartState },
  },
  watch: {
    canRestart(allowed) { if (!allowed) this.confirming = false },
    hasComma(waiting) {
      if (!waiting) {
        clearTimeout(this.restartTimer)
        this.restartState = ""
        this.error = ""
      }
    },
  },
  mounted() {
    users++
    this.visible = () => {
      if (document.hidden) restartNeeds.carOn = null
      else refreshRestartNeeds()
    }
    document.addEventListener("visibilitychange", this.visible)
    refreshRestartNeeds()
    schedule()
  },
  beforeUnmount() {
    users--
    clearTimeout(this.restartTimer)
    this.restartState = ""
    if (!users) {
      restartNeeds.items = []
      restartNeeds.carOn = null
    }
    document.removeEventListener("visibilitychange", this.visible)
    schedule()
  },
  methods: {
    // Same request as Software › Restart device; Galaxy refuses it unless the car is parked.
    async restart() {
      if (!this.confirming || !this.canRestart) return
      this.confirming = false
      this.restartState = "sending"
      this.error = ""
      try {
        const result = await requestJson("./api/software/action", { request: { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "restart", confirmed: true }) } })
        if (!this.hasComma || this.restartState !== "sending") return
        if (result?.restartRequested !== true) throw new Error()
        this.restartState = "requested"
        checkRestart(this)
      } catch (error) {
        if (!this.hasComma || this.restartState !== "sending") return
        this.restartState = ""
        this.error = error.status === 401 ? "Sign in to Galaxy again to restart the comma." :
          error.status ? error.message : "Galaxy lost the connection. Check whether the comma is restarting before trying again."
      }
    },
  },
  template: `<div v-if="lines.length" class="gx-restart-needs">
    <div v-for="line in lines" :key="line.kind" class="gx-alert gx-alert--warn" role="status">
      <i class="bi bi-arrow-repeat gx-alert__icon" aria-hidden="true"></i>
      <div class="gx-alert__body"><strong>{{ line.title }}</strong>
        <ul class="gx-restart-needs__list"><li v-for="item in line.items" :key="item.key">{{ item.label }}</li></ul>
        <template v-if="line.kind === 'comma'">
          <p v-if="restartState === 'requested'" class="gx-restart-needs__note">Restart requested. Galaxy will reconnect when the comma is back online.</p>
          <p v-else-if="restartNeeds.carOn === true" class="gx-restart-needs__note">Park and switch the comma to Offroad to restart it.</p>
          <p v-else-if="restartNeeds.carOn == null" class="gx-restart-needs__note">Waiting for the comma to confirm Offroad status…</p>
          <p v-else-if="error" class="gx-restart-needs__note">{{ error }}</p>
          <button v-if="restartState !== 'requested'" type="button" class="gx-btn gx-restart-needs__button"
            :disabled="!canRestart" @click="confirming = true">{{ restartState === 'sending' ? 'Requesting restart…' : 'Restart comma' }}</button>
        </template></div>
    </div>
    <GxDialog v-if="confirming && canRestart" labelledby="gx-restart-needs-title" @close="confirming = false">
      <h3 id="gx-restart-needs-title">Restart the comma?</h3>
      <p>Galaxy will disconnect briefly. If an update is ready, it may install during the restart.</p>
      <div class="gx-settings__controls gx-actions"><button type="button" class="gx-btn gx-btn--tonal" @click="confirming = false">Cancel</button>
        <button type="button" class="gx-btn" @click="restart">Restart comma</button></div>
    </GxDialog>
  </div>`,
}
