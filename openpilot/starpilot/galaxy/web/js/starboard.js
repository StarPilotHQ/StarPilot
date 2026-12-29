import { shallowRef } from "../vendor/vue/vue.esm-browser.js"
import { requestJson } from "./startup.js"

// Only validated RGB values cross the package boundary. Stylesheets stay part of Galaxy.
export const moduleSurfaces = shallowRef([])
let generation = 0
let colorRevision = 0

export function clearStarBoard() {
  generation++
  moduleSurfaces.value = []
  applyStarBoard(null)
}

export function applyStarBoard(color) {
  colorRevision++
  const root = document.documentElement
  if (typeof color === "string" && /^#[0-9A-Fa-f]{6}$/.test(color)) {
    root.style.setProperty("--starboard-accent", color)
    root.dataset.starboard = "active"
  } else {
    root.style.removeProperty("--starboard-accent")
    delete root.dataset.starboard
  }
}

export async function loadStarBoard() {
  const request = ++generation
  const revision = colorRevision
  try {
    const { accent, surfaces = [] } = await requestJson("./api/zerog/appearance")
    if (request !== generation) return
    moduleSurfaces.value = surfaces
    if (revision === colorRevision) applyStarBoard(accent)
  } catch {
    // Keep the last confirmed appearance until the session ends or a refresh succeeds.
  }
}
