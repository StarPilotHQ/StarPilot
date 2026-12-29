import { GxDialog } from "./dialog.js"
import { BAR_DEFAULTS, barItems, HOME_SHORTCUTS, shortcuts, setBarPins, setPins } from "./shortcuts.js"
import { haptic } from "./haptics.js"

export const BarShortcuts = {
  props: { destinations: Array, current: String },
  emits: ["go", "edit", "more"],
  data: () => ({ previous: false, next: false }),
  computed: {
    items() { return barItems(this.destinations) },
    strips() {
      const fixed = this.items.find(item => item.path === shortcuts.fixed)
      const rest = this.items.filter(item => item !== fixed)
      const strips = fixed ? [{ fixed: true, items: [fixed], slots: 1 }] : []
      if (rest.length) strips.push({ fixed: false, items: rest, slots: Math.min(rest.length, fixed ? 2 : 3) })
      return strips
    },
    active() {
      const match = this.items.filter(item => this.current === item.path || this.current.startsWith(item.path + "/"))
        .sort((a, b) => b.path.length - a.path.length)[0]
      return match || (this.current.startsWith("/controls/") && this.items.find(item => item.path === "/settings"))
    },
  },
  mounted() {
    this.revealActive()
    this.resize = new ResizeObserver(() => this.updateEdges())
    this.resize.observe(this.$el)
  },
  watch: {
    active: { flush: "post", handler() { this.revealActive() } },
    strips: { flush: "post", handler() { this.revealActive() } },
  },
  beforeUnmount() { this.resize.disconnect(); this.cancel() },
  methods: {
    updateEdges() {
      const strip = this.$el.querySelector('.gx-bar-strip')
      this.previous = !!strip && strip.scrollLeft > 1
      this.next = !!strip && strip.scrollWidth - strip.clientWidth - strip.scrollLeft > 1
    },
    scrollByItem(direction) {
      const strip = this.$el.querySelector('.gx-bar-strip')
      strip.scrollBy({ left: direction * strip.firstElementChild.offsetWidth,
        behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
    },
    revealActive() {
      this.updateEdges()
      const strip = this.$el.querySelector('.gx-bar-strip')
      const button = strip?.querySelector('[aria-current]')
      if (!button) return
      const left = button.offsetLeft, right = left + button.offsetWidth
      if (left < strip.scrollLeft) strip.scrollLeft = left
      else if (right > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = right - strip.clientWidth
    },
    start(event) {
      if (!event.isPrimary || event.button !== 0) return
      this.cancel()
      this.held = false
      this.origin = [event.clientX, event.clientY]
      this.timer = setTimeout(() => this.edit(), 550)
    },
    move(event) {
      if (this.origin && Math.hypot(event.clientX - this.origin[0], event.clientY - this.origin[1]) > 10) this.cancel()
    },
    cancel() { clearTimeout(this.timer); this.origin = null },
    edit() {
      this.cancel()
      if (this.held) return
      this.held = true
      haptic()
      this.$emit("edit")
    },
    visit(event, item) {
      if (!this.held || !event.detail) this.$emit("go", item.path)
      this.held = false
    },
  },
  template: `<div class="gx-bar-links">
    <template v-for="strip in strips" :key="strip.fixed ? 'fixed' : 'moving'">
    <button v-if="strip.items.length > strip.slots" type="button" class="gx-bar-arrow" :disabled="!previous"
      aria-label="Previous shortcut" @click="scrollByItem(-1)"><i class="bi bi-chevron-left" aria-hidden="true"></i></button>
    <div @scroll.passive="updateEdges"
      :class="strip.fixed ? 'gx-bar-fixed' : ['gx-bar-strip', { 'gx-bar-strip--scroll': strip.items.length > strip.slots }]"
      :style="{ '--slots': strip.slots }">
      <button v-for="item in strip.items" :key="item.path" type="button" :title="item.name"
        :aria-label="item.path === '/settings' ? 'Toggles' : item.name" :aria-current="active === item ? 'page' : null"
        @pointerdown="start" @pointermove="move" @pointerup="cancel" @pointerleave="cancel" @pointercancel="cancel"
        @contextmenu.prevent="edit" @click="visit($event, item)">
        <i class="bi" :class="item.icon" aria-hidden="true"></i>
        <span>{{ item.path === '/settings' ? 'Toggles' : item.short }}</span>
      </button>
    </div>
    <button v-if="strip.items.length > strip.slots" type="button" class="gx-bar-arrow" :disabled="!next"
      aria-label="Next shortcut" @click="scrollByItem(1)"><i class="bi bi-chevron-right" aria-hidden="true"></i></button>
    </template>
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
  props: { destinations: { type: Array, required: true }, bar: Boolean },
  emits: ["close"],
  data() {
    return { filter: "", HOME_SHORTCUTS, pins: (this.bar ? shortcuts.bar : shortcuts.pins).slice(), fixed: shortcuts.fixed }
  },
  computed: {
    known() { return new Map(this.destinations.map(item => [item.path, item])) },
    chosen() { return this.pins.map(path => this.known.get(path) || { path, name: path, icon: "bi-question-circle", missing: true }) },
    full() { return !this.bar && this.pins.length >= HOME_SHORTCUTS },
    choices() {
      const taken = new Set(this.pins)
      const query = this.filter.trim().toLowerCase()
      return this.destinations.filter(item => item.path !== "/" && ((this.bar && query) || !taken.has(item.path)) &&
        (!query || [this.label(item), item.name, item.description, item.group].some(text => text?.toLowerCase().includes(query))))
    },
    groups() {
      const groups = new Map()
      for (const item of this.choices) groups.set(item.group, [...(groups.get(item.group) || []), item])
      return [...groups].map(([name, items]) => ({ name, items }))
    },
  },
  methods: {
    label(item) { return this.bar && item.path === "/settings" ? "Toggles" : item.name },
    add(path) { if (!this.full && !this.pins.includes(path)) this.pins.push(path) },
    toggleFixed(path) { this.fixed = this.fixed === path ? null : path },
    reset() { this.pins = this.bar ? [...BAR_DEFAULTS] : []; this.fixed = this.bar ? BAR_DEFAULTS[0] : null },
    remove(path) {
      this.pins = this.pins.filter(item => item !== path)
      if (this.fixed === path) this.fixed = null
    },
    shift(index, step) { this.pins = move(this.pins, index, step) },
    save() { if (this.bar) setBarPins(this.pins, this.fixed); else setPins(this.pins); this.$emit("close") },
  },
  template: `<GxDialog labelledby="gx-customize-title" class="gx-customize" @close="$emit('close')">
    <h3 id="gx-customize-title" tabindex="-1" autofocus>{{ bar ? 'Navigation shortcuts' : 'Home shortcuts' }}</h3>
    <p v-if="!bar" class="gx-note">{{ pins.length ? 'Home shows six shortcuts. Your pinned pages come first in this order, and the pages you visit most fill the rest.' : 'Home shows the six pages you visit most. Pin up to six to keep specific ones there instead.' }}</p>
    <label class="gx-sr-only" for="gx-customize-filter">Find a page to pin</label>
    <input id="gx-customize-filter" v-model="filter" class="gx-field" type="search" autocomplete="off" placeholder="Find a page or tool to pin">
    <p v-if="full" class="gx-note" role="status">Unpin a shortcut to add another.</p>
    <div class="gx-customize__scroll">
      <template v-if="chosen.length && !(bar && filter.trim())"><h4>{{ bar ? 'In navigation' : 'Pinned' }} ({{ pins.length }}<template v-if="!bar"> of {{ HOME_SHORTCUTS }}</template>)</h4>
        <ol class="gx-list gx-customize__chosen" :aria-label="bar ? 'Navigation shortcuts' : 'Pinned shortcuts'">
          <li v-for="(item, index) in chosen" :key="item.path" class="gx-list-row gx-customize__row">
            <button v-if="bar" type="button" class="gx-icon-btn" :aria-label="'Pin ' + label(item) + ' next to Home'"
              :aria-pressed="fixed === item.path" :title="fixed === item.path ? 'Unpin from Home button' : 'Pin next to Home'" @click="toggleFixed(item.path)">
              <i class="bi" :class="fixed === item.path ? 'bi-pin-angle-fill' : 'bi-pin-angle'" aria-hidden="true"></i>
            </button>
            <i v-else class="bi" :class="item.icon" aria-hidden="true"></i>
            <span class="gx-customize__name">{{ label(item) }}<small v-if="item.missing">Not available here</small><small v-else-if="bar && fixed === item.path">Next to Home</small></span>
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' up'" :disabled="index === 0" @click="shift(index, -1)"><i class="bi bi-arrow-up" aria-hidden="true"></i></button>
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' down'" :disabled="index === chosen.length - 1" @click="shift(index, 1)"><i class="bi bi-arrow-down" aria-hidden="true"></i></button>
            <button type="button" class="gx-icon-btn" :aria-label="(bar ? 'Remove ' : 'Unpin ') + label(item)" @click="remove(item.path)"><i class="bi" :class="bar ? 'bi-dash-circle' : 'bi-pin-angle-fill'" aria-hidden="true"></i></button>
          </li>
        </ol>
      </template>
      <section v-for="group in groups" :key="group.name" :aria-label="group.name"><h4>{{ group.name }}</h4>
        <ul class="gx-list gx-customize__choices"><li v-for="item in group.items" :key="item.path">
          <button type="button" class="gx-list-row gx-customize__choice" :disabled="full" @click="pins.includes(item.path) ? remove(item.path) : add(item.path)">
            <i class="bi" :class="item.icon" aria-hidden="true"></i>
            <span class="gx-customize__name">{{ label(item) }}</span>
            <i class="bi gx-customize__add" :class="!bar ? 'bi-pin-angle' : pins.includes(item.path) ? 'bi-dash-circle' : 'bi-plus-circle'" aria-hidden="true"></i>
            <span class="gx-sr-only">{{ !bar ? 'Pin to Home' : pins.includes(item.path) ? 'Unpin from navigation' : 'Pin to navigation' }}</span>
          </button></li></ul></section>
      <p v-if="!groups.length" class="gx-note">Nothing else matches.</p>
    </div>
    <template #actions>
      <button type="button" class="gx-btn gx-btn--text" :disabled="!bar && !pins.length" @click="reset">{{ bar ? 'Reset' : 'Unpin all' }}</button>
      <button type="button" class="gx-btn gx-btn--text" @click="$emit('close')">Cancel</button>
      <button type="button" class="gx-btn" @click="save">Save</button>
    </template>
  </GxDialog>`,
}
