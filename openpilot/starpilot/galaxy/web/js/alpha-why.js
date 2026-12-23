// One explanation for every lock mark (a lock or a dimmed setting), on any page that shows setting
// rows: what the setting needs first, Alpha Longitudinal or the Tesla CAN add-on cable. It sits in the top layer, like
// the dropdown menus, so page animations cannot move it.
// The router reads the page address when it loads, so it is loaded only when needed (as settings.js does).
import { route } from "./route-state.js"

const KINDS = {
  alpha: {
    title: "Alpha Long Required",
    text: page => (page ? "These settings require" : "This setting requires") +
      " Alpha Longitudinal. If you’ve already turned it on, it takes effect at the next car start. If " + (page ? "they stay" : "it stays") +
      " locked after that, StarPilot can’t control speed on this car with its current setup.",
    go: "Go to Alpha Longitudinal", target: "AlphaLongitudinalEnabled", advanced: true,
  },
  cable: {
    title: "CAN Cable Required",
    text: page => "The Tesla CAN add-on cable was not detected when the car last started, so " + (page ? "settings with a lock have" : "this has") +
      " no effect. The Vehicle page says what the cable does and how to fit it.",
    go: "View cable setup", target: "tesla-cable-status", advanced: false,
  },
}
let open = null
let jump = 0, flash

export function closeAlphaWhy(restoreFocus = true) {
  if (!open) return
  const { box, anchor, listeners, observer } = open
  observer.disconnect()
  open = null
  for (const [target, type, fn, capture] of listeners) target.removeEventListener(type, fn, capture)
  box.hidePopover?.()
  box.remove()
  if (restoreFocus && anchor?.isConnected) anchor.focus({ preventScroll: true })
}

function button(text, tonal, onClick) {
  const element = document.createElement("button")
  element.type = "button"
  element.className = tonal ? "gx-btn gx-btn--tonal" : "gx-btn"
  element.textContent = text
  element.addEventListener("click", onClick)
  return element
}

