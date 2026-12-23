import { reactive } from "../vendor/vue/vue.esm-browser.js"

export const saveFeedback = reactive({ visible: false, message: "", tone: "" })
let generation = 0
let timer

export function beginSave() {
  clearTimeout(timer)
  saveFeedback.message = "Saving preferences…"
  saveFeedback.tone = "saving"
  saveFeedback.visible = true
  const token = ++generation
  timer = setTimeout(() => finishSave(token, false), 12000)
  return token
}

export function finishSave(token, saved) {
  if (token !== generation) return
  clearTimeout(timer)
  saveFeedback.message = saved ? "Saved" : "Could not save"
  saveFeedback.tone = saved ? "saved" : "error"
  timer = setTimeout(() => { if (token === generation) saveFeedback.visible = false }, saved ? 1400 : 5000)
}

export function showDraftChange() {
  clearTimeout(timer)
  const token = ++generation
  saveFeedback.message = "Unsaved changes"
  saveFeedback.tone = "draft"
  saveFeedback.visible = true
  timer = setTimeout(() => { if (token === generation) saveFeedback.visible = false }, 1400)
}

export async function reportSave(operation) {
  const token = beginSave()
  try {
    const result = await operation()
    finishSave(token, !!result)
    return result
  } catch (error) {
    finishSave(token, false)
    throw error
  }
}

export const SaveFeedback = {
  setup: () => ({ saveFeedback }),
  template: `<p class="gx-settings__save-status gx-settings__save-status--animated"
    :class="[saveFeedback.tone && 'gx-settings__save-status--' + saveFeedback.tone, {'is-visible': saveFeedback.visible}]"
    :aria-hidden="!saveFeedback.visible" :role="saveFeedback.tone === 'error' ? 'alert' : 'status'">
    <span v-if="saveFeedback.tone === 'saving'" class="gx-spinner" aria-hidden="true"></span>
    <i v-else-if="saveFeedback.tone === 'saved'" class="bi bi-check-circle-fill" aria-hidden="true"></i>
    <i v-else-if="saveFeedback.tone === 'error'" class="bi bi-exclamation-octagon-fill" aria-hidden="true"></i>
    {{ saveFeedback.message }}</p>`,
}
