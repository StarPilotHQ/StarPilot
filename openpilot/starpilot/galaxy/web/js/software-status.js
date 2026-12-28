import { abortable } from "./polling.js"
import { WikiHelp } from './wiki-help.js'
import { SystemMaintenance } from "./system-maintenance.js"
import { DriveStatePanel } from "./drive-state.js"
import { GxDialog } from "./dialog.js"
import { GxState } from "./state.js"
import { GxNotice } from "./notice.js"
import { GxCollapse } from "./disclosure.js"
import { GalaxySelect } from "./galaxy-select.js"
import { GalaxySettingRow, switchRow } from "./galaxy-setting-row.js"
import { requestJson } from "./startup.js"

const ACTIONS = new Set(["check", "download", "select", "install", "preferences", "update-anyway", "update", "fast", "rollback", "versions", "version", "download-version"])
const REQUEST_STATES = new Set(["pending", "complete", "failed"])
const UPDATER_ACTIVE = new Set(["checking...", "downloading...", "finalizing update...", "updating..."])
const UPDATER_STARTING = "Getting the updater ready…"
const STARTING_WAIT = 60000
const UPDATE_STEPS = ['Prepare', 'Fetch', 'Verify', 'Apply', 'Finalize']
const UPDATE_STAGE_STEP = { preparing: 0, fetching: 1, validating: 2, applying: 3, submodules: 3, agnos: 3, finalizing: 4, rebooting: 4 }

export function estimateUpdateProgress(previous, stage, percent, now) {
  if (!Object.hasOwn(UPDATE_STAGE_STEP, stage) || !Number.isFinite(percent)) return null
  if (!previous || previous.stage !== stage || percent < previous.percent) {
    return { stage, percent, started: now, first: percent, lastChange: now, sampled: now, rate: null }
  }
  const delta = percent - previous.percent, elapsed = (now - previous.sampled) / 1000
  const rate = delta > 0 && elapsed > 0 ? (previous.rate === null ? delta / elapsed : .3 * delta / elapsed + .7 * previous.rate) : previous.rate
  return { ...previous, percent, sampled: now, rate, lastChange: delta > 0 ? now : previous.lastChange }
}
const PRIMARY_BRANCH_LABELS = { stable: "Stable", testing: "Testing", StarPilot: "Stable — StarPilot (legacy name)", Dom: "Testing — Dom (legacy name)" }
const PRIMARY_BRANCH_HELP = {
  stable: "Stable releases. Recommended for most users.",
  testing: "Latest features and fixes for testing. May introduce bugs.",
  StarPilot: "Stable releases. Recommended for most users.",
  Dom: "Latest features and fixes under development. Updates regularly and may introduce bugs.",
}
const unavailableOperations = () => ({ parked: false, availableBranches: [], selectedTarget: null,
  canCheck: false, canFastUpdate: false, canRollback: false, canDownload: false, canSelect: false, canInstall: false,
  reason: "Update controls are unavailable", request: null })

export function validSoftwareSnapshot(data) {
  const text = (value) => value === null || typeof value === "string"
  const flag = (value) => value === null || typeof value === "boolean"
  const updater = data?.updater, operations = data?.operations, request = operations?.request
  return data?.schemaVersion === 1 && !!data.installed && !!updater &&
    [data.installed.version, data.installed.branch, data.installed.commit, updater.state,
      updater.targetBranch, updater.lastSuccessAt, updater.lastFetchAt].every(text) &&
    (updater.lastCheckedAt === undefined || text(updater.lastCheckedAt)) &&
    (data.installed.displayVersion === undefined || text(data.installed.displayVersion)) &&
    [updater.targetChangeFound, updater.finalizedUpdateReady].every(flag) &&
    (updater.failedCount === null || Number.isSafeInteger(updater.failedCount) && updater.failedCount >= 0) &&
    (operations === undefined || !!operations && typeof operations.parked === "boolean" && Array.isArray(operations.availableBranches) &&
    operations.availableBranches.length <= 256 && operations.availableBranches.every((branch) =>
      typeof branch === "string" && branch.length > 0 && branch.length <= 128) &&
    text(operations.selectedTarget) && text(operations.reason) &&
    (operations.progress === undefined || operations.progress === null || typeof operations.progress === "object" &&
      (operations.progress.background === undefined || typeof operations.progress.background === 'boolean') &&
      text(operations.progress.stage) && (operations.progress.stage === null || operations.progress.stage.length <= 128) &&
      text(operations.progress.detail) && (operations.progress.detail === null || operations.progress.detail.length <= 512) &&
      (operations.progress.percent === null || Number.isFinite(operations.progress.percent) &&
       operations.progress.percent >= 0 && operations.progress.percent <= 100)) &&
    (operations.canFastUpdate === undefined || typeof operations.canFastUpdate === "boolean") &&
    (request?.selectedCommit === undefined || /^[0-9a-f]{40}$/.test(request.selectedCommit)) &&
    (operations.canRollback === undefined || typeof operations.canRollback === "boolean") &&
    (operations.automaticDownloads === undefined || flag(operations.automaticDownloads)) &&
    (operations.preparedCommit === undefined || operations.preparedCommit === null || /^[0-9a-f]{40}$/.test(operations.preparedCommit)) &&
    (operations.canConfigure === undefined || typeof operations.canConfigure === "boolean") &&
    (operations.history === undefined || validHistory(operations.history)) &&
    [operations.canCheck, operations.canDownload, operations.canSelect, operations.canInstall].every((value) => typeof value === "boolean") &&
    (request === null || !!request && typeof request.id === "string" && request.id.length <= 100 &&
      ACTIONS.has(request.action) && text(request.target) && REQUEST_STATES.has(request.state) && text(request.error) &&
      (request.outcome === undefined || ["up_to_date", "restarting"].includes(request.outcome))))
}

export function softwareProgress(updater, operations = {}) {
  if (!updater) return null
  const progress = operations.progress
  const fast = updater.state === "updating..." ? updater.fast : null
  const stage = progress?.stage || fast?.stage
  const active = UPDATER_ACTIVE.has(updater.state) && !["unavailable", "timed_out", "error", "complete"].includes(stage)
  const labels = { "checking...": "Checking for updates", "downloading...": "Downloading update",
    "finalizing update...": "Preparing update", "updating...": "Updating software",
    checking: "Checking for updates", downloading: "Downloading update", finalizing: "Preparing update",
    preparing: "Preparing update", fetching: "Downloading update", validating: "Validating update",
    agnos: "Downloading and installing AGNOS", applying: "Applying update", submodules: "Preparing dependencies", rebooting: "Restarting device",
    complete: "Update complete", error: "Update failed", unavailable: "Updater status unavailable", timed_out: "Update is taking longer than expected" }
  if (!active && (!stage || ["idle", "unknown"].includes(stage))) return null
  const percent = Number.isFinite(progress?.percent) && progress.percent >= 0 && progress.percent <= 100 ? progress.percent : null
  return { active, failed: ["error", "unavailable", "timed_out"].includes(stage), percent, label: labels[progress?.stage || fast?.stage] || progress?.stage || fast?.stage || labels[updater.state] || "Update status",
    detail: progress?.detail || fast?.detail || "" }
}