export function showAlphaWhy(anchor, page = false, kind = "alpha") {
  const about = KINDS[kind] || KINDS.alpha
  closeAlphaWhy(false)
  const box = document.createElement("div")
  box.className = "gx-alpha-why gx-popover"
  box.setAttribute("popover", "manual")
  box.setAttribute("role", "dialog")
  box.setAttribute("aria-modal", "false")
  box.setAttribute("aria-labelledby", "gx-alpha-why-title")
  box.setAttribute("aria-describedby", "gx-alpha-why-text")
  box.tabIndex = -1
  const title = document.createElement("strong")
  title.id = "gx-alpha-why-title"
  title.className = "gx-alpha-why__title"
  title.innerHTML = '<i class="bi bi-lock-fill" aria-hidden="true"></i>'
  title.append(about.title)
  const text = document.createElement("p")
  text.id = "gx-alpha-why-text"
  text.textContent = about.text(page)
  // In Simple, the switch is hidden: say that the button shows Advanced settings.
  if (about.advanced) import("./settings.js").then(settings => {
    if (!settings.advancedSettingsShown() && text.isConnected) text.textContent += " This will switch Galaxy to Advanced view."
  }).catch(() => {})
  const error = document.createElement("p")
  error.className = "gx-alpha-why__error"
  error.setAttribute("role", "alert")
  error.hidden = true
  const actions = document.createElement("div")
  actions.className = "gx-alpha-why__actions"
  const close = button("Close", true, () => closeAlphaWhy())
  const go = button(about.go, false, async () => {
    go.disabled = true
    try {
      const { navigate } = await import("./router.js")
      if (about.advanced) {
        const settings = await import("./settings.js")
        if (!box.isConnected) return
        if (!await settings.showAdvancedSettings()) throw new Error()
      }
      if (!box.isConnected) return
      closeAlphaWhy(false)
      if (route.path !== "/settings/vehicle") navigate("/settings/vehicle")
      goToSetting(about.target)
    } catch {
      go.disabled = false
      error.textContent = about.advanced ? "Could not open Advanced settings. Try again." : "Could not open Vehicle Settings. Try again."
      error.hidden = false
    }
  })
  actions.append(close, go)
  box.append(title, text, error, actions)
  document.body.append(box)

  const rect = anchor.getBoundingClientRect()
  const width = Math.min(340, window.innerWidth - 16)
  const left = Math.max(8, Math.min(page ? rect.right - width : rect.left, window.innerWidth - width - 8))
  box.style.width = width + "px"
  box.style.left = left + "px"
  // Re-measure when the Advanced hint, a translated label or an error wraps onto another line.
  const position = () => {
    const height = box.getBoundingClientRect().height
    const below = rect.bottom + 8
    const above = rect.top - height - 8
    const top = below + height <= window.innerHeight - 8 ? below : above >= 8 ? above : (window.innerHeight - height) / 2
    box.style.top = Math.max(8, top) + "px"
  }

  const outside = event => { if (!box.contains(event.target) && !anchor.contains(event.target)) closeAlphaWhy(false) }
  const dismiss = event => { if (event.target !== box) closeAlphaWhy(false) }
  const keys = event => {
    if (event.key === "Escape") { event.stopPropagation(); event.preventDefault(); closeAlphaWhy() }
    else if (event.key === "Tab" && box.contains(document.activeElement)) {
      // Keep Tab inside the box while it is open.
      const first = close, last = go.disabled ? close : go
      if (event.shiftKey && (document.activeElement === first || document.activeElement === box)) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
  }
  const listeners = [[document, "pointerdown", outside, true], [window, "scroll", dismiss, true], [window, "resize", dismiss, false],
                     [document, "keydown", keys, true], [window, "hashchange", dismiss, false], [window, "popstate", dismiss, false]]
  for (const [target, type, fn, capture] of listeners) target.addEventListener(type, fn, capture)
  const observer = new ResizeObserver(position)
  open = { box, anchor, listeners, observer }
  box.showPopover?.()
  position()
  observer.observe(box)
  box.focus({ preventScroll: true })
}

// Bring a setting into view, focus it and flash it twice; pages rebuild while opening, so check until it stays put.
export function goToSetting(target, path = "/settings/vehicle") {
  const run = ++jump, started = performance.now()
  let landed = null, steady = 0, asked = 0
  clearTimeout(flash)
  document.querySelectorAll(".gx-row--found").forEach(row => row.classList.remove("gx-row--found"))
  // A page sliding out is inert (and has the leave class) until it is removed: skip its copy of the row.
  const leaving = ".gx-route-leave-active, .gx-panel-leave-active, .gx-route-enter-active, .gx-panel-enter-active"
  const shown = el => el.offsetParent !== null && el.getClientRects().length > 0 && !el.closest("[inert]") && !el.closest(leaving)
  const inView = el => { const r = el.getBoundingClientRect(); return r.bottom > 0 && r.top < window.innerHeight }
  // Clear of the top and bottom bars.
  const clear = el => { const r = el.getBoundingClientRect(); return r.top > 90 && r.bottom < window.innerHeight - 90 }
  const land = row => {
    if (!clear(row)) row.scrollIntoView({ block: "center" })
    row.classList.remove("gx-row--found")
    void row.offsetWidth
    row.classList.add("gx-row--found")
    clearTimeout(flash)
    flash = setTimeout(() => row.classList.remove("gx-row--found"), 1500)
    const control = row.querySelector('input[role="switch"]:not([disabled])') ||
      row.querySelector("button:not(.gx-alpha-cover):not([disabled]), select:not([disabled]), input:not([disabled])")
    if (!control && !row.hasAttribute("tabindex")) row.setAttribute("tabindex", "-1")
    ;(control || row).focus({ preventScroll: true })
    landed = row
  }
  const check = () => {
    if (run !== jump || route.path !== path) return
    const rows = [...document.querySelectorAll(`[data-setting="${target}"]`)]
    if (!landed) for (const row of rows) row.closest("details:not([open])")?.setAttribute("open", "")
    const row = rows.find(shown)
    // Already at Vehicle Settings with another tab showing: ask the page for its Vehicle tab.
    if (!row && path === "/settings/vehicle" && performance.now() - asked > 600) {
      asked = performance.now()
      import("./settings.js").then(settings => {
        if (run === jump && route.path === "/settings/vehicle") settings.showSettingsSection("vehicle")
      }).catch(() => {})
    }
    if (row && row === landed && inView(row)) { if (!document.querySelector(leaving)) steady++ }
    else if (row) { land(row); steady = 0 }
    if (steady < 4 && performance.now() - started < 6000) setTimeout(check, 150)
  }
  setTimeout(check, 50)
}
