import { requestJson } from "./startup.js"

// Only validated RGB values cross the package boundary. Stylesheets stay part of Galaxy.
let generation = 0
export function applyStarBoard(color) {
  generation++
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
  try {
    const { accent, surfaces = [] } = await requestJson("./api/zerog/appearance")
    if (request === generation) {
      applyStarBoard(accent)
      return surfaces
    }
  } catch {
    if (request === generation) applyStarBoard(null)
  }
}