export function validHistory(value) {
  const rows = (items) => Array.isArray(items) && items.length <= 100 && items.every((row) =>
    /^[0-9a-f]{40}$/.test(row?.hash) && typeof row.date === "string" && row.date.length <= 64 &&
    typeof row.subject === "string" && row.subject.length <= 512)
  return !!value && rows(value.installed) && rows(value.downloaded) &&
    (value.previous === undefined || value.previous === null || rows([value.previous])) &&
    (value.downloadedCommits === undefined || Array.isArray(value.downloadedCommits) && value.downloadedCommits.length <= 201 &&
      value.downloadedCommits.every(hash => /^[0-9a-f]{40}$/.test(hash))) &&
    (value.recent === undefined || !!value.recent && (value.recent.branch === null || typeof value.recent.branch === "string") &&
      (value.recent.head === null || /^[0-9a-f]{40}$/.test(value.recent.head)) && rows(value.recent.entries)) &&
    [value.currentReleaseNotes, value.downloadedReleaseNotes].every((notes) => notes === null || typeof notes === "string" && notes.length <= 65536)
}

export class SoftwareStatusFeed {
  constructor({ includeHistory = true, publish, unauthorized = () => {}, restarting = () => {}, preparing = () => {}, cancelPreparation = () => {}, fetcher = (...args) => fetch(...args),
                later = (fn, ms) => setTimeout(fn, ms), cancelTimer = (id) => clearTimeout(id) }) {
    Object.assign(this, { includeHistory, publish, unauthorized, restarting, preparing, cancelPreparation, fetcher, later, cancelTimer })
    this.active = false
    this.visible = true
    this.generation = 0
    this.controller = null
    this.timeout = null
    this.pollTimer = null
    this.data = null
    this.attempted = false
    this.busy = false
    this.mutating = false
    this.blocked = false
    this.connectionLost = false
    this.uncertain = false
    this.uncertainAction = null
    this.actionPriorRequestId = null
    this.installBaseline = null
    this.notice = ""
    this.error = ""
    this.startupFailures = 0
    this.waitingForStatus = false
    this.updateStatusMisses = 0
  }

  emit(status) {
    if (this.installBaseline && this.connectionLost) this.restarting(this.installBaseline)
    this.publish({ status, data: this.data, busy: this.busy, uncertain: this.uncertain,
    notice: this.notice, error: this.error, refreshingStatus: this.updateStatusMisses > 0,
    submittingAction: this.mutating ? this.submittingAction : null }) }

  cancelRequest() {
    this.generation++
    this.controller?.abort()
    if (this.timeout !== null) this.cancelTimer(this.timeout)
    if (this.pollTimer !== null) this.cancelTimer(this.pollTimer)
    this.controller = this.timeout = this.pollTimer = null
  }

  stop() {
    this.active = false
    this.cancelRequest()
    this.data = this.installBaseline = this.uncertainAction = this.actionPriorRequestId = null
    this.attempted = false
    this.busy = this.mutating = this.blocked = this.connectionLost = this.uncertain = false
    this.notice = this.error = ""
    this.startupFailures = 0
    this.waitingForStatus = false
    this.updateStatusMisses = 0
    this.emit("idle")
  }

  start() { this.stop(); this.active = true; return this.load() }

  setVisible(visible) {
    if (this.visible === visible) return
    this.visible = visible
    if (!this.active || this.mutating) return
    if (visible) {
      this.blocked = true
      this.updateStatusMisses = Math.max(1, this.updateStatusMisses)
      this.load()
      return
    }
    this.cancelRequest()
    this.busy = false
  }

  needsRapidPoll() {
    return this.uncertain || !!this.installBaseline || this.data?.operations?.parked === false || this.data?.operations?.reason === UPDATER_STARTING ||
      this.data?.operations?.request?.state === "pending" || UPDATER_ACTIVE.has(this.data?.updater?.state)
  }

  schedulePoll(delay = null) {
    if (!this.active || !this.visible || this.pollTimer !== null || this.controller) return
    const generation = this.generation
    this.pollTimer = this.later(() => {
      this.pollTimer = null
      if (this.active && generation === this.generation) this.load()
    }, delay ?? (this.needsRapidPoll() ? 1000 : 5000))
  }

  deferUpdateStatus() {
    if (!this.data || !(this.installBaseline || this.uncertain || this.data.operations?.request?.state === "pending" ||
                        UPDATER_ACTIVE.has(this.data.updater?.state))) return false
    this.updateStatusMisses++
    this.error = ""
    return true
  }

  retryDelay() {
    if (this.updateStatusMisses) return 2000 * 2 ** Math.min(this.updateStatusMisses - 1, 2)
    return this.error ? 2000 : null
  }

