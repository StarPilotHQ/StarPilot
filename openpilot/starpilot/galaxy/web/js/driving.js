import { WikiHelp } from './wiki-help.js'
import { GxState } from "./state.js"
import { MenuTile } from "./menu-tile.js"
export const DRIVING_PAGES = Object.freeze({
  aol: "aol",
  curve: "curve",
  slc: "slc",
  torque: "torque",
  profiles: "profiles",
  traffic: "traffic",
  lane: "lane",
  lane_change: "lane_change",
})

export const DRIVING_GROUPS = Object.freeze([
  { title: "Steering & buttons", items: [
    { page: "aol", icon: "bi-arrow-left-right", title: "Always On Lateral", detail: "Steering assistance independent of cruise control" },
    { page: "lane", icon: "bi-signpost-split", title: "Lane centering", detail: "Steering behavior" },
    { page: "lane_change", icon: "bi-shuffle", title: "Lane changes", detail: "Lane-change choices" },
    { page: "torque", icon: "bi-sliders", title: "Torque tuning", detail: "Steering tune and vehicle source" },
  ] },
  { title: "Speed & longitudinal", items: [
    { page: "curve", icon: "bi-bezier2", title: "Curve Speed Controller", detail: "Curve-speed choices" },
    { page: "slc", icon: "bi-sign-stop", title: "Speed Limit Controller", detail: "Dashboard and qualified vision source choices" },
    { page: "profiles", icon: "bi-speedometer2", title: "Longitudinal profiles", detail: "Acceleration, braking, and following profiles" },
    { page: "traffic", icon: "bi-cone-striped", title: "Traffic Mode", detail: "Follow, jerk, and profile curves" },
  ] },
])

export function drivingPage(path) {
  const match = /^\/driving\/([a-z_]+)$/.exec(path)
  return match && DRIVING_PAGES[match[1]] || null
}

export const DrivingPage = {
  components: { WikiHelp, GxState, MenuTile },
  props: { mode: { type: String, required: true }, go: { type: Function, required: true } },
  data: () => ({ groups: DRIVING_GROUPS }),
  template: `
    <section class="gx-driving" aria-label="Driving features">
      <header class="gx-settings__header gx-page-header"><div><h1>Driving Settings</h1>
        <p>Choose how StarPilot steers and controls speed.</p></div><WikiHelp /></header>
      <GxState v-if="mode !== 'local'">Local driving settings are unavailable in preview.</GxState>
      <template v-else>
        <section v-for="group in groups" :key="group.title" class="gx-driving__group">
          <h2>{{ group.title }}</h2>
          <div class="gx-grid">
            <MenuTile v-for="item in group.items" :key="item.page" :icon="item.icon" :title="item.title" :description="item.detail" @select="go('/driving/' + item.page)" />
          </div>
        </section>
        <div class="gx-driving__extras gx-actions"><button type="button" class="gx-btn gx-btn--tonal" @click="go('/driving/longitudinal-curves')">Edit longitudinal curves</button>
          <button type="button" class="gx-btn gx-btn--tonal" @click="go('/tuning/plots')">Live plots</button>
          <button type="button" class="gx-btn gx-btn--tonal" @click="go('/tuning')">Tuning & Analysis</button></div>
      </template>
    </section>`,
}
