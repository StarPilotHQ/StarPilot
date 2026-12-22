// Familiar actions share a full touch target, accessible name and tooltip.
export const GxIconButton = {
  name: "GxIconButton",
  props: {
    label: { type: String, required: true },
    icon: { type: String, required: true },
    danger: Boolean,
    pressed: { type: Boolean, default: undefined },
  },
  template: `<button type="button" class="gx-icon-btn gx-action-icon" :class="{ 'gx-icon-btn--danger': danger }" :aria-label="label" :title="label" :aria-pressed="pressed === undefined ? undefined : String(pressed)"><i class="bi" :class="icon" aria-hidden="true"></i></button>`,
}
