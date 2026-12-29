import { reactive } from '../vendor/vue/vue.esm-browser.js'
import { haptic } from './haptics.js'

// The Controls page in view lends the bottom bar its own category switch while it is at a category root.
// `title` names the settings page in view for the breadcrumb, including one opened in place.
export const categoryBar = reactive({ page: null, title: null })

const TAP_TRAVEL = 5
const DRAG_TRAVEL = 7
const FLICK_TRAVEL = 24
const SETTLE_MS = 350
const FRICTION = 9

// A looping wheel. The active page changes only after the wheel settles.
export const ControlsCategorySelector = {
  props: {
    categories: { type: Array, required: true },
    selected: { type: String, required: true },
    resting: { type: String, default: '' },
    disabled: Boolean,
  },
  emits: ['select', 'edit'],
  data: () => ({ open: false, browsing: false, highlighted: 0, position: 0, velocity: 0, target: 0, frame: null,
    frameTime: null, mode: 'idle', gesture: null, suppressClick: false, focusOnCommit: false, settledAt: 0, stepSize: 124 }),
  computed: {
    chosen() { return this.categories.some(category => category.id === this.selected) },
    selectedIndex() {
      const id = this.chosen ? this.selected : this.resting
      return Math.max(0, this.categories.findIndex(category => category.id === id))
    },
    // Slots keep counting past either end; an index is the category a slot shows.
    centerSlot() { return Math.round(this.position) },
    centerIndex() { return this.wrap(this.centerSlot) },
    neighbors() {
      return Array.from({ length: 9 }, (_, i) => this.centerSlot + i - 4)
        .map(slot => ({ slot, offset: slot - this.position, category: this.categories[this.wrap(slot)] }))
    },
  },
  watch: {
    selected() { this.open = false; this.syncSelection() },
    resting() { if (!this.chosen) this.syncSelection() },
    disabled(value) { if (value) { this.open = false; this.gesture = null; this.syncSelection() } },
  },
  created() {
    this.position = this.selectedIndex
    this.target = this.position
  },
  mounted() {
    this.outsidePointer = event => { if ((this.open || this.browsing) && !this.$refs.picker?.contains(event.target)) this.close() }
    document.addEventListener('pointerdown', this.outsidePointer, true)
  },
  beforeUnmount() { this.stopMotion(); document.removeEventListener('pointerdown', this.outsidePointer, true) },
  methods: {
    wrap(slot) { const count = this.categories.length; return ((slot % count) + count) % count },
    nearestSlot(index) {
      const ahead = this.wrap(index - this.centerSlot)
      return this.centerSlot + (ahead > this.categories.length / 2 ? ahead - this.categories.length : ahead)
    },
    reducedMotion() { return globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true },
    stopMotion() {
      if (this.frame !== null) cancelAnimationFrame(this.frame)
      this.frame = null; this.frameTime = null; this.velocity = 0; this.mode = 'idle'
    },
    syncSelection() {
      this.stopMotion()
      this.gesture = null
      this.focusOnCommit = false
      this.position = this.nearestSlot(this.selectedIndex)
      this.target = this.position
    },
    commit() {
      this.position = this.centerSlot
      this.target = this.position
      this.settledAt = performance.now()
      this.stopMotion()
      const category = this.categories[this.centerIndex]
      if (!this.disabled && category && category.id !== this.selected) {
        haptic()
        this.$emit('select', category)
      }
      if (this.focusOnCommit) { this.focusOnCommit = false; this.focusCenter() }
    },
    schedule() {
      if (this.frame === null) this.frame = requestAnimationFrame(time => this.animate(time))
    },
    animate(time) {
      this.frame = null
      const dt = this.frameTime === null ? 0 : Math.min(0.04, Math.max(0, (time - this.frameTime) / 1000))
      this.frameTime = time
      if (this.mode === 'momentum') {
        this.position += this.velocity * dt
        this.velocity *= Math.exp(-FRICTION * dt)
        if (Math.abs(this.velocity) < 0.65) { this.target = this.centerSlot; this.mode = 'spring' }
      } else if (this.mode === 'spring') {
        this.velocity += (190 * (this.target - this.position) - 25 * this.velocity) * dt
        this.position += this.velocity * dt
        if (Math.abs(this.position - this.target) < 0.001 && Math.abs(this.velocity) < 0.01) {
          this.position = this.target
          this.commit()
          return
        }
      } else return
      this.schedule()
    },
    animateTo(slot) {
      if (this.disabled) return
      this.stopMotion()
      this.open = false
      this.target = slot
      if (this.reducedMotion() || this.position === this.target) { this.position = this.target; this.commit(); return }
      this.mode = 'spring'
      this.schedule()
    },
    choose(index) { this.animateTo(this.nearestSlot(index)) },
    step(direction, focus = false) { this.browsing = true; this.focusOnCommit = focus; this.animateTo(this.centerSlot + direction) },
    close() {
      this.open = this.browsing = false
      this.syncSelection()
    },
    itemStyle(offset) {
      const distance = Math.abs(offset)
      return { transform: `translate(-50%, -50%) translateX(${offset * this.stepSize}px) scale(${Math.max(0.76, 1 - distance * 0.09)})`,
        opacity: Math.max(0.08, 1 - distance * 0.24), zIndex: offset > -0.5 && offset <= 0.5 ? 11 : 1 }
    },
    focusCenter() { this.$nextTick(() => (this.$refs.picker?.querySelector('.gx-bar-more') || this.$refs.wheel?.querySelector('[data-center="true"]'))?.focus()) },
    toggle() {
      if (this.disabled) return
      this.open = !this.open
      if (this.open) { this.highlighted = this.selectedIndex; this.revealHighlighted(); this.$nextTick(() => this.$refs.list?.focus()) }
    },
    // Keyboards and screen readers click an item; touches and the mouse go through pointerUp.
    activate(item) {
      if (this.disabled) return
      if (this.mode === 'idle' && item.slot === this.centerSlot) this.toggle()
      else { this.browsing = true; this.animateTo(item.slot) }
    },
    suppressPointerClick(event) {
      if (!this.suppressClick) return
      this.suppressClick = false
      if (event.detail === 0) return
      event.preventDefault(); event.stopPropagation()
    },
    pointerDown(event) {
      if (this.disabled || !event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0)) return
      const spinning = this.mode === 'momentum', caught = spinning || this.mode === 'spring'
      const target = spinning ? this.centerSlot : this.target
      this.stopMotion()
      if (caught) { this.open = false; this.focusOnCommit = false }
      this.suppressClick = true
      const { left, width } = event.currentTarget.getBoundingClientRect()
      const reach = Math.max(1, Math.floor(width / 2 / this.stepSize))
      const chevron = !!event.target?.closest?.('.gx-category-picker__chevron')
      const offset = chevron ? 0 : Math.round((event.clientX - left - width / 2) / this.stepSize)
      this.gesture = { id: event.pointerId, x: event.clientX, y: event.clientY, position: this.position, target,
        chevron, offset: Math.max(-reach, Math.min(reach, offset)),
        axis: '', travel: 0, flicked: false, spinning, caught, samples: [{ x: event.clientX, time: event.timeStamp }] }
      this.mode = 'drag'
    },
    sample(event) {
      const samples = this.gesture.samples
      samples.push({ x: event.clientX, time: event.timeStamp })
      while (samples.length > 1 && samples[0].time < event.timeStamp - 100) samples.shift()
    },
    pointerMove(event) {
      const start = this.gesture
      if (!start || start.id !== event.pointerId) return
      const dx = event.clientX - start.x, dy = event.clientY - start.y
      start.travel = Math.max(start.travel, Math.hypot(dx, dy))
      if (!start.axis && Math.max(Math.abs(dx), Math.abs(dy)) > DRAG_TRAVEL) {
        start.axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y'
        if (start.axis === 'x') { this.browsing = true; this.open = false }
        event.currentTarget.setPointerCapture?.(event.pointerId)
      }
      if (start.axis === 'x') { this.position = start.position - dx / this.stepSize; this.sample(event) }
      else if (start.axis === 'y' && !start.caught && !start.flicked && Math.abs(dy) > FLICK_TRAVEL) {
        start.flicked = true
        if (this.open !== dy < 0) this.toggle()
      }
    },
    pointerUp(event) {
      const start = this.gesture
      if (!start || start.id !== event.pointerId) return
      const dx = event.clientX - start.x, dy = event.clientY - start.y
      const horizontal = start.axis === 'x' || (!start.axis && Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > DRAG_TRAVEL)
      if (horizontal) {
        this.browsing = true
        this.position = start.position - dx / this.stepSize
        this.sample(event)
        const first = start.samples[0], last = start.samples.at(-1)
        const elapsed = (last.time - first.time) / 1000
        const rawVelocity = elapsed > 0 ? -(last.x - first.x) / this.stepSize / elapsed : 0
        const velocity = Math.max(-30, Math.min(30, rawVelocity))
        this.gesture = null
        if (this.reducedMotion()) { this.commit(); return }
        this.velocity = velocity
        this.mode = Math.abs(velocity) >= 0.65 ? 'momentum' : 'spring'
        this.target = this.centerSlot
        this.frameTime = null
        this.schedule()
      } else {
        this.gesture = null
        const tapped = !start.axis && Math.max(Math.abs(dx), Math.abs(dy)) <= DRAG_TRAVEL
        if (tapped && start.offset && !start.spinning) { this.browsing = true; this.animateTo(start.target + start.offset); return }
        if (start.caught) { this.animateTo(start.target); return }
        this.mode = 'idle'
        const elsewhere = this.categories[this.centerIndex].id !== this.selected
        if (tapped && !start.offset && !start.chevron && !this.open && elsewhere) { this.commit(); return }
        const still = Math.max(start.travel, Math.hypot(dx, dy)) <= TAP_TRAVEL
        if (!start.offset && still && performance.now() - this.settledAt >= SETTLE_MS) this.toggle()
      }
    },
    pointerCancel() {
      const moving = this.gesture?.axis === 'x' || this.gesture?.caught
      this.gesture = null
      if (moving) this.animateTo(this.centerSlot)
      else this.syncSelection()
    },
    listKey(event) {
      if (event.key === 'Escape') { event.preventDefault(); this.close(); this.focusCenter(); return }
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); this.pick(this.highlighted); return }
      const rows = Math.ceil(this.categories.length / 2)
      const across = event.key === 'ArrowRight' ? this.highlighted + rows : event.key === 'ArrowLeft' ? this.highlighted - rows : null
      if (across !== null) {
        event.preventDefault()
        if (this.categories[across]) { this.highlighted = across; this.revealHighlighted() }
        return
      }
      const index = event.key === 'Home' ? 0 : event.key === 'End' ? this.categories.length - 1 :
        event.key === 'ArrowDown' ? this.highlighted + 1 : event.key === 'ArrowUp' ? this.highlighted - 1 : null
      if (index === null) return
      event.preventDefault()
      this.highlighted = Math.max(0, Math.min(this.categories.length - 1, index))
      this.revealHighlighted()
    },
    revealHighlighted() {
      this.$nextTick(() => this.$refs.list?.querySelector('[data-highlighted="true"]')?.scrollIntoView({ block: 'nearest' }))
    },
    pick(index) { this.browsing = false; this.focusOnCommit = true; this.choose(index) },
  },
  template: `<div ref="picker" class="gx-category-picker" :class="{ 'gx-category-picker--idle': !chosen }" :inert="disabled">
    <slot v-if="!open && !browsing && mode === 'idle'" :toggle="toggle"></slot>
    <button v-if="$slots.default && open" type="button" class="gx-icon-btn gx-bar-edit" title="Edit navigation shortcuts"
      aria-label="Edit navigation shortcuts" @click="close(); $emit('edit')"><i class="bi bi-pencil" aria-hidden="true"></i></button>
    <button v-else-if="$slots.default && browsing" type="button" class="gx-icon-btn gx-bar-edit" aria-label="Close categories"
      @click="close(); focusCenter()"><i class="bi bi-x-lg" aria-hidden="true"></i></button>
    <div v-if="!$slots.default || open || browsing || mode !== 'idle'" ref="wheel" class="gx-category-picker__wheel" role="group" aria-label="Settings categories"
      @keydown.esc.prevent="close(); focusCenter()"
      @pointerdown="pointerDown" @pointermove="pointerMove" @pointerup="pointerUp" @pointercancel="pointerCancel" @mousedown.prevent @click.capture="suppressPointerClick">
      <button v-for="item in neighbors" :key="item.slot" type="button" class="gx-category-picker__item"
        :style="itemStyle(item.offset)" :disabled="disabled" :data-center="item.slot === centerSlot"
        :tabindex="item.slot === centerSlot ? 0 : -1" :aria-label="item.slot === centerSlot ? item.category.label + ', open categories' : 'Select ' + item.category.label"
        :aria-current="item.category.id === selected ? 'true' : null"
        :aria-haspopup="item.slot === centerSlot ? 'listbox' : null" :aria-expanded="item.slot === centerSlot ? open : null"
        :aria-controls="item.slot === centerSlot ? 'gx-controls-category-list' : null"
        @click="activate(item)" @keydown.left.prevent="step(-1, true)" @keydown.right.prevent="step(1, true)">
        <i class="bi" :class="item.category.icon" aria-hidden="true"></i>{{ item.category.label }}<i v-if="item.slot === centerSlot" class="bi gx-category-picker__chevron" :class="open ? 'bi-chevron-up' : 'bi-chevron-down'" aria-hidden="true"></i>
      </button>
    </div>
    <div v-if="open" id="gx-controls-category-list" ref="list" class="gx-category-picker__list gx-popover" role="listbox" :style="{ '--rows': Math.ceil(categories.length / 2) }"
      aria-label="Settings category" tabindex="0" :aria-activedescendant="'gx-category-option-' + categories[highlighted].id" @keydown="listKey">
      <div v-for="(category, index) in categories" :id="'gx-category-option-' + category.id" :key="category.id"
        class="gx-category-picker__option" role="option" :aria-selected="category.id === selected"
        :data-highlighted="index === highlighted" @mousemove="highlighted = index" @click="pick(index)">
        <i class="bi" :class="category.icon" aria-hidden="true"></i><span>{{ category.label }}</span>
        <i v-if="category.id === selected" class="bi bi-check-lg" aria-hidden="true"></i>
      </div>
    </div>
  </div>`,
}
