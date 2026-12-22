import assert from "node:assert/strict"
import { createHash, webcrypto } from "node:crypto"
import { decodeLayoutBackup, encodeLayoutBackup, exportLayout, importLayout, importWarning, layoutFileName, sha256 } from "../web/js/layout-backup.js"
import { editorSnapshot } from "../web/js/projection-layout.js"
import { snapshot } from "./test_onroad_layout.mjs"
import { ToggleBackup } from "../web/js/toggle-backup.js"

const copy = (value) => JSON.parse(JSON.stringify(value))
const layout = { version: 20, palette: { text: "#FFFFFFFF" }, layouts: { large: {} } }
const encoded = await encodeLayoutBackup("large", layout, webcrypto)
assert.deepEqual(await decodeLayoutBackup(encoded, webcrypto), { screen: "large", document: layout })
assert.deepEqual(await decodeLayoutBackup(encoded, {}), { screen: "large", document: layout }) // Plain HTTP has no crypto.subtle.
assert.equal(await encodeLayoutBackup("large", layout, {}), encoded)
for (const value of ["", "abc", "a".repeat(55), "a".repeat(56), "a".repeat(64), "a".repeat(1024),
  "Café 🚗", "x".repeat(16384)]) {
  const expected = createHash("sha256").update(value).digest("hex")
  assert.equal(await sha256(value, {}), expected)
  assert.equal(await sha256(value, webcrypto), expected)
}
assert.deepEqual(Object.keys(JSON.parse(encoded)), ["format", "version", "screen", "document", "sha256"])
await assert.rejects(encodeLayoutBackup("tablet", layout, webcrypto))
assert.deepEqual(["large", "compact", "projection"].map(layoutFileName),
  ["starpilot-layout-3x.json", "starpilot-layout-4.json", "starpilot-layout-starport.json"])

for (const invalid of [
  encoded.replace("#FFFFFFFF", "#000000FF"),
  encoded.replace('"version":2', '"version":1'),
  encoded.replace('"screen":"large"', '"screen":"tablet"'),
  encoded.replace('"sha256":', '"extra":1,"sha256":'),
  JSON.stringify({ format: "starpilot-visual-layout", version: 1, document: layout, sha256: "a".repeat(64) }),
  "x".repeat(32769),
]) {
  await assert.rejects(decodeLayoutBackup(invalid, webcrypto))
}

// Comma screens: one profile's slice round-trips and the other profile is untouched.
const data = snapshot()
const changed = copy(data.document)
const [firstLarge] = Object.keys(changed.layouts.large)
changed.layouts.large[firstLarge].enabled = !changed.layouts.large[firstLarge].enabled
changed.palette.text = "#123456FF"
changed.centerSpeedDisplay = true
changed.navAutoHide = true
changed.autoHideWidgetBar = false
changed.navPopout = "pill"
changed.display = { DeveloperSidebar: "On" }
const largeFile = exportLayout(changed, "large", data.metadata)
assert.deepEqual(Object.keys(largeFile.layouts), ["large"])
assert.equal(Object.hasOwn(largeFile, "display"), false, "Display rows are device Params")
assert.equal(Object.hasOwn(largeFile, "navPopout"), false, "Small-only options stay out of a Big file")
assert.equal(largeFile.navAutoHide, true, "Only when needed applies to both screens")
const round = await decodeLayoutBackup(await encodeLayoutBackup("large", largeFile, webcrypto), webcrypto)
const target = copy(data.document)
target.layouts.compact[Object.keys(target.layouts.compact)[0]].enabled = false
target.display = { DeveloperSidebar: "Off" }
const imported = importLayout(target, data.defaults, "large", data.metadata, round).document
assert.equal(imported.autoHideWidgetBar, false)
assert.equal(exportLayout(changed, "compact", data.metadata).autoHideWidgetBar, false)
assert.deepEqual(imported.layouts.large, changed.layouts.large)
assert.deepEqual(imported.layouts.compact, target.layouts.compact)
assert.equal(imported.palette.text, "#123456FF")
assert.equal(imported.centerSpeedDisplay, true)
assert.equal(Object.hasOwn(imported, "navPopout"), false)
assert.equal(imported.navAutoHide, true)
assert.deepEqual(imported.display, target.display)
assert.equal(JSON.stringify(importLayout(data.document, data.defaults, "large", data.metadata,
  { screen: "large", document: exportLayout(data.document, "large", data.metadata) }).document), JSON.stringify(data.document),
  "Re-importing the same layout leaves the draft clean")
