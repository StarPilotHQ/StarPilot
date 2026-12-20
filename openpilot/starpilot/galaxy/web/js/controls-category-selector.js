import { haptic } from './haptics.js'

// A continuous wheel. The active Controls page changes only after the wheel settles.
export const ControlsCategorySelector = {
  props: {
    categories: { type: Array, required: true },
    selected: { type: String, required: true },
    disabled: Boolean,
  },
  emits: ['select'],
  data: () => ({ open: false, highlighted: 0, position: 0, velocity: 0, target: 0, frame: null,
    frameTime: null, mode: 'idle', gesture: null, suppressClick: false, focusOnCommit: false, stepSize: 86 }),
  computed: {
    chromium() { return /Chrome|Chromium|Edg\//.test(globalThis.navigator?.userAgent || '') },
    selectedIndex() { return Math.max(0, this.categories.findIndex(category => category.id === this.selected)) },
    current() { return this.categories[this.selectedIndex] },
    centerIndex() { return Math.round(this.position) },
    neighbors() {
      return Array.from({ length: 9 }, (_, i) => this.centerIndex + i - 4)
        .filter(index => index >= 0 && index < this.categories.length)
        .map(index => ({ index, offset: index - this.position, category: this.categories[index] }))
    },
  },
  watch: {
    selected() { this.open = false; this.syncSelection() },
    disabled(value) { if (value) { this.open = false; this.gesture = null; this.syncSelection() } },
  },
  mounted() {
    this.position = this.selectedIndex
    this.target = this.position
    this.outsidePointer = event => { if (this.open && !this.$refs.picker?.contains(event.target)) this.open = false }
    document.addEventListener('pointerdown', this.outsidePointer, true)
  },
  beforeUnmount() { this.stopMotion(); document.removeEventListener('pointerdown', this.outsidePointer, true) },
  methods: {
    clamp(position) { return Math.max(0, Math.min(this.categories.length - 1, position)) },
    reducedMotion() { return globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true },
    stopMotion() {
      if (this.frame !== null) cancelAnimationFrame(this.frame)
      this.frame = null; this.frameTime = null; this.velocity = 0; this.mode = 'idle'
    },
    syncSelection() {
      this.stopMotion()
      this.gesture = null
      this.focusOnCommit = false
      this.position = this.selectedIndex
      this.target = this.position
    },
    commit() {
      this.position = Math.round(this.position)
      this.target = this.position
      this.stopMotion()
      const category = this.categories[this.position]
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
        this.position = this.clamp(this.position + this.velocity * dt)
        if ((this.position === 0 && this.velocity < 0) || (this.position === this.categories.length - 1 && this.velocity > 0)) {
          this.commit()
          return
        }
        this.velocity *= Math.exp(-4.5 * dt)
        if (Math.abs(this.velocity) < 0.65) { this.target = Math.round(this.position); this.mode = 'spring' }
      } else if (this.mode === 'spring') {
        this.velocity += (190 * (this.target - this.position) - 25 * this.velocity) * dt
        this.position = this.clamp(this.position + this.velocity * dt)
        if ((this.position === 0 && this.velocity < 0) || (this.position === this.categories.length - 1 && this.velocity > 0)) {
          this.commit()
          return
        }
        if (Math.abs(this.position - this.target) < 0.001 && Math.abs(this.velocity) < 0.01) {
          this.position = this.target
          this.commit()
          return
        }
      } else return
      this.schedule()
    },
    animateTo(position) {
      if (this.disabled) return
      this.stopMotion()
      this.open = false
      this.target = this.clamp(Math.round(position))
      if (this.reducedMotion() || this.position === this.target) { this.position = this.target; this.commit(); return }
      this.mode = 'spring'
      this.schedule()
    },
    choose(index) { this.animateTo(index) },
    step(direction, focus = false) { this.focusOnCommit = focus; this.animateTo(this.centerIndex + direction) },
    itemStyle(offset) {
      const distance = Math.abs(offset)
      return { transform: `translate(-50%, -50%) translateX(${offset * this.stepSize}px) scale(${Math.max(0.76, 1 - distance * 0.09)})`,
        opacity: Math.max(0.08, 1 - distance * 0.24), zIndex: offset > -0.5 && offset <= 0.5 ? 11 : 1 }
    },
    focusCenter() { this.$nextTick(() => this.$refs.wheel?.querySelector('[data-center="true"]')?.focus()) },
    toggle() {
      if (this.disabled) return
      this.open = !this.open
      if (this.open) { this.highlighted = this.selectedIndex; this.$nextTick(() => this.$refs.list?.focus()) }
    },
    onCategoryTap(item) {
      if (this.disabled || this.suppressClick) return
      if (this.mode === 'idle' && item.index === this.centerIndex && item.category.id === this.selected) this.toggle()
      else this.animateTo(item.index)
    },
    suppressDraggedClick(event) {
      if (!this.suppressClick) return
      this.suppressClick = false
      event.preventDefault(); event.stopPropagation()
    },
    pointerDown(event) {
      if (this.disabled || !event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0)) return
      const caught = this.mode === 'momentum' || this.mode === 'spring'
      this.stopMotion()
      if (caught) { this.open = false; this.focusOnCommit = false }
      this.suppressClick = false
      this.gesture = { id: event.pointerId, x: event.clientX, y: event.clientY, position: this.position,
        axis: '', caught, samples: [{ x: event.clientX, time: event.timeStamp }] }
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
      if (!start.axis && Math.max(Math.abs(dx), Math.abs(dy)) > 7) {
        start.axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y'
        if (start.axis === 'x') { this.open = false; event.currentTarget.setPointerCapture?.(event.pointerId) }
      }
      if (start.axis === 'x') { this.position = this.clamp(start.position - dx / this.stepSize); this.sample(event) }
    },
    pointerUp(event) {
      const start = this.gesture
      if (!start || start.id !== event.pointerId) return
      const dx = event.clientX - start.x, dy = event.clientY - start.y
      const horizontal = start.axis === 'x' || (!start.axis && Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 7)
      if (horizontal) {
        this.position = this.clamp(start.position - dx / this.stepSize)
        this.sample(event)
        const first = start.samples[0], last = start.samples.at(-1)
        const elapsed = (last.time - first.time) / 1000
        const rawVelocity = elapsed > 0 ? -(last.x - first.x) / this.stepSize / elapsed : 0
        const velocity = Math.max(-30, Math.min(30, rawVelocity))
        this.gesture = null; this.suppressClick = true
        if (this.reducedMotion()) { this.position = Math.round(this.position); this.commit(); return }
        this.velocity = velocity
        this.mode = Math.abs(velocity) >= 0.65 ? 'momentum' : 'spring'
        this.target = Math.round(this.position)
        this.frameTime = null
        this.schedule()
      } else {
        this.gesture = null
        if (start.caught) { this.suppressClick = true; this.animateTo(Math.round(this.position)) }
        else { this.mode = 'idle'; this.position = start.position }
      }
    },
    pointerCancel() {
      const moving = this.gesture?.axis === 'x' || this.gesture?.caught
      this.gesture = null
      if (moving) this.animateTo(Math.round(this.position))
      else this.syncSelection()
    },
    listKey(event) {
      if (event.key === 'Escape') { event.preventDefault(); this.open = false; this.focusCenter(); return }
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); this.pick(this.highlighted); return }
      const index = event.key === 'Home' ? 0 : event.key === 'End' ? this.categories.length - 1 :
        event.key === 'ArrowDown' ? this.highlighted + 1 : event.key === 'ArrowUp' ? this.highlighted - 1 : null
      if (index === null) return
      event.preventDefault()
      this.highlighted = Math.max(0, Math.min(this.categories.length - 1, index))
      this.$nextTick(() => this.$refs.list?.querySelector('[data-highlighted="true"]')?.scrollIntoView({ block: 'nearest' }))
    },
    pick(index) { this.focusOnCommit = true; this.choose(index) },
  },
  template: `<Teleport to="body"><div ref="picker" class="gx-category-picker" :class="{ 'gx-category-picker--chromium': chromium }" :inert="disabled">
    <div ref="wheel" class="gx-category-picker__wheel" role="group" aria-label="Controls categories"
      @pointerdown="pointerDown" @pointermove="pointerMove" @pointerup="pointerUp" @pointercancel="pointerCancel" @click.capture="suppressDraggedClick">
      <span class="gx-category-picker__indicator" aria-hidden="true"></span>
      <button v-for="item in neighbors" :key="item.index" type="button" class="gx-category-picker__item"
        :style="itemStyle(item.offset)" :disabled="disabled" :data-center="item.index === centerIndex"
        :tabindex="item.index === centerIndex ? 0 : -1" :aria-label="item.index === centerIndex ? item.category.label + ', open categories' : 'Select ' + item.category.label"
        :aria-current="item.category.id === selected ? 'true' : null"
        :aria-haspopup="item.index === centerIndex ? 'listbox' : null" :aria-expanded="item.index === centerIndex ? open : null"
        :aria-controls="item.index === centerIndex ? 'gx-controls-category-list' : null"
        @click="onCategoryTap(item)" @keydown.left.prevent="step(-1, true)" @keydown.right.prevent="step(1, true)">
        {{ item.category.label }}<i v-if="item.index === centerIndex" class="bi gx-category-picker__chevron" :class="open ? 'bi-chevron-up' : 'bi-chevron-down'" aria-hidden="true"></i>
      </button>
    </div>
    <div v-if="open" id="gx-controls-category-list" ref="list" class="gx-category-picker__list gx-popover" role="listbox"
      aria-label="Controls category" tabindex="0" :aria-activedescendant="'gx-category-option-' + categories[highlighted].id" @keydown="listKey">
      <div v-for="(category, index) in categories" :id="'gx-category-option-' + category.id" :key="category.id"
        class="gx-category-picker__option" role="option" :aria-selected="category.id === selected"
        :data-highlighted="index === highlighted" @mousemove="highlighted = index" @click="pick(index)">
        <i class="bi" :class="category.icon" aria-hidden="true"></i><span>{{ category.label }}</span>
        <i v-if="category.id === selected" class="bi bi-check-lg" aria-hidden="true"></i>
      </div>
    </div>
  </div></Teleport>`,
}
