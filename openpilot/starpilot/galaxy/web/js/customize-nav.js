import { GxDialog } from "./dialog.js"
import { BAR_DEFAULTS, barItems, HOME_SHORTCUTS, shortcuts, setBarPins, setPins } from "./shortcuts.js"
import { haptic } from "./haptics.js"

export const BarShortcuts = {
  props: { destinations: Array, current: String, open: Boolean },
  emits: ["go", "edit", "more"],
  data: () => ({ previous: false, next: false, scrolling: false, thumb: null }),
  computed: {
    items() { return barItems(this.destinations) },
    strips() {
      const fixed = this.items.find(item => item.path === shortcuts.fixed)
      const rest = this.items.filter(item => item !== fixed)
      const strips = fixed ? [{ fixed: true, items: [fixed] }] : []
      if (rest.length) strips.push({ fixed: false, items: rest })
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
    this.resize = new ResizeObserver(() => this.revealActive())
    this.resize.observe(this.$el)
  },
  watch: {
    active: { flush: "post", handler() { this.revealActive() } },
    strips: { flush: "post", handler() { this.revealActive() } },
  },
  beforeUnmount() { this.resize.disconnect(); clearTimeout(this.hideTimer); this.cancel() },
  methods: {
    onScroll() {
      this.updateEdges()
      clearTimeout(this.hideTimer)
      this.scrolling = true
      this.hideTimer = setTimeout(() => { this.scrolling = false }, 700)
    },
    updateEdges() {
      const strip = this.$el.querySelector('.gx-bar-strip')
      const max = strip ? strip.scrollWidth - strip.clientWidth : 0
      const offset = max > 2 ? Math.max(0, Math.min(max, strip.scrollLeft)) : 0
      this.previous = offset > 2
      this.next = max - offset > 2
      if (max <= 2) {
        this.thumb = null
        return
      }
      const width = Math.max(18, 100 * strip.clientWidth / strip.scrollWidth)
      this.thumb = { width: width + '%', left: (100 - width) * offset / max + '%' }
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
    wheel(event) {
      const strip = event.currentTarget
      if (event.ctrlKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY) || strip.scrollWidth <= strip.clientWidth) return
      event.preventDefault()
      strip.scrollLeft += event.deltaY
    },
    start(event) {
      if (!event.isPrimary || event.button !== 0) return
      this.cancel()
      this.held = false
      const strip = event.currentTarget.closest('.gx-bar-strip')
      this.origin = { x: event.clientX, y: event.clientY, left: strip?.scrollLeft }
      if (strip && event.pointerType === 'mouse') event.currentTarget.setPointerCapture(event.pointerId)
      this.timer = setTimeout(() => this.edit(), 550)
    },
    move(event) {
      if (!this.origin) return
      const dx = event.clientX - this.origin.x
      if (!this.held && Math.hypot(dx, event.clientY - this.origin.y) <= 10) return
      if (event.pointerType !== 'mouse' || this.origin.left == null) return this.cancel()
      clearTimeout(this.timer)
      this.held = true
      event.currentTarget.closest('.gx-bar-strip').scrollLeft = this.origin.left - dx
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
    <div v-for="strip in strips" :key="strip.fixed ? 'fixed' : 'moving'" :class="strip.fixed ? 'gx-bar-fixed' : 'gx-bar-lane'">
      <div @scroll.passive="onScroll" @wheel="wheel" :class="strip.fixed ? 'gx-bar-anchor' : ['gx-bar-strip', { previous, next }]">
        <button v-for="item in strip.items" :key="item.path" type="button" :title="item.name"
          :aria-label="item.path === '/settings' ? 'Toggles' : item.name" :aria-current="active === item ? 'page' : null"
          @pointerdown="start" @pointermove="move" @pointerup="cancel" @pointerleave="cancel" @pointercancel="cancel"
          @contextmenu.prevent="edit" @click="visit($event, item)">
          <i class="bi" :class="item.icon" aria-hidden="true"></i>
          <i v-if="strip.fixed" class="bi bi-pin-angle-fill gx-bar-pin" aria-hidden="true"></i>
          <span>{{ item.path === '/settings' ? 'Toggles' : item.short }}</span>
        </button>
      </div>
      <div v-if="!strip.fixed && thumb" class="gx-bar-track" :class="{ scrolling }" aria-hidden="true">
        <span :style="thumb"></span>
      </div>
    </div>
    <button type="button" class="gx-bar-more" :aria-label="open ? 'Close menu' : 'More'" :aria-expanded="open"
      :aria-controls="open ? 'gx-controls-category-list' : null"
      :aria-current="!active && current !== '/' ? 'location' : null" @click="$emit('more')">
      <i class="bi" :class="open ? 'bi-x-lg' : 'bi-three-dots-vertical'" aria-hidden="true"></i>
    </button>
  </div>`,
}

const move = (list, index, target) => {
  const next = list.slice()
  if (index < 0 || target < 0 || target >= next.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}

const InlineOrder = {
  props: { count: Number },
  emits: ["close"],
  template: `<div class="gx-bar-order">
    <header><strong>Manage bar</strong><small>{{ count }} on bar</small><slot name="actions" /></header>
    <slot />
  </div>`,
}

// Home and the bottom bar have separate pins; nothing changes until Save.
export const CustomizeNav = {
  name: "CustomizeNav",
  components: { GxDialog, InlineOrder },
  props: { destinations: { type: Array, required: true }, bar: Boolean },
  emits: ["close"],
  data() {
    return { filter: "", HOME_SHORTCUTS, pins: (this.bar ? shortcuts.bar : shortcuts.pins).slice(), fixed: shortcuts.fixed }
  },
  computed: {
    known() { return new Map(this.destinations.map(item => [item.path, item])) },
    hasFixed() { return this.bar && this.pins.includes(this.fixed) },
    chosen() {
      const paths = this.hasFixed ? [this.fixed, ...this.pins.filter(path => path !== this.fixed)] : this.pins
      return paths.map(path => this.known.get(path) || { path, name: path, icon: "bi-question-circle", missing: true })
    },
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
    shift(index, step) {
      // Keep the pinned shortcut's original position for when it is unpinned.
      const target = index + step
      if (this.hasFixed) {
        if (index === 0 || target === 0) return
        const savedIndex = i => this.pins.indexOf(this.chosen[i]?.path)
        this.pins = move(this.pins, savedIndex(index), savedIndex(target))
      } else this.pins = move(this.pins, index, target)
    },
    save() { if (this.bar) setBarPins(this.pins, this.fixed); else setPins(this.pins); this.$emit("close") },
  },
  template: `<component :is="bar ? 'InlineOrder' : 'GxDialog'" v-bind="bar ? { count: pins.length } : { labelledby: 'gx-customize-title' }" class="gx-customize" @close="$emit('close')">
    <h3 v-if="!bar" id="gx-customize-title" tabindex="-1" autofocus>Home shortcuts</h3>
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
            <template v-if="!bar || fixed !== item.path">
              <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' up'" :disabled="index === (hasFixed ? 1 : 0)" @click="shift(index, -1)"><i class="bi bi-arrow-up" aria-hidden="true"></i></button>
              <button type="button" class="gx-icon-btn" :aria-label="'Move ' + item.name + ' down'" :disabled="index === chosen.length - 1" @click="shift(index, 1)"><i class="bi bi-arrow-down" aria-hidden="true"></i></button>
            </template>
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
  </component>`,
}
