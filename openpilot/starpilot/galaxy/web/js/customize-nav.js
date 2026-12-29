import { GxDialog } from "./dialog.js"
import { BAR_DEFAULTS, barItems, HOME_SHORTCUTS, shortcuts, setBarPins, setPins } from "./shortcuts.js"
import { haptic } from "./haptics.js"

export const BarShortcuts = {
  props: { destinations: Array, current: String },
  emits: ["go", "edit", "more"],
  computed: {
    items() { return barItems(this.destinations) },
    active() {
      const match = this.items.filter(item => this.current === item.path || this.current.startsWith(item.path + "/"))
        .sort((a, b) => b.path.length - a.path.length)[0]
      return match || (this.current.startsWith("/controls/") && this.items.find(item => item.path === "/settings"))
    },
  },
  beforeUnmount() { this.cancel() },
  methods: {
    start(event, index) {
      if (!event.isPrimary || event.button !== 0) return
      this.cancel()
      this.held = false
      this.origin = [event.clientX, event.clientY]
      this.timer = setTimeout(() => this.edit(index), 550)
    },
    move(event) {
      if (this.origin && Math.hypot(event.clientX - this.origin[0], event.clientY - this.origin[1]) > 10) this.cancel()
    },
    cancel() { clearTimeout(this.timer); this.origin = null },
    edit(index) {
      this.cancel()
      if (this.held) return
      this.held = true
      haptic()
      this.$emit("edit", index)
    },
    visit(event, item) {
      if (!this.held || !event.detail) this.$emit("go", item.path)
      this.held = false
    },
  },
  template: `<div class="gx-bar-links">
    <button v-for="(item, index) in items" :key="item.path" type="button" :title="item.name"
      :aria-label="item.path === '/settings' ? 'Toggles' : item.name" :aria-current="active === item ? 'page' : null"
      @pointerdown="start($event, index)" @pointermove="move" @pointerup="cancel" @pointerleave="cancel" @pointercancel="cancel"
      @contextmenu.prevent="edit(index)" @click="visit($event, item)">
      <i class="bi" :class="item.icon" aria-hidden="true"></i>
      <span>{{ item.path === '/settings' ? 'Toggles' : item.short }}</span>
    </button>
    <button type="button" class="gx-bar-more" aria-haspopup="listbox" aria-label="More"
      :aria-current="!active && current !== '/' ? 'location' : null" @click="$emit('more')">
      <i class="bi bi-three-dots" aria-hidden="true"></i><span>More</span>
    </button>
  </div>`,
}

