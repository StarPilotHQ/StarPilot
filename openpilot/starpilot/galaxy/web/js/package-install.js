export function uploadTimeout(bytes) {
  return Math.max(180000, Math.ceil(bytes / (64 * 1024)) * 1000)
}

export function uploadPackage(path, options, progress, makeRequest = () => new XMLHttpRequest()) {
  return new Promise((resolve, reject) => {
    const xhr = makeRequest()
    let settled = false
    const abort = () => xhr.abort()
    const finish = (callback, value) => {
      if (settled) return
      settled = true
      options.signal?.removeEventListener("abort", abort)
      callback(value)
    }
    xhr.open("POST", path)
    xhr.withCredentials = true
    xhr.timeout = options.timeout ?? uploadTimeout(options.body?.size || 0)
    xhr.setRequestHeader("Content-Type", "application/octet-stream")
    xhr.upload.onprogress = (event) => {
      if (!settled && event.lengthComputable) progress({ loaded: event.loaded, total: event.total })
    }
    xhr.onload = () => finish(resolve, {
      status: xhr.status, ok: xhr.status >= 200 && xhr.status < 300,
      json: async () => JSON.parse(xhr.responseText)
    })
    xhr.onerror = () => finish(reject, new Error("Upload interrupted. Check your connection and retry."))
    xhr.ontimeout = () => finish(reject, new Error("Upload timed out. Check your connection and retry."))
    xhr.onabort = () => finish(reject, new Error("Upload canceled."))
    options.signal?.addEventListener("abort", abort, { once: true })
    if (options.signal?.aborted) { finish(reject, new Error("Upload canceled.")); return }
    xhr.send(options.body)
  })
}

// Shared package verification progress for StarPort and Spotify.
export function packageInstallChecks(job, stages, checks) {
  const at = job?.state === "done" ? stages.length : stages.indexOf(job?.stage)
  const ends = checks.map((_, index) => stages.indexOf(index + 1 < checks.length ? checks[index + 1].stage : "done"))
  let failed = -1
  if (job?.state === "failed") {
    failed = checks.findIndex((check) => check.codes.includes(job.code))
    if (failed < 0) failed = Math.max(0, ends.findIndex((end) => at < end))
  }
  return checks.map((check, index) => ({
    label: check.label,
    status: failed >= 0 ? (index < failed ? "done" : index === failed ? "failed" : "pending") :
      at >= ends[index] ? "done" : at >= stages.indexOf(check.stage) ? "active" : "pending",
  }))
}

export const PackageChecks = {
  props: { checks: { type: Array, required: true } },
  template: `<ul class="gx-starport-checks"><li v-for="check in checks" :key="check.label" :class="'gx-starport-check--' + check.status">{{ check.label }}</li></ul>`,
}

export const PackageUploadProgress = {
  props: { percent: { type: Number, required: true } },
  template: `<div role="status" aria-live="polite" class="gx-stack">
    <div class="gx-update-progress__track gx-progress" role="progressbar" aria-label="Sending to your comma" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="percent">
      <div class="gx-update-progress__fill gx-progress__fill" :style="{ width: percent + '%' }"></div>
    </div>
    <small>Sending to your comma… {{ percent }}%</small>
  </div>`,
}

export const packageInstallComputed = {
  uploadPercent() {
    const { loaded, total } = this.uploadProgress || {}
    return total > 0 ? Math.min(100, Math.round(100 * loaded / total)) : 0
  },
  downloadsHint() {
    if (typeof navigator === "undefined") return ""
    if (/iPhone|iPad|iPod/i.test(navigator.userAgent || "") || navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1) return "In Files, open Downloads."
    return /Android/i.test(navigator.userAgent || "") ? "Open Downloads." : ""
  },
  onPhone() {
    return typeof navigator !== "undefined" && (navigator.userAgentData?.mobile === true ||
      /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent || "") || navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  },
}

export const packageInstallMethods = {
  openInstall() {
    this.chooseAgain()
    Object.assign(this, { installOpen: true, downloadStarted: false })
  },
  closeInstall() { this.installOpen = false },
  markDownloadStarted() {
    if (!this.busy && ["choose", "failed"].includes(this.installState)) this.chooseAgain()
    this.downloadStarted = true
  },
}

export function packageInstallState({ setup, installAttempted, installBaseline, uploadProgress, busy }, installed) {
  const job = setup?.import
  const current = installAttempted && job && job.started !== installBaseline
  if (uploadProgress || installAttempted && busy && !current) return "uploading"
  if (job?.state === "running") return "checking"
  if (!current) return "choose"
  if (job.state === "done" && installed) return "done"
  return job.state === "failed" ? "failed" : "choose"
}