const ordered = copy(data.document)
ordered.widgetOrder = { compact: Object.keys(data.metadata.profiles.compact.widgets) }
const smallFile = exportLayout(ordered, "compact", data.metadata)
assert.deepEqual(importLayout(data.document, data.defaults, "compact", data.metadata, { screen: "compact", document: smallFile }).document.widgetOrder, ordered.widgetOrder)
assert.equal(Object.hasOwn(importLayout(ordered, data.defaults, "compact", data.metadata, { screen: "compact", document: exportLayout(data.document, "compact", data.metadata) }).document, "widgetOrder"), false)
assert.throws(() => importLayout(data.document, data.defaults, "compact", data.metadata, round), /Big \(comma 3X\) layout/)
// Older or newer files: unknown and unplaceable widgets are skipped, widgets the file never had stay off.
const older = copy(largeFile)
older.version = 12
older.layouts.large[firstLarge].x = 99999
older.layouts.large.retired_widget = { x: 0, y: 0, enabled: true }
older.widgetColors.large = { retired_widget: { text: "#FFFFFFFF" } }
older.widgetOrder = { large: ["retired_widget", ...Object.keys(data.metadata.profiles.large.widgets).slice(1).reverse()] }
const [, secondLarge] = Object.keys(data.metadata.profiles.large.widgets)
delete older.layouts.large[secondLarge]
const tolerant = importLayout(data.document, data.defaults, "large", data.metadata, { screen: "large", document: older })
assert.equal(tolerant.document.version, data.document.version)
assert.deepEqual(tolerant.document.layouts.large[firstLarge], { ...data.defaults.layouts.large[firstLarge], enabled: false })
assert.equal(tolerant.document.layouts.large[secondLarge].enabled, data.metadata.profiles.large.widgets[secondLarge].required === true)
assert.deepEqual(tolerant.document.widgetColors.large, {})
assert.equal(tolerant.document.widgetOrder.large.length, Object.keys(data.metadata.profiles.large.widgets).length)
assert.deepEqual(tolerant.unknown, ["retired_widget"])
assert.deepEqual(tolerant.misfit, [data.metadata.profiles.large.widgets[firstLarge].label])
assert.deepEqual(tolerant.missing, [data.metadata.profiles.large.widgets[secondLarge].label])
assert.match(importWarning(tolerant), /Not in this file, left off: .*Not in this StarPilot version, skipped: retired_widget\. Position or size no longer fits/)
assert.equal(importWarning({ missing: [], unknown: [], misfit: [] }), "")
const partial = copy(largeFile)
partial.layouts.large[secondLarge].enabled = true
delete partial.layouts.large[secondLarge].x
const filled = importLayout(data.document, data.defaults, "large", data.metadata, { screen: "large", document: partial }).document
assert.equal(filled.layouts.large[secondLarge].x, data.defaults.layouts.large[secondLarge].x, "Missing fields take the stock value")
assert.throws(() => importLayout(data.document, data.defaults, "large", data.metadata, { screen: "large", document: { ...largeFile, layouts: { compact: {} } } }), /damaged/)

// StarPort: layout and display switches only, tied to the negotiated canvas.
const metadata = copy(data.metadata.profiles.large)
for (const widget of Object.values(metadata.widgets)) for (const field of ["bounds", "anchorShift", "expandable"]) delete widget[field]
const widgets = Object.fromEntries(Object.entries(metadata.widgets).map(([id, widget]) => [id,
  { ...widget.default, ...(widget.resizable ? { size: widget.resizable.default } : {}) }]))
const doc = { version: 7, canvas: { width: metadata.width, height: metadata.height }, widgets }
const projection = editorSnapshot({ version: 1, document: doc, defaults: copy(doc), metadata, screen: {}, revision: "r", editable: true, valid: true,
  colors: { palette: data.document.palette, widgetColors: {}, roadColors: {} } })
const projected = copy(projection.document)
projected.clock24Hour = true
const starportFile = exportLayout(projected, "projection", projection.metadata)
assert.deepEqual(starportFile.canvas, { width: metadata.width, height: metadata.height })
for (const key of ["palette", "widgetColors", "roadColors"]) assert.equal(Object.hasOwn(starportFile, key), false)
const themed = copy(projection.document)
themed.palette.text = "#00FF00FF"
const restored = importLayout(themed, projection.defaults, "projection", projection.metadata, { screen: "projection", document: starportFile }).document
assert.equal(restored.clock24Hour, true)
assert.equal(restored.palette.text, "#00FF00FF", "StarPort colors follow the comma theme")
assert.equal(Object.hasOwn(restored, "canvas"), false)
assert.throws(() => importLayout(themed, projection.defaults, "projection", projection.metadata,
  { screen: "projection", document: { ...starportFile, canvas: { width: 800, height: 480 } } }), /800 × 480 screen/)
