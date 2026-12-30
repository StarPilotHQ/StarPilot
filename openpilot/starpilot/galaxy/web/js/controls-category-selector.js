import { reactive } from '../vendor/vue/vue.esm-browser.js'
import { shortcuts } from './shortcuts.js'
import { CustomizeNav } from './customize-nav.js'

// The Controls page can switch categories in place. Its title also feeds breadcrumbs.
export const categoryBar = reactive({ page: null, title: null })

export const ControlsCategorySelector = {
  components: { CustomizeNav },
  props: { destinations: Array, categories: Array, selected: String, disabled: Boolean },
  emits: ['select'],
  data: () => ({ open: false, ordering: false }),
  computed: {
    pins() { return shortcuts.bar },
    groups() {
      return [
        { name: 'Main', items: this.categories.filter(item => item.path) },
        { name: 'Settings', items: this.categories.filter(item => !item.path) },
      ]
    },
  },
  watch: {
    selected() { this.close() },
  },
  mounted() {
    document.addEventListener('pointerdown', this.outside, true)
    document.addEventListener('focusin', this.outside)
  },
  beforeUnmount() {
    document.removeEventListener('pointerdown', this.outside, true)
    document.removeEventListener('focusin', this.outside)
  },
  methods: {
    path(item) { return item.path || '/controls/category/' + item.id },
    outside(event) { if (this.open && !this.$el.contains(event.target)) this.close() },
    close() { this.open = this.ordering = false },
    toggle() {
      if (this.open) this.close()
      else this.open = true
    },
    dismiss() {
      this.close()
      this.$el.querySelector('.gx-bar-more').focus()
    },
    edit() {
      this.open = this.ordering = true
    },
    finishOrder() {
      this.ordering = false
      this.$nextTick(() => this.$refs.order?.focus({ preventScroll: true }))
    },
    choose(item) {
      this.dismiss()
      this.$emit('select', item)
    },
  },
  template: `<div class="gx-category-picker" @keydown.esc="ordering ? finishOrder() : dismiss()">
    <div v-if="open" class="gx-category-picker__backdrop" aria-hidden="true" @click="dismiss"></div>
    <slot :toggle="toggle" :open="open" :close="close" :edit="edit" />
    <section v-if="open" id="gx-controls-category-list" class="gx-category-picker__list" aria-label="All Pages">
      <CustomizeNav v-if="ordering" bar :destinations="destinations" @close="finishOrder" />
      <template v-else>
        <header>
          <strong>All Pages</strong><small>{{ pins.length }} on bar</small>
          <button ref="order" type="button" @click="edit"><i class="bi bi-pencil" aria-hidden="true"></i> Manage bar</button>
        </header>
        <div class="gx-category-picker__pages">
          <section v-for="group in groups" :key="group.name">
            <h4>{{ group.name }}</h4>
            <button v-for="item in group.items" :key="item.id" type="button" :disabled="disabled"
              :aria-current="selected === item.id ? 'page' : null"
              @click="choose(item)">
              <b v-if="pins.includes(path(item))" title="In bottom bar"></b>
              <i class="bi" :class="item.icon" aria-hidden="true"></i>
              <span>{{ item.label }}</span>
              <i v-if="selected === item.id" class="bi bi-check-lg" aria-hidden="true"></i>
            </button>
          </section>
        </div>
        <footer>Dot = already in bottom bar</footer>
      </template>
    </section>
  </div>`,
}
