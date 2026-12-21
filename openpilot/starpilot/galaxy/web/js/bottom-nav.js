export const NAV = Object.freeze([
  { name: "Home", path: "/", icon: "bi-house-fill" },
  { name: "Controls", path: "/settings", icon: "bi-toggle-on" },
  { name: "Navigation", path: "/navigation", icon: "bi-signpost-split" },
  { name: "Updates", path: "/system", icon: "bi-arrow-repeat" },
  { name: "Routes", path: "/recordings", icon: "bi-camera-reels" },
])

export function primaryTab(path) {
  if (path === "/") return 0
  if (path === "/navigation") return 2
  if (path === "/system") return 3
  if (path === "/settings" || path.startsWith("/settings/") || path.startsWith("/controls/")) return 1
  if (path === "/recordings" || path.startsWith("/recordings/")) return 4
  return 1
}

export const BottomNav = {
  props: { path: { type: String, required: true } },
  emits: ["navigate"],
  computed: { activeTab() { return primaryTab(this.path) } },
  data: () => ({ tabs: NAV }),
  template: `<nav class="blur-nav" aria-label="Primary navigation" :style="{'--active-tab': activeTab}">
    <span class="gx-nav-indicator" aria-hidden="true"></span>
    <button v-for="(item, index) in tabs" :key="item.path" type="button" class="nav-item"
      :class="{active: index === activeTab}" :aria-current="index === activeTab ? 'page' : null" @click="$emit('navigate', item.path)">
      <i class="bi" :class="item.icon" aria-hidden="true"></i><span>{{ item.name }}</span>
    </button>
  </nav>`,
}
