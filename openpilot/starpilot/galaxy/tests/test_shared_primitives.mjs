import assert from "node:assert/strict"
import { GxConfirmDialog, GxDialog, GxSaveDialog } from "../web/js/dialog.js"
import { GxIconButton } from "../web/js/icon-button.js"
import { GxNotice } from "../web/js/notice.js"

assert.match(GxDialog.template, /v-if="\$slots\.actions" class="gx-settings__controls gx-actions gx-dialog__actions"><slot name="actions">/)
for (const dialog of [GxConfirmDialog, GxSaveDialog]) assert.match(dialog.template, /<template #actions>\s*<button type="button" class="gx-btn gx-btn--text"[^>]*>Cancel<\/button>/)

assert.equal(GxNotice.props.dismissible, Boolean)
assert.deepEqual(GxNotice.emits, ["dismiss"])
assert.match(GxNotice.template, /v-if="dismissible"[^>]*aria-label="Dismiss"[^>]*@click="\$emit\('dismiss'\)"/)

assert.equal(GxIconButton.props.danger, Boolean)
assert.match(GxIconButton.template, /'gx-icon-btn--danger': danger/)
assert.match(GxIconButton.template, /:aria-pressed="pressed === undefined \? undefined : String\(pressed\)"/)
