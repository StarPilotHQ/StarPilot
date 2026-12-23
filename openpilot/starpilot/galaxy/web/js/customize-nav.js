import { GxDialog } from "./dialog.js"
import { HOME_SHORTCUTS, shortcuts, setPins } from "./shortcuts.js"

const move = (list, index, step) => {
  const next = list.slice()
  const target = index + step
  if (target < 0 || target >= next.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}

// Pins Home shortcuts; nothing changes until Save.
export const CustomizeNav = {
  name: "CustomizeNav",
  components: { GxDialog },
  props: { destinations: { type: Array, required: true } },
  emits: ["close"],
  data() {
    return { filter: "", pins: shortcuts.pins.slice(), HOME_SHORTCUTS }
  },
  computed: {
    known() { return new Map(this.destinations.map(item => [item.path, item])) },
    chosen() { return this.pins.map(path => this.known.get(path) || { path, name: path, icon: "bi-question-circle", missing: true }) },
    full() { return this.pins.length >= HOME_SHORTCUTS },
    choices() {
      const taken = new Set(this.pins)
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
    add(path) { if (!this.full) this.pins = [...this.pins, path] },
    remove(path) { this.pins = this.pins.filter(item => item !== path) },
    shift(index, step) { this.pins = move(this.pins, index, step) },
    save() { setPins(this.pins); this.$emit("close") },
  },
  template: `<GxDialog labelledby="gx-customize-title" class="gx-customize" @close="$emit('close')">
    <h3 id="gx-customize-title">Home shortcuts</h3>
    <p class="gx-note">{{ pins.length ? 'Home shows six shortcuts. Your pinned pages come first in this order, and the pages you visit most fill the rest.' : 'Home shows the six pages you visit most. Pin up to six to keep specific ones there instead.' }}</p>
    <label class="gx-sr-only" for="gx-customize-filter">Find a page to pin</label>
    <input id="gx-customize-filter" v-model="filter" class="gx-field" type="search" autocomplete="off" placeholder="Find a page or tool to pin">
    <p v-if="full" class="gx-note" role="status">Unpin a shortcut to add another.</p>
    <div class="gx-customize__scroll">
      <template v-if="chosen.length"><h4>Pinned ({{ pins.length }} of {{ HOME_SHORTCUTS }})</h4>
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
            <span class="gx-customize__name">{{ item.name }}</span>
            <i class="bi bi-pin-angle gx-customize__add" aria-hidden="true"></i><span class="gx-sr-only">Pin to Home</span>
          </button></li></ul></section>
      <p v-if="!groups.length" class="gx-note">Nothing else matches.</p>
    </div>
    <template #actions>
      <button type="button" class="gx-btn gx-btn--text" :disabled="!pins.length" @click="pins = []">Unpin all</button>
      <button type="button" class="gx-btn gx-btn--text" @click="$emit('close')">Cancel</button>
      <button type="button" class="gx-btn" @click="save">Save</button>
    </template>
  </GxDialog>`,
}