assert.throws(() => importLayout(themed, projection.defaults, "projection", projection.metadata, round), /only be imported/)
const wheelMetadata = copy(data.metadata)
Object.assign(wheelMetadata.profiles.large.widgets.steering_wheel, { kind: "steering_wheel", rotateToggle: true })
const rotating = copy(data.document)
rotating.layouts.large.steering_wheel.rotate = true
const rotationFile = exportLayout(rotating, "large", data.metadata)
assert.equal(Object.hasOwn(rotationFile.layouts.large.steering_wheel, "rotate"), false, "Wheel rotation stays on the device")
assert.equal(Object.hasOwn(rotating.layouts.large.steering_wheel, "rotate"), true, "Export leaves the draft alone")
const withRotate = importLayout(rotating, data.defaults, "large", wheelMetadata, { screen: "large", document: exportLayout(data.document, "large", data.metadata) }).document
assert.equal(withRotate.layouts.large.steering_wheel.rotate, true)
const sourced = copy(rotationFile)
sourced.layouts.large.steering_wheel.rotate = true
const withoutRotate = importLayout(data.document, data.defaults, "large", wheelMetadata, { screen: "large", document: sourced }).document
assert.equal(Object.hasOwn(withoutRotate.layouts.large.steering_wheel, "rotate"), false)
console.log("Per-screen layout files: format, checksum, Big/Small/StarPort export and import passed")

assert.match(ToggleBackup.template, /Reset toggles to default/)
assert.ok(ToggleBackup.template.indexOf('Restore toggles') < ToggleBackup.template.indexOf('Reset toggles to default'))
const resetCalls = []
const reset = { ...ToggleBackup.data(), request: async (path, body) => {
  resetCalls.push([path, body])
  if (path.endsWith('non-defaults')) return {view:'fresh-view', count:3, rows:[
    {id:0,resetAvailable:true}, {id:1,resetAvailable:false}, {id:2,resetAvailable:true}]}
  if (path.endsWith('preview')) return {intent:'fresh-intent', question:'Reset 2 settings?'}
  return {saved:true,applied:['First','Second']}
} }
await ToggleBackup.methods.reviewResetDefaults.call(reset)
assert.deepEqual(resetCalls, [['./api/settings/non-defaults',undefined],
  ['./api/settings/recovery/preview',{view:'fresh-view',selected:[0,2]}]])
assert.equal(reset.resetDraft.intent,'fresh-intent')
assert.equal(resetCalls.some(([path]) => path.endsWith('confirm')),false,'Review must not change settings')
await Promise.all([ToggleBackup.methods.resetDefaults.call(reset),ToggleBackup.methods.resetDefaults.call(reset)])
assert.deepEqual(resetCalls.at(-1),['./api/settings/recovery/confirm',{intent:'fresh-intent',confirmed:true}])
assert.equal(resetCalls.filter(([path]) => path.endsWith('confirm')).length,1)
assert.equal(reset.resetDraft,null)
assert.equal(reset.notice,'2 settings reset to default.')

const alreadyDefault = {...ToggleBackup.data(),request:async path => {
  assert.equal(path,'./api/settings/non-defaults'); return {count:0,rows:[]}
} }
await ToggleBackup.methods.reviewResetDefaults.call(alreadyDefault)
assert.match(alreadyDefault.notice,/already use their defaults/)
assert.equal(alreadyDefault.resetDraft,null)

const cannotReset = {...ToggleBackup.data(),request:async path => {
  assert.equal(path,'./api/settings/non-defaults');return {count:1,rows:[{id:0,resetAvailable:false}]}
} }
await ToggleBackup.methods.reviewResetDefaults.call(cannotReset)
assert.match(cannotReset.error,/Park/)
assert.equal(cannotReset.resetDraft,null)

const interrupted = {...ToggleBackup.data(),resetDraft:{intent:'approved'},request:async () =>
  ({saved:false,applied:['First'],reason:'Vehicle state changed'})}
await ToggleBackup.methods.resetDefaults.call(interrupted)
assert.match(interrupted.error,/1 settings reset.*Vehicle state changed/)
assert.equal(interrupted.notice,'')
assert.equal(interrupted.resetDraft,null)

const failedReview = {...ToggleBackup.data(),request:async () => {throw new Error('Sign in to Galaxy')}}
await ToggleBackup.methods.reviewResetDefaults.call(failedReview)
assert.equal(failedReview.error,'Sign in to Galaxy')
assert.equal(failedReview.resetDraft,null)
assert.equal(failedReview.busy,false)

let busyRequests=0
const busyReset = {...ToggleBackup.data(),busy:true,resetDraft:{intent:'old'},request:async () => {busyRequests++}}
await ToggleBackup.methods.reviewResetDefaults.call(busyReset)
await ToggleBackup.methods.resetDefaults.call(busyReset)
assert.equal(busyRequests,0)
console.log('Software-screen default reset uses guarded preview and explicit confirmation')