  async run(body = null) {
    if (!this.active || !this.visible || this.mutating) return null
    this.cancelRequest()
    const generation = this.generation
    const controller = new AbortController()
    this.controller = controller
    this.busy = body !== null || this.data === null
    this.mutating = body !== null
    this.submittingAction = body?.action ?? null
    if (body !== null) { this.error = ""; this.notice = "" }
    this.emit(this.data ? "ready" : this.attempted ? "unavailable" : "loading")
    this.timeout = this.later(() => {
      if (!this.active || this.generation !== generation || this.controller !== controller) return
      controller.abort()
      this.generation++
      this.controller = this.timeout = null
      this.busy = this.mutating = false
      this.attempted = true
      this.blocked = true
      this.connectionLost = true
      if (body !== null) { this.uncertain = true; this.uncertainAction = body }
      if (body === null) this.updateStatusMisses++
      this.error = ""
      this.emit(this.data ? "ready" : "loading")
      this.schedulePoll(this.retryDelay() ?? 2000)
    }, body === null ? 5000 : 12000)
    let reachedServer = false
    try {
      const response = await abortable(controller.signal, () => this.fetcher(body === null ? "./api/software/status" + (this.includeHistory ? "" : "?history=0") : "./api/software/action", {
        credentials: "same-origin", cache: "no-store", signal: controller.signal,
        ...(body === null ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
      }))
      if (!this.active || generation !== this.generation || controller.signal.aborted) return null
      reachedServer = true
      this.connectionLost = false
      const payload = typeof response.json === "function" ? await abortable(controller.signal, () => response.json().catch(() => null)) : null
      if (!this.active || generation !== this.generation || controller.signal.aborted) return null
      if (response.status === 401 || response.status === 503 &&
          ["access_unavailable", "setup_required"].includes(payload?.code)) {
        this.stop()
        this.unauthorized()
        return null
      }
      // A tunnel may return its own JSON error page with a successful HTTP status.
      const deviceUnreachable = payload?.code === "connection_unavailable" || !payload?.code && [payload?.error, payload?.message].some(message =>
        typeof message === "string" && /^Your comma cannot be reached(?:\. Check your connection and try again\.?)?$/i.test(message.trim()))
      if (!response.ok || deviceUnreachable) {
        const error = new Error(payload?.error || payload?.message || "Software request failed. Refresh to try again.")
        error.statusUnavailable = response.status === 503 &&
          ["Software status is unavailable", "Updater status is unavailable", "Software updates are unavailable"].includes(payload?.error)
        error.connectionLost = deviceUnreachable || [502, 504].includes(response.status) ||
          response.status === 503 && !payload?.code && !error.statusUnavailable
        error.rejected = !error.connectionLost && response.status >= 400 && response.status < 500
        error.startupUnavailable = body === null && error.statusUnavailable
        throw error
      }
      if (!validSoftwareSnapshot(payload)) {
        const error = new Error("Software response is unavailable. Refresh to try again.")
        error.connectionLost = payload === null
        throw error
      }
      if (body === null && payload.operations?.updaterAvailable === false &&
          payload.operations.progress?.stage === "unavailable" &&
          !["complete", "failed"].includes(payload.operations.request?.state) &&
          payload.installed.commit === this.data?.installed.commit && payload.installed.branch === this.data?.installed.branch &&
          this.deferUpdateStatus()) {
        this.blocked = true
        if (this.installBaseline && this.updateStatusMisses > 1) this.restarting(this.installBaseline)
        return null
      }
      const previous = this.data
      this.data = payload.operations === undefined ? { ...payload, operations: unavailableOperations() } : payload
      if (this.data.operations.history === undefined && previous?.operations?.history &&
          previous.installed.commit === this.data.installed.commit && previous.operations.selectedTarget === this.data.operations.selectedTarget)
        this.data.operations = { ...this.data.operations, history: previous.operations.history }
      const automaticRequest = this.data.operations.request
      if (!this.installBaseline && automaticRequest?.action === 'download' && automaticRequest.state !== 'failed' &&
          (automaticRequest.state === 'pending' || this.data.operations.progress?.stage === 'rebooting' ||
           this.data.operations.preparedCommit && this.data.operations.preparedCommit !== this.data.installed.commit)) {
        this.installBaseline = {commit:this.data.installed.commit,branch:this.data.installed.branch,
          target:automaticRequest.target,action:'download'}
        this.preparing(this.installBaseline)
      }
      this.attempted = true
      this.blocked = false
      this.startupFailures = 0
      this.waitingForStatus = false
      this.updateStatusMisses = 0
      if (body !== null) {
        this.uncertain = false
        this.uncertainAction = null
        this.actionPriorRequestId = null
        if (["download", "update-anyway", "update", "fast", "rollback", "version"].includes(body.action)) {
          this.notice = `Updating ${body.branch}. Waiting for completion or reconnect.`
        } else if (body.action === "install") {
          this.installBaseline = this.installBaseline || { commit: payload.installed.commit, branch: payload.installed.branch, target: body.branch }
          this.notice = "Restart requested. Waiting to reconnect and verify the installed build."
        } else this.notice = body.action === "select" ? `Target branch set to ${body.branch}. Check and download the update when ready.` :
          body.action === "preferences" ? "Automatic download preference saved." : ""
      } else {
        const observed = payload.operations.request
        const requestObserved = !!observed && !!this.uncertainAction && observed.action === this.uncertainAction.action &&
          observed.id !== this.actionPriorRequestId &&
          (!this.uncertainAction?.branch || observed.target === this.uncertainAction.branch) &&
          (!this.uncertainAction?.selectedCommit || observed.selectedCommit === this.uncertainAction.selectedCommit)
        const selectionObserved = this.uncertainAction?.action === "select" &&
          payload.operations.selectedTarget === this.uncertainAction.branch
        const preferenceObserved = this.uncertainAction?.action === "preferences" &&
          payload.operations.automaticDownloads === this.uncertainAction.automaticDownloads
        const checkUnobserved = this.uncertainAction?.action === "check" && !requestObserved &&
          payload.operations.request?.state !== "pending" && payload.operations.canCheck === true
        if (this.uncertain && (requestObserved || selectionObserved || preferenceObserved || checkUnobserved)) {
          this.uncertain = false
          this.uncertainAction = null
          this.actionPriorRequestId = null
          if (checkUnobserved) this.notice = "The last update check could not be confirmed. Check for updates again."
        }
        if (["download", "update-anyway", "update", "fast", "version"].includes(this.installBaseline?.action) && observed?.action === this.installBaseline.action && observed.target === this.installBaseline.target &&
            (!this.installBaseline.selectedCommit || observed.selectedCommit === this.installBaseline.selectedCommit) &&
            ["complete", "failed"].includes(observed.state)) {
          if (observed.state === "failed" || observed.outcome === "up_to_date") {
            this.installBaseline = null
            this.cancelPreparation()
            this.notice = observed.state === "failed" ? "" : "Installed branch is already up to date. No restart needed."
          } else this.notice = "Update installed. Waiting to reconnect and verify the installed build."
        }
        if (this.installBaseline && payload.installed.branch === this.installBaseline.target &&
            (!this.installBaseline.selectedCommit || payload.installed.commit === this.installBaseline.selectedCommit) &&
            (payload.installed.commit && payload.installed.commit !== this.installBaseline.commit ||
             payload.installed.branch !== this.installBaseline.branch)) {
          this.installBaseline = null
          this.uncertain = false
          this.uncertainAction = null
          this.actionPriorRequestId = null
          this.cancelPreparation()
          this.notice = "Installed build verified after reconnect."
        }
        if (this.installBaseline && payload.operations.updaterAvailable === false && payload.operations.progress?.stage === "unavailable")
          this.restarting(this.installBaseline)
      }
      this.error = ""
      this.emit("ready")
      return payload
    } catch (error) {
      if (this.active && generation === this.generation && !controller.signal.aborted) {
        if (error?.startupUnavailable && !this.data && ++this.startupFailures < 3) {
          this.waitingForStatus = true
          this.error = ""
          return null
        }
        this.attempted = true
        this.blocked = true
        this.waitingForStatus = false
        this.connectionLost = !reachedServer || error?.connectionLost === true
        if (body !== null) {
          this.uncertain = !error?.rejected
          this.uncertainAction = this.uncertain ? body : null
          if (error?.rejected && ["download", "install", "update-anyway", "update", "fast", "rollback", "version"].includes(body.action)) {
            this.installBaseline = null
            this.cancelPreparation()
          }
        }
        if (error?.statusUnavailable && this.data) {
          if (body === null) this.updateStatusMisses++
          this.error = ""
        } else if (!(body === null && this.connectionLost && this.deferUpdateStatus())) {
          this.updateStatusMisses = 0
          this.error = error?.message || "Software request failed. Refresh to try again."
        }
        this.emit(this.data ? "ready" : this.attempted ? "unavailable" : "loading")
      }
      return null
    } finally {
      if (this.controller === controller) {
        if (this.timeout !== null) this.cancelTimer(this.timeout)
        this.controller = this.timeout = null
        this.busy = this.mutating = false
        this.emit(this.data ? "ready" : this.waitingForStatus ? "loading" : "unavailable")
        this.schedulePoll(this.retryDelay())
      }
    }
  }

  load() { return this.run() }

  configureAutomaticDownloads(enabled) {
    if (!this.active || this.mutating || this.blocked || this.uncertain || this.data?.operations?.canConfigure !== true ||
        typeof enabled !== "boolean") return null
    return this.run({ action: "preferences", automaticDownloads: enabled,
      expectedAutomaticDownloads: this.data.operations.automaticDownloads })
  }

  action(action, branch = null, selection = null) {
    const operations = this.data?.operations
    const capability = { check: "canCheck", download: "canDownload", select: "canSelect", install: "canInstall", "update-anyway": "canUpdateAnyway", update: "canFastUpdate", fast: "canFastUpdate", rollback: "canRollback", versions: "canCheck", version: "canFastUpdate", "download-version": "canFastUpdate" }[action]
    if (!this.active || !capability || this.mutating || this.blocked || this.uncertain || !operations?.parked ||
        operations[capability] !== true || operations.request?.state === "pending" &&
        !(["check", "versions"].includes(action) && ["download", "download-version"].includes(operations.request.action))) return null
    if (action === "select" && (branch === "other:" || !operations.availableBranches.includes(branch) || branch === operations.selectedTarget)) return null
    if (["download", "install"].includes(action) && (!branch || branch !== operations.selectedTarget)) return null
    if (["update-anyway", "update", "fast", "versions", "version", "download-version"].includes(action) && (!branch || branch !== this.data.installed.branch && !operations.availableBranches.includes(branch))) return null
    if (action === "rollback" && branch !== this.data.installed.branch) return null
    if (["version", "download-version"].includes(action)) {
      if (selection?.expectedCommit !== this.data.installed.commit || !/^[0-9a-f]{40}$/.test(selection?.selectedCommit) ||
          operations.history?.recent?.branch !== branch ||
          ![...operations.history.recent.entries, ...(branch === this.data.installed.branch ? operations.history.installed : [])]
            .some((row) => row.hash === selection.selectedCommit)) return null
    }
    if (action === "install" && selection?.selectedCommit &&
        (selection.expectedCommit !== this.data.installed.commit ||
         operations.history?.downloaded?.[0]?.hash !== selection.selectedCommit)) return null
    this.actionPriorRequestId = operations.request?.id ?? null
    if (action === "install") this.installBaseline = { commit: this.data.installed.commit,
      branch: this.data.installed.branch, target: branch, action,
      ...(selection?.selectedCommit ? { selectedCommit: selection.selectedCommit } : {}) }
    if (["download", "update-anyway", "update", "fast", "rollback", "version"].includes(action)) this.installBaseline = { commit: this.data.installed.commit, branch: this.data.installed.branch, target: branch, action, ...(action === "version" ? { selectedCommit: selection.selectedCommit } : {}) }
    if (this.installBaseline) this.preparing(this.installBaseline)
    if (["version", "download-version"].includes(action) || action === "install" && selection?.selectedCommit) return this.run({ action, branch, expectedCommit: selection.expectedCommit, selectedCommit: selection.selectedCommit })
    return this.run(action === "check" ? { action } : { action, branch })
  }
}

export const SoftwarePage = {
  components: { WikiHelp, DriveStatePanel, GxDialog, GxState, GxNotice, GxCollapse, GalaxySelect, GalaxySettingRow, SystemMaintenance },
  name: "SoftwarePage",
  props: { mode: { type: String, required: true }, unauthorized: { type: Function, required: true }, restarting: { type: Function, default: () => {} },
    preparing: { type: Function, default: () => {} }, cancelPreparation: { type: Function, default: () => {} } },
  data: () => ({ status: "idle", data: null, busy: false, uncertain: false, notice: "", error: "", refreshingStatus: false, submittingAction: null,
    restartState: "", restartError: "",
    initialChecking: true, openingCheckDone: false, openedAt: Date.now(), draftBranch: "", primaryChoice: "", draftTouched: false, dialog: null, newerVersionLimit: 2, olderVersionLimit: 1, collapsedOlderLimit: 0, version: "", progressEstimate: null }),
  created() {
    this.feed = new SoftwareStatusFeed({ includeHistory: false, publish: (update) => {
      Object.assign(this.$data, update)
      const progress = update.data?.operations?.progress
      this.progressEstimate = estimateUpdateProgress(this.progressEstimate, progress?.stage, progress?.percent, Date.now())
      if (update.data && !this.draftTouched) this.syncDraftBranch(update.data.operations.selectedTarget)
    }, unauthorized: this.unauthorized, restarting: this.restarting,
    preparing: this.preparing, cancelPreparation: this.cancelPreparation })
  },
  async mounted() {
    if (this.mode !== "local") return
    this.onVisibilityChange = () => this.feed.setVisible(!document.hidden)
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this.onVisibilityChange)
      this.onVisibilityChange()
    }
    await this.feed.start()
    await this.openingCheck()
  },
  beforeUnmount() {
    if (this.onVisibilityChange) document.removeEventListener("visibilitychange", this.onVisibilityChange)
    this.feed.stop()
  },
  watch: { data() { return this.openingCheck() } },
  computed: {
    operations() { return this.data?.operations },
    reportedProgress() { return softwareProgress(this.data?.updater, this.operations) },
    progressStep() {
      if (this.metadataProgress || !this.reportedProgress?.active || this.backgroundProgress) return null
      const stage = this.operations?.progress?.stage
      return Object.hasOwn(UPDATE_STAGE_STEP, stage) ? UPDATE_STAGE_STEP[stage] : null
    },
    progressSteps() { return UPDATE_STEPS },
    progressTiming() {
      const sample = this.progressEstimate
      if (!sample || sample.percent >= 100) return ''
      if (sample.sampled - sample.lastChange > 15000) return 'Stalled — still working'
      if (sample.sampled - sample.started < 5000 || sample.percent - sample.first < 10 || !sample.rate) return ''
      const seconds = Math.max(1, Math.round((100 - sample.percent) / sample.rate))
      return seconds < 60 ? `~${seconds}s left` : `~${Math.floor(seconds / 60)}m${seconds % 60 ? ` ${seconds % 60}s` : ''} left`
    },
    metadataProgress() {
      const check = this.data?.updater.fast?.check
      if (['check', 'versions'].includes(this.submittingAction) || check?.state === 'checking' || this.pending && ['check', 'versions'].includes(this.operations?.request?.action))
        return { active: true, percent: null, label: 'Checking for new versions', detail: check?.state === 'checking' && check.detail || 'Fetching version metadata…' }
      return null
    },
    backgroundProgress() {
      return this.reportedProgress?.active && this.operations?.progress?.background ? this.reportedProgress : null
    },
    updateProgress() {
      if (this.error || this.uncertain || this.operations?.request?.state === "failed") return null
      if (this.refreshingStatus && !this.reportedProgress?.active) return null
      if (this.metadataProgress) return this.metadataProgress
      const progress = this.reportedProgress
      if (this.backgroundProgress) return null
      if (progress?.active) return progress
      if (progress?.failed && !(this.initialChecking && this.operations?.reason === UPDATER_STARTING)) return null
      if (this.initialChecking || this.status === "loading" || this.busy || this.pending) return {
        active: true, percent: null, label: this.operations?.request?.action === "check" ?
          "Checking for updates" : this.requestMessage(this.operations?.request) || (this.data ? "Checking for new versions" : "Reading update status"), detail: "" }
      return null
    },
    updateAvailable() { return this.data?.updater.targetChangeFound === true || this.data?.updater?.finalizedUpdateReady === true },
    branchChanging() {
      return !!this.draftBranch && !!this.data?.installed.branch && this.draftBranch !== this.data.installed.branch
    },
    osUpdateRequired() { return this.data?.updater.osUpdate?.required === true &&
      this.data.updater.osUpdate.branch === (this.draftBranch || this.operations?.selectedTarget) &&
      this.data.updater.osUpdate.branch === this.data.updater.targetBranch },
    canUpdate() {
      if (this.operations?.canInstall && this.draftBranch === this.operations.selectedTarget) return true
      if (!this.updateAvailable && !this.branchChanging) return false
      return this.operations?.canFastUpdate === true && this.branchOptions.some(branch => branch.name === this.draftBranch && branch.available)
    },
    stagedDownloadAt() {
      return this.data?.updater.finalizedUpdateReady && this.operations?.preparedCommit &&
        this.operations.preparedCommit !== this.data?.installed.commit ? this.data.updater.lastFetchAt : null
    },
    updateBanner() {
      const request = this.operations?.request
      const progress = this.reportedProgress
      if (!this.error && this.uncertain)
        return { tone: "warn", message: "Waiting for the device to confirm the last action…" }
      if (!this.error && this.refreshingStatus)
        return { tone: "info", message: "Reconnecting to the updater…" }
      if (!this.error && (this.initialChecking || this.status === "loading" || this.metadataProgress)) return null
      const error = this.error || (request?.state === "failed" ? this.requestMessage(request) : "") ||
        (progress?.failed ? progress.detail || progress.label : "")
      if (error) return { tone: "danger", message: error }
      if (this.updateProgress) return null
      if (this.operations?.reason && !(this.backgroundProgress && this.operations.reason === 'Updater is busy')) return { tone: "warn", message: this.operations.reason }
      if (!this.operations?.parked) return { tone: "warn", message: "Update controls are unavailable until the device confirms it is parked." }
      if (this.updateAvailable && this.osUpdateRequired) return { tone: "warn",
        message: this.data.updater.finalizedUpdateReady ? "Update ready — includes an operating system update. Restart to install." :
          "Update available — operating system update required. This is a large download and may take a while. Keep the device powered and connected to Wi-Fi." }
      if (this.data?.updater.finalizedUpdateReady && this.data.updater.targetBranch === (this.draftBranch || this.operations?.selectedTarget)) return { tone: "success", message: "Downloaded · Ready to install" }
      if (this.notice) return { tone: "info", message: this.notice }
      if (request && !["check", "versions"].includes(request.action)) return { tone: "info", message: this.requestMessage(request) }
      if (this.updateAvailable) return { tone: "success", message: "Update Available" }
      if (this.data?.updater.targetChangeFound === false) return { tone: "success", message: "No Update Available" }
      return { tone: "info", message: "Not checked for updates yet." }
    },
    repositoryUrl() {
      const repository = this.operations?.repository
      return /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repository || "") ? `https://github.com/${repository}` : ""
    },
    commitUrl() { return this.repositoryUrl && /^[0-9a-f]{7,40}$/.test(this.data?.installed.commit || "") ? `${this.repositoryUrl}/commit/${this.data.installed.commit}` : "" },
    pending() { return this.operations?.request?.state === "pending" },
    actionUnavailable() { return this.uncertain || this.pending || this.refreshingStatus || !!this.error || !this.operations?.parked },
    actionDisabled() { return this.initialChecking || this.busy || !!this.restartState || this.actionUnavailable },
    metadataActionDisabled() { return this.initialChecking || this.busy || this.uncertain || this.refreshingStatus || !!this.error || !this.operations?.parked },
    branchOptions() {
      const available = this.operations?.availableBranches || []
      return [...new Set([this.operations?.selectedTarget, this.data?.installed.branch, this.previousVersion?.branch, ...available].filter(branch => branch && branch !== "other:"))]
        .map(name => ({ name, available: available.includes(name) || name === this.data?.installed.branch }))
    },
    primaryBranches() {
      if (this.operations?.branchChoices) return this.operations.branchChoices.primary.map(branch => branch.name)
      const available = name => this.branchOptions.some(branch => branch.name === name && branch.available)
      return [['stable', 'StarPilot'], ['testing', 'Dom']].map(([name, legacy]) => available(name) ? name : available(legacy) ? legacy : name)
    },
    otherBranches() {
      const available = this.operations?.branchChoices?.other ||
        this.branchOptions.filter(branch => branch.available && !this.primaryBranches.includes(branch.name)).map(branch => branch.name)
      const current = this.draftBranch && !this.primaryBranches.includes(this.draftBranch) ? [this.draftBranch] : []
      return [...new Set([...available, ...current])].map(name => ({name, available: available.includes(name)}))
        .sort((a, b) => a.name.localeCompare(b.name))
    },
    hasInstalledVersion() {
      const recent = this.operations?.history?.recent
      return this.draftBranch === this.data?.installed.branch ||
        recent?.branch === this.draftBranch && recent.entries.some(entry => entry.hash === this.data?.installed.commit)
    },
    listedPreviousVersion() {
      const previous = this.previousVersion
      if (!previous) return null
      const history = this.operations?.history
      const recent = history?.recent?.branch === this.draftBranch ? history.recent.entries : []
      const known = recent.some(entry => entry.hash === previous.hash) ||
        this.hasInstalledVersion && history.installed.some(entry => entry.hash === previous.hash)
      const locallySelected = this.version === previous.hash && this.draftBranch === (previous.branch || this.data?.installed.branch)
      return known || locallySelected ? previous : null
    },
    versionEntries() {
      const history = this.operations?.history
      if (!history) return []
      const rows = new Map()
      const recent = history.recent?.branch === this.draftBranch ? history.recent.entries : []
      const downloaded = this.data.updater.finalizedUpdateReady && this.data.updater.targetBranch === this.draftBranch && this.operations.selectedTarget === this.draftBranch ? history.downloaded.slice(0, 1) : []
      const installed = this.hasInstalledVersion ? history.installed : []
      for (const entry of [...recent, ...downloaded, ...installed, ...(this.listedPreviousVersion ? [this.listedPreviousVersion] : [])]) rows.set(entry.hash, entry)
      const current = this.data.installed.commit
      if (this.hasInstalledVersion && current && !rows.has(current)) rows.set(current, { hash: current, date: "", subject: "Installed version" })
      return [...rows.values()]
    },
    newerVersions() {
      const index = this.versionEntries.findIndex(entry => entry.hash === this.data?.installed.commit)
      return (index < 0 ? this.versionEntries : this.versionEntries.slice(0, index))
        .filter(entry => entry.hash !== this.listedPreviousVersion?.hash)
    },
    olderVersions() {
      const index = this.versionEntries.findIndex(entry => entry.hash === this.data?.installed.commit)
      return index < 0 ? [] : this.versionEntries.slice(index + 1)
    },
    previousVersion() {
      const previous = this.operations?.history?.previous
      return previous && previous.hash !== this.data?.installed.commit ? previous : null
    },
    beforePrevious() {
      const index = this.olderVersions.findIndex(entry => entry.hash === this.listedPreviousVersion?.hash)
      return this.listedPreviousVersion && index >= 0 ? this.olderVersions.slice(0, index) : []
    },
    afterPrevious() {
      const index = this.olderVersions.findIndex(entry => entry.hash === this.listedPreviousVersion?.hash)
      return this.listedPreviousVersion && index >= 0 ? this.olderVersions.slice(index + 1) : this.olderVersions
    },
    visibleVersions() {
      const installed = this.versionEntries.find(entry => entry.hash === this.data?.installed.commit)
      const previous = this.listedPreviousVersion
      return [...this.newerVersions.slice(0, this.newerVersionLimit), ...(installed ? [installed] : []),
        ...(previous ? [...this.beforePrevious.slice(0, this.collapsedOlderLimit), previous] : []),
        ...this.afterPrevious.slice(0, Math.max(0, this.olderVersionLimit - (previous ? 1 : 0)))]
    },
    hiddenNewerCount() { return Math.max(0, this.newerVersions.length - this.newerVersionLimit) },
    hiddenCollapsedOlderCount() { return Math.max(0, this.beforePrevious.length - this.collapsedOlderLimit) },
    hiddenOlderCount() { return Math.max(0, this.afterPrevious.length - Math.max(0, this.olderVersionLimit - (this.listedPreviousVersion ? 1 : 0))) },
    downloadedVersions() {
      return new Set([...(this.operations?.history?.downloadedCommits || []), this.downloadedCommit].filter(Boolean))
    },
    selectedVersion() { return this.versionEntries.find(entry => entry.hash === (this.version || this.data?.installed.commit)) },
    downloadedCommit() {
      return this.data?.updater.finalizedUpdateReady && this.data.updater.targetBranch === this.draftBranch && this.draftBranch === this.operations?.selectedTarget ?
        this.operations?.history?.downloaded?.[0]?.hash : null
    },
    selectionChanged() { return !!this.selectedVersion && this.selectedVersion.hash !== this.data?.installed.commit },
    selectedVersionAction() {
      if (!this.selectedVersion || this.selectedVersion.hash === this.data?.installed.commit) return "No changes selected"
      if (this.selectedVersion.hash === this.previousVersion?.hash) return "Install selected version"
      return this.downloadedVersions.has(this.selectedVersion.hash) ? "Install selected version" : "Download and install selected version"
    },
    canInstallSelection() {
      if (this.actionDisabled || !this.selectedVersion || this.selectedVersion.hash === this.data?.installed.commit) return false
      if (this.selectedVersion.hash === this.previousVersion?.hash) return this.operations?.canRollback === true
      if (this.selectedVersion.hash === this.downloadedCommit) return this.operations?.canInstall === true
      return this.operations?.canFastUpdate === true && this.operations.history?.recent?.branch === this.draftBranch &&
        [...this.operations.history.recent.entries, ...(this.draftBranch === this.data.installed.branch ? this.operations.history.installed : [])]
          .some(entry => entry.hash === this.selectedVersion.hash)
    },
    selectionNeedsInstall() {
      return this.canInstallSelection && this.data?.updater.state !== 'updating...' && !this.feed?.installBaseline
    },
    canDownloadSelection() {
      return !this.actionDisabled && this.operations?.canFastUpdate === true && !!this.selectedVersion &&
        this.selectedVersion.hash !== this.data?.installed.commit && !this.downloadedVersions.has(this.selectedVersion.hash) &&
        this.operations.history?.recent?.branch === this.draftBranch &&
        [...this.operations.history.recent.entries, ...(this.draftBranch === this.data.installed.branch ? this.operations.history.installed : [])]
          .some(entry => entry.hash === this.selectedVersion.hash)
    },
    selectedReleaseNotes() {
      if (this.selectedVersion?.hash === this.data?.installed.commit) return this.operations?.history?.currentReleaseNotes
      if (this.selectedVersion?.hash === this.downloadedCommit) return this.operations?.history?.downloadedReleaseNotes
      return null
    },
    commitsUrl() { return this.data?.installed.branch ? `https://github.com/StarPilotHQ/StarPilot/commits/${encodeURIComponent(this.data.installed.branch)}/` : "" },
  },
  methods: {
    switchRow,
    syncDraftBranch(branch) {
      this.draftBranch = branch || this.data?.installed.branch || ""
      this.primaryChoice = this.primaryBranches.includes(this.draftBranch) ? this.draftBranch : this.draftBranch ? 'other:' : ''
    },
    onPrimaryBranchChange() {
      this.draftTouched = true
      if (this.primaryChoice === 'other:') {
        if (this.primaryBranches.includes(this.draftBranch)) this.draftBranch = ''
        return
      }
      this.draftBranch = this.primaryChoice
      return this.changeBranch()
    },
    async changeBranch() {
      this.primaryChoice = this.primaryBranches.includes(this.draftBranch) ? this.draftBranch : 'other:'
      this.draftTouched = true
      this.version = ""
      this.newerVersionLimit = 2; this.olderVersionLimit = 1; this.collapsedOlderLimit = 0
      return this.loadVersions()
    },
    selectPreviousVersion() {
      if (this.actionDisabled || !this.previousVersion) return
      const previous = this.previousVersion
      this.draftTouched = true
      this.syncDraftBranch(previous.branch || this.data.installed.branch)
      this.version = previous.hash
      this.newerVersionLimit = 2; this.olderVersionLimit = 1; this.collapsedOlderLimit = 0
    },
    downloadSelectedVersion() {
      if (!this.canDownloadSelection) return
      return this.feed.action('download-version', this.draftBranch,
        { expectedCommit: this.data.installed.commit, selectedCommit: this.selectedVersion.hash })
    },
    branchLabel(branch) { return PRIMARY_BRANCH_LABELS[branch] || branch },
    primaryBranchHelpFor(branch) { return PRIMARY_BRANCH_HELP[branch] || "" },
    shown(value) { return value ?? "Unavailable" },
    reported(value) { return value ? new Date(value).toLocaleString() : "Unavailable" },
    shortCommit(value) { return value ? value.slice(0, 8) : "Unavailable" },
    requestMessage(request) {
      if (!request) return ""
      if (request.state === "failed") return request.error || "Update request failed. Refresh and try again."
      if (["download", "update-anyway", "update", "fast", "rollback", "version"].includes(request.action)) return request.state === "pending" ? `Updating ${request.target}…` :
        request.outcome === "up_to_date" ? "Installed branch is already up to date. No restart needed." :
        "Update installed. Waiting to reconnect and verify the installed build."
      if (request.action === "download-version") return request.state === "pending" ? "Downloading selected version…" : "Downloaded · Ready to install"
      if (request.action === "versions") return request.state === "pending" ? "Loading recent versions…" : ""
      if (request.action === "install") return "Restart requested. Waiting to reconnect and verify the installed build."
      if (request.state === "pending") return request.action === "check" ? "Checking for updates…" : "Downloading and preparing update…"
      return request.action === "check" ? "Update check finished." : ["download", "download-version"].includes(request.action) ? "Downloaded · Ready to install" : "Target branch saved."
    },
    askUpdate() {
      const branch = this.draftBranch || this.operations?.selectedTarget || this.data?.installed?.branch
      if (this.actionDisabled || !branch) return
      if (this.operations?.canInstall && branch === this.operations.selectedTarget) return this.askInstall()
      if (this.operations?.canFastUpdate !== true) return
      const switching = this.branchChanging
      this.dialog = { action: "update", branch, title: switching ? "Switch software branch" : "Update software",
        message: `Install the latest version of ${branch} and restart?`, label: switching ? "Switch & restart" : "Update & restart" }
    },
    loadHistory(event) {
      if (!event.target.open || this.operations?.history || this.busy) return
      this.feed.includeHistory = true
      this.feed.load()
    },
    async loadVersions() {
      const branch = this.draftBranch || this.operations?.selectedTarget || this.data?.installed?.branch
      if (this.metadataActionDisabled || !branch) return
      this.feed.includeHistory = true
      return this.feed.action("versions", branch)
    },
    askSelectedVersion() {
      if (!this.canInstallSelection) return
      const entry = this.selectedVersion
      if (entry.hash === this.listedPreviousVersion?.hash) return this.askRollback()
      const downloaded = entry.hash === this.downloadedCommit
      this.dialog = { action: downloaded ? "install" : "version", branch: this.draftBranch,
        selectedCommit: entry.hash, expectedCommit: this.data.installed.commit,
        title: this.selectedVersionAction, label: this.selectedVersionAction,
        message: `${downloaded ? "Install" : "Download and install"} ${entry.subject} (${this.shortCommit(entry.hash)}) and restart the device?` }
    },
    askRollback() {
      const branch = this.data?.installed?.branch
      if (this.actionDisabled || this.operations?.canRollback !== true || !branch) return
      this.dialog = { action: "rollback", branch, title: "Previous version",
        message: "Restore the previous installed version and restart? Automatic downloads will be turned off.", label: "Restore previous version" }
    },
    askInstall() {
      if (this.actionDisabled || !this.operations?.canInstall || !this.operations.selectedTarget) return
      this.dialog = { action: "install", branch: this.operations.selectedTarget, title: "Restart and install update",
        message: `Restart the device to install the finalized update for ${this.operations.selectedTarget}? Keep the vehicle parked and the device accessible.`, label: "Restart & install" }
    },
    askRestart() {
      if (this.actionDisabled) return
      this.dialog = { action: "restart", title: "Restart device?",
        message: "Galaxy will disconnect briefly. If an update is ready, it may install during the restart.", label: "Restart device" }
    },
    async restartDevice() {
      if (this.actionDisabled) return
      this.restartState = "sending"
      this.restartError = ""
      try {
        const result = await requestJson("./api/software/action", {
          request: { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "restart", confirmed: true }) },
        })
        if (result?.restartRequested !== true) throw new Error()
        this.restartState = "requested"
      } catch (error) {
        this.restartState = ""
        if (error.status === 401) this.unauthorized()
        else this.restartError = error.status ? error.message : "Galaxy lost the connection. Check whether the device is restarting before trying again."
      }
    },
    // Runs once per visit, as soon as the updater can take it.
    async openingCheck() {
      if (this.openingCheckDone || !this.data || !this.feed.active) return
      if (this.operations?.reason === UPDATER_STARTING) {
        if (Date.now() - this.openedAt > STARTING_WAIT) this.initialChecking = false
        return
      }
      this.openingCheckDone = true
      try {
        if (this.operations?.canCheck && (!this.pending || ['download', 'download-version'].includes(this.operations.request?.action)) &&
            this.data.updater.state !== 'updating...') await this.feed.action("check")
      } finally { this.initialChecking = false }
    },
    closeDialog() { this.dialog = null },
    async confirmDialog() {
      const choice = this.dialog
      if (!choice) return
      this.dialog = null
      if (choice.action === "restart") return this.restartDevice()
      const result = await this.feed.action(choice.action, choice.branch, choice)
      if (result && choice.action === "select") {
        this.draftTouched = false
        this.syncDraftBranch(result.operations.selectedTarget)
      }
    },
  },
  template: `
    <div class="gx-view gx-stack" :aria-busy="busy || undefined">
      <header class="gx-settings__header gx-page-header"><div><h1>Software &amp; Updates</h1></div><WikiHelp /></header>
      <a class="gx-btn gx-btn--tonal" href="#/zerog"><i class="bi bi-layers" aria-hidden="true"></i> ZeroG modules &amp; compatibility</a>
      <GxState v-if="mode !== 'local'">Software updates are unavailable in preview.</GxState>
      <template v-else>
        <section class="gx-card gx-panel gx-stack gx-software-card">
          <dl v-if="data" class="gx-software-summary">
            <div><dt>Branch</dt><dd><a v-if="commitsUrl" class="gx-link" :href="commitsUrl" target="_blank" rel="noopener noreferrer"><i class="bi bi-github" aria-hidden="true"></i> {{ data.installed.branch }}</a><span v-else>{{ shown(data.installed.branch) }}</span></dd></div>
            <div><dt>Version</dt><dd>{{ shown(data.installed.displayVersion) }}</dd></div>
            <div><dt>Commit</dt><dd class="gx-actions">
              <a v-if="commitUrl" class="gx-link" :href="commitUrl" target="_blank" rel="noopener noreferrer" title="View commit on GitHub"><i class="bi bi-github" aria-hidden="true"></i> {{ shortCommit(data.installed.commit) }}</a>
              <span v-else>{{ shortCommit(data.installed.commit) }}</span>
            </dd></div>
          </dl>
          <GxNotice v-if="updateBanner" :tone="updateBanner.tone">{{ updateBanner.message }}
            <template v-if="updateBanner.message?.includes('ZeroG:')" #actions>
              <a class="gx-btn gx-btn--tonal" href="#/zerog">Review incompatible modules</a>
            </template>
          </GxNotice>
          <GxCollapse><div v-if="updateProgress" class="gx-update-progress" role="status">
            <div class="gx-update-progress__heading"><div class="gx-update-progress__title"><span class="gx-update-progress__icon"><i class="bi bi-arrow-repeat" aria-hidden="true"></i></span><strong>{{ updateProgress.label }}</strong></div></div>
            <div v-if="progressStep !== null && updateProgress.active" class="gx-update-progress__steps" role="progressbar" :aria-label="updateProgress.label" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="updateProgress.percent ?? undefined">
              <div v-for="(step, index) in progressSteps" :key="step" class="gx-progress gx-update-progress__segment"><div class="gx-progress__fill" :class="{'gx-update-progress__fill--indeterminate': index === progressStep && updateProgress.percent === null}" :style="{ backgroundPosition: (index * 25) + '% 0', ...(index === progressStep && updateProgress.percent === null ? {} : { width: '100%', clipPath: 'inset(0 ' + (index < progressStep ? 0 : index === progressStep ? 100 - updateProgress.percent : 100) + '% 0 0)' }) }"></div></div>
            </div>
            <div v-else-if="updateProgress.active || updateProgress.percent !== null" class="gx-update-progress__track gx-progress" role="progressbar" :aria-label="updateProgress.label"
              aria-valuemin="0" aria-valuemax="100" :aria-valuenow="updateProgress.percent ?? undefined">
              <div class="gx-update-progress__fill gx-progress__fill" :class="{'gx-update-progress__fill--indeterminate': updateProgress.active && updateProgress.percent === null}"
                :style="updateProgress.percent !== null ? {width: updateProgress.percent + '%'} : {}"></div>
            </div><div class="gx-update-progress__footer gx-note"><span>{{ updateProgress.detail }}</span><span v-if="progressStep !== null">{{ progressSteps[progressStep] }} · Step {{ progressStep + 1 }} of {{ progressSteps.length }}</span><span v-if="updateProgress.percent !== null">{{ Math.round(updateProgress.percent) }}%<template v-if="progressStep !== null && progressTiming"> · {{ progressTiming }}</template></span></div>
          </div></GxCollapse>
          <div v-if="data && (!updateProgress || initialChecking || metadataProgress)" class="gx-actions">
            <button type="button" class="gx-btn gx-btn--tonal" :disabled="metadataActionDisabled || !operations?.canCheck" @click="feed.action('check')">Check for updates</button>
            <button v-if="operations?.canUpdateAnyway && operations.request.target === draftBranch" type="button" class="gx-btn" :disabled="actionDisabled" @click="feed.action('update-anyway', operations.request.target)">Update anyway</button>
            <button v-else type="button" class="gx-btn" :disabled="actionDisabled || !canUpdate" @click="askUpdate">{{ branchChanging ? 'Switch to ' + branchLabel(draftBranch) : 'Update' }}</button>
          </div>
          <GxCollapse><div v-if="backgroundProgress" class="gx-update-progress" role="status" aria-live="polite">
            <div class="gx-update-progress__heading"><span>Background download · {{ backgroundProgress.label }}</span><span v-if="backgroundProgress.percent !== null">{{ Math.round(backgroundProgress.percent) }}%</span></div>
            <div class="gx-update-progress__track gx-progress" role="progressbar" aria-label="Background update download" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="backgroundProgress.percent ?? undefined">
              <div class="gx-update-progress__fill gx-progress__fill" :class="{'gx-update-progress__fill--indeterminate': backgroundProgress.percent === null}" :style="backgroundProgress.percent !== null ? {width: backgroundProgress.percent + '%'} : {}"></div>
            </div><p v-if="backgroundProgress.detail" class="gx-note">{{ backgroundProgress.detail }}</p>
          </div></GxCollapse>
          <p v-if="data?.updater.lastCheckedAt || stagedDownloadAt" class="gx-note">
            <span v-if="data.updater.lastCheckedAt">Checked {{ reported(data.updater.lastCheckedAt) }}</span>
            <span v-if="stagedDownloadAt">{{ data.updater.lastCheckedAt ? ' · ' : '' }}Downloaded {{ reported(stagedDownloadAt) }}</span>
          </p>
          <p v-if="operations?.preparedCommit && operations.preparedCommit !== data?.installed.commit" class="gx-note">
            <a v-if="repositoryUrl" class="gx-link" :href="repositoryUrl + '/commit/' + operations.preparedCommit" target="_blank" rel="noopener noreferrer" title="View commit on GitHub">{{ shortCommit(operations.preparedCommit) }}</a><span v-else>{{ shortCommit(operations.preparedCommit) }}</span> is saved for offline installation. Select it below to install.
          </p>
          <GalaxySettingRow v-if="operations?.automaticDownloads !== undefined" class="gx-row--borderless"
            :row="switchRow('Automatic updates', operations.automaticDownloads, 'Download and install while parked. Restarts automatically.')"
            :index="0" :busy="busy" :disabled="uncertain || refreshingStatus || !!error || !operations.canConfigure"
            :save-value="(index, value) => feed.configureAutomaticDownloads(value === 'On')" />
          <p v-if="operations?.automaticDownloads === null" class="gx-note">The download preference could not be read. Choose a setting while parked to repair it.</p>
          <details v-if="data" class="gx-software-options" @toggle="loadHistory($event)"><summary>Advanced options</summary><div class="gx-stack">
            <DriveStatePanel offroad-only :lockout="operations?.parked === false" />
            <label class="gx-field-group"><span class="gx-row__label">Branch</span>
              <GalaxySelect show-description v-model="primaryChoice" class="gx-field gx-field--full" aria-label="Version branch" :disabled="metadataActionDisabled || !operations.canCheck" @change="onPrimaryBranchChange">
                <option v-for="branch in primaryBranches" :key="branch" :value="branch" :data-description="primaryBranchHelpFor(branch)" :disabled="!branchOptions.some(option => option.name === branch && option.available)">{{ branchLabel(branch) }}</option>
                <option value="other:">Other branches…</option>
              </GalaxySelect>
            </label>
            <label v-if="primaryChoice === 'other:'" class="gx-field-group"><span class="gx-row__label">Other branches</span>
              <GalaxySelect v-model="draftBranch" class="gx-field gx-field--full" aria-label="Other branches" :disabled="metadataActionDisabled || !operations.canCheck" @change="changeBranch">
                <option value="" disabled>{{ otherBranches.length ? 'Select another branch' : 'No other branches available' }}</option>
                <option v-for="branch in otherBranches" :key="branch.name" :value="branch.name" :disabled="!branch.available">{{ branch.name }}</option>
              </GalaxySelect>
            </label>
            <div class="gx-actions gx-version-actions">
              <button v-if="selectionChanged" type="button" class="gx-btn" :class="{'gx-version-action--pending': selectionNeedsInstall}" :disabled="!canInstallSelection" @click="askSelectedVersion">{{ selectedVersionAction }}</button>
              <span v-else class="gx-note gx-version-actions__hint">Choose a version below to change it.</span>
              <button v-if="selectionChanged" type="button" class="gx-btn gx-btn--text" :disabled="!canDownloadSelection" @click="downloadSelectedVersion">Download only</button>
              <span class="gx-version-actions__secondary">
                <button type="button" class="gx-btn gx-btn--text" :disabled="actionDisabled || !previousVersion" @click="selectPreviousVersion">Select previous version</button>
                <button type="button" class="gx-btn gx-btn--text" :disabled="metadataActionDisabled || !operations.canCheck" @click="loadVersions"><i class="bi bi-arrow-clockwise" aria-hidden="true"></i> Refresh</button>
              </span>
            </div>
            <div v-if="visibleVersions.length" class="gx-version-scroll" role="region" aria-label="Versions" tabindex="0">
              <ol class="gx-version-list">
                <template v-for="entry in visibleVersions" :key="entry.hash">
                  <li v-if="hiddenNewerCount && entry.hash === data.installed.commit" class="gx-version-gap">
                    <button type="button" class="gx-btn gx-btn--tonal" @click="newerVersionLimit+=10">Load {{ Math.min(10, hiddenNewerCount) }}{{ hiddenNewerCount > 10 ? ' of ' + hiddenNewerCount : '' }} collapsed {{ hiddenNewerCount === 1 ? 'version' : 'versions' }}</button>
                  </li>
                  <li v-if="hiddenCollapsedOlderCount && entry.hash === listedPreviousVersion?.hash" class="gx-version-gap">
                    <button type="button" class="gx-btn gx-btn--tonal" @click="collapsedOlderLimit+=Math.min(10, hiddenCollapsedOlderCount)">Load {{ Math.min(10, hiddenCollapsedOlderCount) }}{{ hiddenCollapsedOlderCount > 10 ? ' of ' + hiddenCollapsedOlderCount : '' }} collapsed {{ hiddenCollapsedOlderCount === 1 ? 'version' : 'versions' }}</button>
                  </li>
                  <li>
                    <label class="gx-version-row" :class="{ 'gx-version-row--installed': entry.hash === data.installed.commit, 'gx-version-row--selected': entry.hash === (version || data.installed.commit) }">
                      <input type="radio" name="software-version" :value="entry.hash" :checked="entry.hash === (version || data.installed.commit)" @change="version=entry.hash" :disabled="actionDisabled" />
                      <span class="gx-version-content">
                        <strong>{{ entry.subject.trim() || shortCommit(entry.hash) }}</strong>
                        <small class="gx-version-meta">{{ entry.date ? reported(entry.date) + ' · ' : '' }}<a v-if="repositoryUrl" class="gx-link" :href="repositoryUrl + '/commit/' + entry.hash" target="_blank" rel="noopener noreferrer" title="View commit on GitHub" @click.stop>{{ shortCommit(entry.hash) }}</a><span v-else>{{ shortCommit(entry.hash) }}</span><span v-if="entry.hash === data.installed.commit && branchChanging"> · {{ data.installed.branch }}</span><span v-if="entry.hash === data.installed.commit" class="gx-version-badge gx-version-badge--installed gx-pill">Installed</span><span v-else-if="entry.hash === previousVersion?.hash" class="gx-version-badge gx-version-badge--downloaded gx-pill">Previous version</span><span v-else class="gx-version-badge gx-pill" :class="{ 'gx-version-badge--downloaded': downloadedVersions.has(entry.hash) }">{{ downloadedVersions.has(entry.hash) ? 'Downloaded' : 'Not downloaded' }}</span></small>
                      </span>
                    </label>
                  </li>
                </template>
                <li v-if="!hasInstalledVersion && hiddenNewerCount" class="gx-version-gap">
                  <button type="button" class="gx-btn gx-btn--tonal" @click="newerVersionLimit+=10">Load {{ Math.min(10, hiddenNewerCount) }} more older {{ hiddenNewerCount === 1 ? 'version' : 'versions' }}</button>
                </li>
                <li v-if="hiddenOlderCount" class="gx-version-gap">
                  <button type="button" class="gx-btn gx-btn--tonal" @click="olderVersionLimit+=10">Load {{ Math.min(10, hiddenOlderCount) }} more older {{ hiddenOlderCount === 1 ? 'version' : 'versions' }}</button>
                </li>
              </ol>
            </div>
            <p v-else class="gx-note">{{ operations.history ? 'No versions saved.' : 'Reading history…' }}</p>
            <div v-if="selectedReleaseNotes?.trim()"><h4>Release notes</h4><pre class="gx-release-notes">{{ selectedReleaseNotes }}</pre></div>
            <p v-else-if="selectedVersion" class="gx-note">Release notes are not available for this version.</p>
          </div></details>
        </section>
        <section class="gx-card gx-panel gx-stack">
          <h3>Device actions</h3>
          <div class="gx-actions">
            <button type="button" class="gx-btn gx-btn--tonal" :disabled="actionDisabled" @click="askRestart"><i class="bi bi-arrow-clockwise" aria-hidden="true"></i> Restart device</button>
          </div>
          <GxNotice v-if="restartState === 'requested'" tone="info">Restart requested. Galaxy will reconnect when the device is back online.</GxNotice>
          <GxNotice v-if="restartError" tone="danger">{{ restartError }}</GxNotice>
        </section>
        <div :inert="busy || uncertain || refreshingStatus"><SystemMaintenance :unauthorized="unauthorized" /></div>
        <GxDialog v-if="dialog" labelledby="gx-software-status-confirm-title" @close="closeDialog"><h3 id="gx-software-status-confirm-title">{{ dialog.title }}</h3><p>{{ dialog.message }}</p>
          <template #actions><button type="button" class="gx-btn gx-btn--text" @click="closeDialog">Cancel</button><button type="button" class="gx-btn" @click="confirmDialog">{{ dialog.label }}</button></template>
        </GxDialog>
      </template>
    </div>`,
}
