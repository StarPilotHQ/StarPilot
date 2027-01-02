// Native modal behavior provides focus trapping, Escape, and focus restoration.
export const GxDialog = {
  inheritAttrs: false,
  props: { labelledby: { type: String, required: true }, describedby: String, alert: Boolean, persistent: Boolean },
  emits: ["close"],
  mounted() { this.$refs.dialog.showModal() },
  beforeUnmount() { this.$refs.dialog.close() },
  methods: {
    backdrop(event) {
      if (this.persistent || event.target !== this.$refs.dialog) return
      const rect = event.target.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) this.$emit("close")
    },
  },
  template: `<Teleport to="body"><dialog ref="dialog" v-bind="$attrs" class="gx-card gx-settings__dialog gx-dialog"
    :role="alert ? 'alertdialog' : 'dialog'" :aria-labelledby="labelledby" :aria-describedby="describedby"
    @cancel.prevent="$emit('close')" @click="backdrop"><slot></slot>
    <div v-if="$slots.actions" class="gx-settings__controls gx-actions gx-dialog__actions"><slot name="actions"></slot></div></dialog></Teleport>`,
}

export const GxConfirmDialog = {
  components: { GxDialog },
  props: {
    labelledby: { type: String, required: true },
    title: { type: String, required: true },
    question: { type: String, default: "" },
    confirmLabel: { type: String, default: "Delete" },
    danger: { type: Boolean, default: true },
  },
  emits: ["cancel", "confirm"],
  template: `<GxDialog :labelledby="labelledby" alert @close="$emit('cancel')">
    <h3 :id="labelledby">{{ title }}</h3><p v-if="question">{{ question }}</p>
    <slot />
    <template #actions>
      <button type="button" class="gx-btn gx-btn--text" @click="$emit('cancel')">Cancel</button>
      <button type="button" class="gx-btn" :class="{ 'gx-btn--danger': danger }" @click="$emit('confirm')">{{ confirmLabel }}</button>
    </template>
  </GxDialog>`,
}

export const GxSaveDialog = {
  components: { GxDialog },
  props: {
    labelledby: { type: String, required: true },
    title: { type: String, required: true },
    question: { type: String, required: true },
  },
  emits: ["cancel", "save"],
  template: `<GxDialog :labelledby="labelledby" @close="$emit('cancel')">
    <h3 :id="labelledby">{{ title }}</h3><p>{{ question }}</p>
    <slot />
    <template #actions>
      <button type="button" class="gx-btn gx-btn--text" @click="$emit('cancel')">Cancel</button>
      <button type="button" class="gx-btn" @click="$emit('save')">Save</button>
    </template>
  </GxDialog>`,
}
