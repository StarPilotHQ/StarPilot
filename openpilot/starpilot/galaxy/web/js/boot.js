import { savedUpdateRestart } from "./update-restart.js"
import { claimBootRetry, clearBootRetry, requestJson } from "./startup.js"
import { bootScreenMode, dismissBootScreen, showBootScreen, showRestartScreen } from "./boot-screen.js"
import { applyBrandDocument, brandPreference } from "./brand.js"

applyBrandDocument()
if (savedUpdateRestart()) showRestartScreen()
const failureMessage = () => `${brandPreference.current.appName} could not finish opening. Check your connection and try again.`
let probe = null, sawOffline = false, opened = false, importFailed = false
function reloadWhenBack() {
  if (probe !== null || opened) return
  probe = setTimeout(() => requestJson("./data/runtime.json")
    .then(() => true, () => false)
    .then(online => {
      probe = null
      if (opened) return
      if (online && (sawOffline || (importFailed && claimBootRetry()))) location.reload()
      else if (!online || !importFailed) { sawOffline ||= !online; reloadWhenBack() }
      else showBootScreen("failed", failureMessage(), true)
    }), 3000)
}
function failed() {
  reloadWhenBack()
  if (bootScreenMode() === "opening") showBootScreen("failed", failureMessage(), true)
}
const slow = setTimeout(() => {
  if (bootScreenMode() === "opening") showBootScreen("opening", `Still opening ${brandPreference.current.appName}…`, true)
}, 10000)
const timer = setTimeout(failed, globalThis.StarPilotApp?.bluetooth?.() ? 120000 : 30000)
// Local pages use their local origin; public pages use the authenticated tunnel.
// Do not intercept fetch or ask a public page to probe private network addresses.
const migration = Promise.race([
  import("./connection-migration.js").then(module => module.retireLegacyPhone()),
  new Promise(resolve => setTimeout(resolve, 1500)),
]).catch(() => {})
migration.then(() => import("./app.js")).then(() => {
    if (document.querySelector("#galaxy-app .gx-app")) {
      opened = true; clearTimeout(probe); probe = null
      clearBootRetry()
      if (bootScreenMode() === "opening" || bootScreenMode() === "failed") dismissBootScreen()
    }
    else throw new Error("Galaxy did not mount")
  }).catch(error => {
    importFailed = true
    console.error("Galaxy startup failed", error)
    if (bootScreenMode() === "opening" || bootScreenMode() === "failed") showBootScreen("opening", "Retrying Galaxy…", true)
    reloadWhenBack()
  }).finally(() => { clearTimeout(slow); clearTimeout(timer) })