const move = (list, index, step) => {
  const next = list.slice()
  const target = index + step
  if (target < 0 || target >= next.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}

// Home and the bottom bar have separate pins; nothing changes until Save.
export const CustomizeNav = {
  name: "CustomizeNav",
  components: { GxDialog },
  props: { destinations: { type: Array, required: true }, barIndex: { type: Number, default: -1 } },
  emits: ["close"],
  data() {
    const bar = this.barIndex >= 0
    return { bar, slotIndex: this.barIndex, filter: "", HOME_SHORTCUTS,
      pins: bar ? barItems(this.destinations).map(item => item.path) : shortcuts.pins.slice() }
  },
  computed: {
    known() { return new Map(this.destinations.map(item => [item.path, item])) },
    chosen() { return this.pins.map(path => this.known.get(path) || { path, name: path, icon: "bi-question-circle", missing: true }) },
    full() { return this.pins.length >= HOME_SHORTCUTS },
    choices() {
      const taken = new Set(this.bar ? [this.pins[this.slotIndex]] : this.pins)
      const query = this.filter.trim().toLowerCase()
      return this.destinations.filter(item => item.path !== "/" && !taken.has(item.path) &&
        (!query || [item.name, item.description, item.group].some(text => text?.toLowerCase().includes(query))))
    },
    groups() {
      const groups = new Map()
      for (const item of this.choices) groups.set(item.group, [...(groups.get(item.group) || []), item])
      return [...groups].map(([name, items]) => ({ name, items }))
    },
  },
  methods: {
    add(path) {
      if (!this.bar) { if (!this.full) this.pins = [...this.pins, path]; return }
      const other = this.pins.indexOf(path)
      if (other !== -1) this.pins[other] = this.pins[this.slotIndex]
      this.pins[this.slotIndex] = path
      this.filter = ""
    },
    reset() { this.pins = this.bar ? [...BAR_DEFAULTS] : [] },
    remove(path) { this.pins = this.pins.filter(item => item !== path) },
    shift(index, step) { this.pins = move(this.pins, index, step) },
    save() { if (this.bar) setBarPins(this.pins); else setPins(this.pins); this.$emit("close") },
  },
  template: `<GxDialog labelledby="gx-customize-title" class="gx-customize" @close="$emit('close')">
    <h3 id="gx-customize-title">{{ bar ? 'Navigation shortcuts' : 'Home shortcuts' }}</h3>
    <div v-if="bar" class="gx-bar-links gx-bar-preview">
      <button v-for="(item, i) in chosen" :key="item.path" type="button" :aria-pressed="slotIndex === i"
        :title="item.name" @click="slotIndex = i; filter = ''">
        <i class="bi" :class="item.icon" aria-hidden="true"></i><span>{{ item.path === '/settings' ? 'Toggles' : item.short }}</span>
      </button>
    </div>
    <p v-else class="gx-note">{{ pins.length ? 'Home shows six shortcuts. Your pinned pages come first in this order, and the pages you visit most fill the rest.' : 'Home shows the six pages you visit most. Pin up to six to keep specific ones there instead.' }}</p>
    <label class="gx-sr-only" for="gx-customize-filter">Find a page to pin</label>
    <input id="gx-customize-filter" v-model="filter" class="gx-field" type="search" autocomplete="off" :placeholder="bar ? 'Replace ' + chosen[slotIndex].name + ' with…' : 'Find a page or tool to pin'">
    <p v-if="full" class="gx-note" role="status">Unpin a shortcut to add another.</p>
    <div class="gx-customize__scroll">
      <template v-if="!bar && chosen.length"><h4>Pinned ({{ pins.length }} of {{ HOME_SHORTCUTS }})</h4>
        <ol class="gx-list gx-customize__chosen" aria-label="Pinned shortcuts">
          <li v-for="(item, index) in chosen" :key="item.path" class="gx-list-row gx-customize__row">
            <i class="bi" :class="item.icon" aria-hidden="true"></i>
            <span class="gx-customize__name">{{ item.name }}<small v-if="item.missing">Not available here</small></span>
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' up'" :disabled="index === 0" @click="shift(index, -1)"><i class="bi bi-arrow-up" aria-hidden="true"></i></button>
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' down'" :disabled="index === chosen.length - 1" @click="shift(index, 1)"><i class="bi bi-arrow-down" aria-hidden="true"></i></button>
            <button type="button" class="gx-icon-btn" :aria-label="'Unpin ' + item.name" @click="remove(item.path)"><i class="bi bi-pin-angle-fill" aria-hidden="true"></i></button>
          </li>
        </ol>
      </template>
      <section v-for="group in groups" :key="group.name" :aria-label="group.name"><h4>{{ group.name }}</h4>
        <ul class="gx-list gx-customize__choices"><li v-for="item in group.items" :key="item.path">
          <button type="button" class="gx-list-row gx-customize__choice" :disabled="full" @click="add(item.path)">
            <i class="bi" :class="item.icon" aria-hidden="true"></i>
            <span class="gx-customize__name">{{ bar && item.path === '/settings' ? 'Toggles' : item.name }}</span>
            <i class="bi gx-customize__add" :class="bar && pins.includes(item.path) ? 'bi-arrow-left-right' : 'bi-pin-angle'" aria-hidden="true"></i><span class="gx-sr-only">{{ bar ? 'Pin to navigation' : 'Pin to Home' }}</span>
          </button></li></ul></section>
      <p v-if="!groups.length" class="gx-note">Nothing else matches.</p>
    </div>
    <template #actions>
      <button type="button" class="gx-btn gx-btn--text" :disabled="!pins.length" @click="reset">{{ bar ? 'Reset' : 'Unpin all' }}</button>
      <button type="button" class="gx-btn gx-btn--text" @click="$emit('close')">Cancel</button>
      <button type="button" class="gx-btn" @click="save">Save</button>
    </template>
  </GxDialog>`,
}
