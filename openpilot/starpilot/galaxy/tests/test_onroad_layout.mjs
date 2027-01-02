import assert from "node:assert/strict"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"
import * as documentHelpers from "../web/js/onroad-layout-document.js"
import * as layoutModule from "../web/js/onroad-layout.js"
import { ONROAD_LAYOUT_TEMPLATE } from "../web/js/onroad-layout-template.js"
import { readFileSync } from "node:fs"
import { encodeLayoutBackup, exportLayout } from "../web/js/layout-backup.js"
import { LayoutWidgetPreview, OnroadLayoutFeed, OnroadLayoutPage, validSnapshot, validDocument, clampPlacement, previewPoint, withAlpha, widgetPalette,
  withDisplay, layoutDocument, previewDocument } from "../web/js/onroad-layout.js"
import { SettingsPage, SETTINGS_SECTIONS } from "../web/js/settings.js"
import { loadCatalog } from "../web/js/startup.js"

const copy = (data) => JSON.parse(JSON.stringify(data))
const widget = (label, kind, width, height, x, y) => ({ label, kind, width, height, default: { x, y, enabled: true } })
export function snapshot() {
  const metadata = { profiles: {
    large: { label: "Large UI", width: 2160, height: 1080, bounds: { x: 30, y: 30, width: 1800, height: 1020 }, reservedZones: [], widgets: {
      current_speed: widget("Current speed", "current_speed", 580, 300, 640, 30),
      cruise_limits: widget("Cruise and speed limit", "cruise_limits", 480, 522, 88, 75),
      steering_wheel: widget("Steering wheel", "steering_wheel", 192, 192, 1588, 75),
      driver_monitor: widget("Driver monitoring", "driver_monitor", 192, 192, 88, 808),
      torque_bar: { ...widget("Torque bar", "torque_bar", 998, 240, 439, 759), layer: "underlay" },
    } },
    compact: { label: "Small UI", width: 536, height: 240, bounds: { x: 0, y: 0, width: 476, height: 240 },
      reservedZones: [], widgets: {
      max_speed: widget("Maximum speed", "max_speed", 162, 162, 0, 0),
      speed_limit: widget("Speed limit", "speed_limit", 118, 132, 330, 20),
      steering_wheel: widget("Steering wheel", "steering_wheel", 50, 50, 21, 176),
      driver_monitor: widget("Driver monitoring", "driver_monitor", 60, 60, 16, 10),
      torque_bar: { ...widget("Torque bar", "torque_bar", 260, 61, 116, 167), layer: "underlay" },
      model_confidence: { ...widget("Model confidence", "model_confidence", 60, 80, 476, 0), bounds: { x: 0, y: 0, width: 536, height: 240 } },
      conditional_mode: { ...widget("CEM and driving mode", "conditional_mode", 60, 80, 476, 80), bounds: { x: 0, y: 0, width: 536, height: 240 } },
      following_distance: { ...widget("Following distance", "following_distance", 60, 80, 476, 160), bounds: { x: 0, y: 0, width: 536, height: 240 } },
    } },
  }, paletteFields: [
    { id: "cardFill", label: "Card fill", default: "#000000A6" },
    { id: "cardBorder", label: "Card border", default: "#C4CDD0B4" },
    { id: "text", label: "Text", default: "#FFFFFFFF" },
  ] }
  const frame = { cardFill: "#00000000", cardBorder: "#00000000" }
  const colors = {
    large: { current_speed: { text: null }, cruise_limits: { cardFill: null, cardBorder: null, text: null },
      steering_wheel: { cardFill: null, cardBorder: "#00000000" }, driver_monitor: frame },
    compact: { max_speed: { text: null }, driver_monitor: frame, model_confidence: frame,
      conditional_mode: frame, following_distance: { ...frame, text: "#FFFFFFFF" } },
  }
  for (const [profile, data] of Object.entries(metadata.profiles))
    for (const [id, widget] of Object.entries(data.widgets)) widget.colors = { ...colors[profile][id] }
  metadata.profiles.large.widgets.steering_wheel.resizable = { min: 144, default: 192, max: 240 }
  // As the server sends them: anchors for the sidebar-hidden road, and positions that may use its extra width.
  const shifts = { steering_wheel: 1, current_speed: .5, torque_bar: .5 }
  for (const [id, shift] of Object.entries(shifts)) metadata.profiles.large.widgets[id].anchorShift = shift
  for (const id of Object.keys(metadata.profiles.large.widgets))
    Object.assign(metadata.profiles.large.widgets[id], { expandable: true, bounds: { x: 30 - 300 * (shifts[id] || 0), y: 30, width: 2100, height: 1020 } })
  metadata.profiles.compact.widgets.steering_wheel.resizable = { min: 40, default: 50, max: 70 }
  metadata.roadColorFields = [{ id: 'path', label: 'Path', default: '#30FF9CFF' },
    { id: 'pathEdge', label: 'Path edges', default: '#00FF40FF' }, { id: 'laneLines', label: 'Lane lines', default: '#FFFFFFFF' }]
  metadata.profiles.compact.widgets.speed_limit.visualInsetTop = 32
  const document = { version: 23, roadColors: { large: {}, compact: {} }, widgetColors: { large: {}, compact: {} }, palette: Object.fromEntries(metadata.paletteFields.map((field) => [field.id, field.default])),
    layouts: Object.fromEntries(Object.entries(metadata.profiles).map(([id, profile]) => [id,
      Object.fromEntries(Object.entries(profile.widgets).map(([key, definition]) => [key,
        { ...definition.default, ...(definition.resizable ? { size: definition.resizable.default } : {}) }]))])) }
  return { document, defaults: copy(document), metadata, revision: "saved-revision", editable: true, valid: true, activeProfile: null }
}

// The editor keeps its public API while sharing the pure document helpers.
for (const name of ["layoutDocument", "previewDocument", "withDisplay", "orderedWidgetIds", "widgetPalette", "withAlpha", "widgetSize", "placementLimits", "clampBox", "clampPlacement", "overlapsReserved", "previewPoint", "validDocument", "validSnapshot"])
  assert.equal(layoutModule[name], documentHelpers[name], name)

const data = snapshot()
for (const width of [50, 65, 100])
  assert.equal(validDocument({ ...data.document, borderWidth: width }, data.metadata), true)
for (const width of [0, 49, 51, 102, null, "60"])
  assert.equal(validDocument({ ...data.document, borderWidth: width }, data.metadata), false)
const borderEditor = { state: { draft: copy(data.document), notice: "" }, editable: true, projection: false,
  recordChange: (before, group) => assert.equal(group, "borderWidth") }
OnroadLayoutPage.methods.setBorderWidth.call(borderEditor, 55)
assert.equal(previewDocument(borderEditor.state.draft).borderWidth, 55)
OnroadLayoutPage.methods.setBorderWidth.call(borderEditor, 100)
assert.deepEqual(borderEditor.state.draft, { ...data.document, borderWidth: 100 })
assert.ok(ONROAD_LAYOUT_TEMPLATE.includes('aria-label="Edit Screen Border"'))
const restoredCompact = copy(data)
for (const [id, width, height, x, y] of [["max_speed", 162, 162, 0, 0], ["speed_limit", 118, 132, 330, 20]]) {
  Object.assign(restoredCompact.metadata.profiles.compact.widgets[id], { width, height, default: {x, y, enabled:true} })
  restoredCompact.document.layouts.compact[id] = {x, y, enabled:true}
}
restoredCompact.defaults = copy(restoredCompact.document)
assert.equal(validSnapshot(restoredCompact), true, "Restored small-UI defaults are editable")
assert.deepEqual(clampPlacement(restoredCompact.metadata.profiles.compact, "max_speed", 174, 25, restoredCompact.document.layouts.compact), {x:174, y:25})
assert.deepEqual(clampPlacement(restoredCompact.metadata.profiles.compact, "speed_limit", 330, 20, restoredCompact.document.layouts.compact), {x:330, y:20})
assert.deepEqual(restoredCompact.document.layouts.large, data.document.layouts.large)
{
  const { document, defaults, metadata } = snapshot()
  const key = "zerog_" + "a".repeat(24)
  const profile = metadata.profiles.compact, layout = document.layouts.compact
  const card = { ...widget("ZeroG · Status", "zerog_card", 142, 42, 162, 52), colors: {} }
  profile.widgets[key] = card
  layout[key] = { ...card.default, enabled: true }
  defaults.layouts.compact[key] = { ...layout[key] }
  assert.equal(validDocument(document, metadata), true)
  const vm = { profile, layout, selectedWidget: card, selectedPosition: layout[key], selectedSize: [142, 42],
    state: { selected: key, profile: "compact" }, previewX: id => layout[id].x }
  const warning = () => OnroadLayoutPage.computed.roadCardWarning.call(vm)
  assert.equal(warning(), "")
  layout[key].x = 100
  assert.match(warning(), /Maximum speed/)
  layout.max_speed.enabled = false
  assert.equal(warning(), "")
  layout[key].x = 335
  assert.equal(validDocument(document, metadata), false)
  Object.assign(card, {shape: "round", width: 54, height: 54, resizable: {min: 24, max: 240, default: 54}})
  Object.assign(layout[key], {x: 166, size: 54})
  assert.equal(validDocument(document, metadata), true)
  layout[key].size = 241
  assert.equal(validDocument(document, metadata), false)
  delete card.resizable
  delete layout[key].size
  Object.assign(card, {shape: "rect", box: {minWidth: 64, maxWidth: 476, minHeight: 24, maxHeight: 240}})
  Object.assign(layout[key], {width: 158, height: 52})
  assert.equal(validDocument(document, metadata), true)
  layout[key].width = 311
  assert.equal(validDocument(document, metadata), false)
}

const withMode = copy(data)
const modeId = "driving_mode_descriptions"
withMode.metadata.profiles.compact.widgets[modeId] = {
  ...widget("Driving Mode Descriptions", modeId, 168, 60, 162, 22), colors: { text: "#FFFFFFFF" },
}
withMode.document.layouts.compact[modeId] = { x: 162, y: 22, enabled: false }
withMode.defaults = copy(withMode.document)
assert.equal(validSnapshot(withMode), true)
assert.deepEqual(clampPlacement(withMode.metadata.profiles.compact, modeId, 162, 22, withMode.document.layouts.compact), { x: 162, y: 22 })
withMode.document.layouts.compact[modeId].enabled = true
assert.equal(validDocument(withMode.document, withMode.metadata), true)

// Hidden widgets free their space, but adding them back still requires a valid placement.
{
  const sample = copy(data), layout = sample.document.layouts.compact, profile = sample.metadata.profiles.compact
  profile.widgets.speed_limit.confirmation = { x: -172, y: -8, width: 328, height: 159 }
  layout.max_speed.enabled = false
  assert.deepEqual(clampPlacement(profile, "speed_limit", 200, 16, layout), { x: 200, y: 16 })
  Object.assign(layout.speed_limit, { x: 200, y: 16 })
  assert.equal(validDocument(sample.document, sample.metadata), true)
  assert.deepEqual(clampPlacement(profile, "max_speed", 0, 0, layout), { x: 0, y: 0 })
  layout.max_speed.enabled = true
  assert.equal(validDocument(sample.document, sample.metadata), false)
  assert.equal(clampPlacement(profile, "speed_limit", 200, 16, layout), null)
  layout.max_speed.enabled = false
  layout.max_speed.x = -1
  assert.equal(validDocument(sample.document, sample.metadata), false)
  layout.max_speed.x = 0
  layout.max_speed.enabled = "false"
  assert.equal(validDocument(sample.document, sample.metadata), false)
}

assert.equal(withAlpha("#AABBCC80", 200 / 255), "#AABBCC64")
assert.equal(withAlpha("#AABBCCFF", .9), "#AABBCCe5")
assert.equal(validSnapshot(data), true)
assert.deepEqual(clampPlacement(data.metadata.profiles.compact, "torque_bar", 174, 179), { x: 174, y: 179 })
const registeredUnderlay = copy(data.metadata.profiles.compact)
registeredUnderlay.widgets.max_speed.layer = "underlay"
assert.deepEqual(clampPlacement(registeredUnderlay, "max_speed", 174, 19), { x: 174, y: 19 })
const alternateUnderlayKind = copy(data.metadata.profiles.compact)
alternateUnderlayKind.widgets.torque_bar.kind = "max_speed"
assert.deepEqual(clampPlacement(alternateUnderlayKind, "torque_bar", 174, 179), { x: 174, y: 179 })

for (const mutate of [
  (value) => { value.document.layouts.large.fake = { x: 0, y: 0, enabled: true } },
  (value) => { value.document.layouts.compact.max_speed.y = 79 },
  (value) => { value.document.palette.text = "red" },
  (value) => { value.document.layouts.large.current_speed.x = Infinity },
  (value) => { value.document.layouts.compact.steering_wheel.size = 71 },
  (value) => { value.document.layouts.compact.max_speed.size = 70 },
  (value) => { delete value.document.layouts.compact },
  (value) => { value.metadata.profiles.compact.bounds.width = 9999 },
  (value) => { value.metadata.paletteFields[1].id = "text" },
  (value) => { value.editable = "true" },
]) {
  const invalid = copy(data); mutate(invalid); assert.equal(validSnapshot(invalid), false)
}
assert.equal(validDocument({ ...data.document, arbitrary: 1 }, data.metadata), false)
assert.equal(validDocument({ ...data.document, navAutoHide: true }, data.metadata), true)
assert.equal(validDocument({ ...data.document, navAutoHide: "true" }, data.metadata), false)
assert.equal(validDocument({ ...data.document, navPopout: "pill" }, data.metadata), true)
assert.equal(validDocument({ ...data.document, navPopout: "tiny" }, data.metadata), false)
assert.equal(validDocument({ ...data.document, pipHighlight: true }, data.metadata), true)
assert.equal(validDocument({ ...data.document, pipHighlight: 0 }, data.metadata), false)
assert.deepEqual(clampPlacement(data.metadata.profiles.compact, "max_speed", 999, 999), { x: 314, y: 78 })
const resizedWheel = copy(data.document)
resizedWheel.layouts.compact.steering_wheel.size = 70
resizedWheel.layouts.compact.steering_wheel.y = 160
assert.equal(validDocument(resizedWheel, data.metadata), true)
assert.deepEqual(clampPlacement(data.metadata.profiles.compact, "steering_wheel", 150, 170, resizedWheel.layouts.compact), { x: 150, y: 170 })
assert.deepEqual(clampPlacement(data.metadata.profiles.compact, "steering_wheel", 21, 176, resizedWheel.layouts.compact), { x: 21, y: 170 })
assert.deepEqual(clampPlacement(data.metadata.profiles.large, "current_speed", -999, -99), { x: -120, y: 30 }, "the sidebar-hidden screen is reachable")
assert.deepEqual(clampPlacement(data.metadata.profiles.large, "cruise_limits", 9999, 30), { x: 2130 - 480, y: 30 })
assert.deepEqual(clampPlacement(data.metadata.profiles.large, "torque_bar", -999, 759), { x: -120, y: 759 }, "the torque bar reaches the sidebar-hidden screen")
assert.equal(clampPlacement(data.metadata.profiles.large, "fake", 30, 30), null)
assert.equal(clampPlacement(data.metadata.profiles.large, "current_speed", NaN, 30), null)
assert.deepEqual(previewPoint({ clientX: 316, clientY: 200 }, { left: 100, top: 92, width: 432, height: 216 }, data.metadata.profiles.large), { x: 1080, y: 540 })

function editor() {
  const emitted = [], calls = [], backdropCalls = [], captures = new Set()
  const target = { setPointerCapture(id) { captures.add(id) }, hasPointerCapture(id) { return captures.has(id) }, releasePointerCapture(id) { captures.delete(id) } }
  const vm = { ...OnroadLayoutPage.setup({ mode: "local", unauthorized() {} }), $emit: (...args) => emitted.push(args),
    $refs: { preview: { ...target, getBoundingClientRect: () => ({ left: 100, top: 100, width: 1080, height: 540 }) } } }
  for (const [key, getter] of Object.entries(OnroadLayoutPage.computed)) Object.defineProperty(vm, key, { get: () => getter.call(vm) })
  for (const [key, method] of Object.entries(OnroadLayoutPage.methods)) vm[key] = method.bind(vm)
  // This editor fixture exercises interaction; native request/race behavior has its own actual feed tests.
  vm.artFeed.start = () => { vm.artFeed.active = true }
  vm.artFeed.update = () => {}
  vm.artFeed.stop = () => { vm.artFeed.active = false }
  vm.artFeed.pause = () => { vm.artFeed.active = false }
  vm.backdropFeed.start = () => { vm.backdropFeed.active = true; backdropCalls.push("start") }
  vm.backdropFeed.update = (...args) => backdropCalls.push(["update", ...args])
  vm.backdropFeed.stop = () => { vm.backdropFeed.active = false; backdropCalls.push("stop") }
  vm.state.data = snapshot(); vm.state.data.supportedProfiles = ['large', 'compact']
  // These geometry fixtures represent a previously saved On choice.
  vm.state.data.document.display = vm.state.data.defaults.display = { DeveloperSidebar: "On" }
  vm.state.draft = copy(vm.state.data.document); vm.state.status = "ready"; vm.state.selected = "current_speed"
  const publish = vm.feed.publish
  vm.feed = { load: () => calls.push("load"), save: (document) => calls.push(copy(document)) }
  const event = (x, y, pointerId = 1) => ({ clientX: x, clientY: y, pointerId, button: 0, currentTarget: { setPointerCapture() { throw new Error("Capture must belong to the stable preview") } }, preventDefault() {} })
  return { vm, event, emitted, calls, backdropCalls, captures, publish }
}

{
  const { vm } = editor()
  vm.state.profile = "large"
  vm.setPipHighlight(true)
  assert.equal(vm.state.draft.pipHighlight, true)
  vm.setPipHighlight("Off")
  assert.equal(vm.state.draft.pipHighlight, true)
  vm.setPipHighlight(false)
  assert.equal(Object.hasOwn(vm.state.draft, "pipHighlight"), false)
  vm.state.profile = "compact"
  vm.setPipHighlight(true)
  assert.equal(Object.hasOwn(vm.state.draft, "pipHighlight"), false)
}

// Snapping changes pointer placement only; a drag remains one history entry.
const snappedDrag = editor(), snapVm = snappedDrag.vm
const largePoint = (x, y, options = {}) => ({ ...snappedDrag.event(100 + x / 2, 100 + y / 2), pointerType: "mouse", ...options })
snapVm.startDrag("current_speed", largePoint(640, 30))
snapVm.moveDrag(largePoint(34, 430))
assert.equal(snapVm.layout.current_speed.x, 30)
assert.ok(snapVm.state.snapGuides.some(guide => guide.axis === "x" && guide.kind === "bounds"))
assert.equal(snapVm.snapSummary, "At the edge")
const cachedTargets = snapVm.state.drag.targets
snapVm.moveDrag(largePoint(35, 430))
assert.equal(snapVm.state.drag.targets, cachedTargets)
assert.equal(snapVm.snapInBar, false, "a mouse drag keeps the alignment chip on the preview")
snapVm.endDrag(largePoint(34, 430))
snapVm.state.touchArmed = "current_speed"
snapVm.startDrag("current_speed", largePoint(34, 430, { pointerType: "touch" }))
snapVm.moveDrag(largePoint(34, 300, { pointerType: "touch" }))  // past the finger slop
snapVm.moveDrag(largePoint(35, 430, { pointerType: "touch" }))
assert.equal(snapVm.snapInBar, true, "a finger drag shows the alignment in the save bar instead")
snapVm.endDrag(largePoint(35, 430, { pointerType: "touch" }))
assert.equal(snapVm.snapInBar, false)
assert.deepEqual(snapVm.state.snapGuides, [])
assert.equal(snapVm.state.history.undo.length, 1)
snapVm.undo()
assert.deepEqual(snapVm.layout.current_speed, snapshot().document.layouts.large.current_speed)
for (const bypass of ["alt", "disabled"]) {
  const free = editor().vm
  if (bypass === "disabled") free.state.snapEnabled = false
  free.startDrag("current_speed", largePoint(640, 30))
  free.endDrag(largePoint(34, 430, { altKey: bypass === "alt" }))
  assert.equal(free.layout.current_speed.x, 34)
  assert.deepEqual(free.state.snapGuides, [])
}
snapVm.startDrag("current_speed", largePoint(640, 30))
snapVm.moveDrag(largePoint(34, 430))
assert.ok(snapVm.state.snapGuides.length)
snapVm.cancelDrag()
assert.deepEqual(snapVm.layout.current_speed, snapshot().document.layouts.large.current_speed)
assert.deepEqual(snapVm.state.snapGuides, [])
snapVm.changePosition("current_speed", 34, 430)
snapVm.onKey("current_speed", { key: "ArrowLeft", preventDefault() {} })
assert.equal(snapVm.layout.current_speed.x, 33)
snapVm.onKey("current_speed", { key: "ArrowRight", shiftKey: true, preventDefault() {} })
assert.equal(snapVm.layout.current_speed.x, 43)
assert.deepEqual(snapVm.state.snapGuides, [])

for (const pointerType of ["mouse", "touch"]) {
  const phone = editor().vm
  phone.$refs.preview.getBoundingClientRect = () => ({ left: 0, top: 0, width: 360, height: 180 })
  for (const id of Object.keys(phone.layout)) if (id !== "current_speed") phone.state.hiddenPreviewWidgets.large[id] = true
  const phonePoint = (x, y) => ({ ...snappedDrag.event(x / 6, y / 6), pointerType })
  phone.state.touchArmed = "current_speed"
  phone.startDrag("current_speed", phonePoint(640, 30))
  phone.endDrag(phonePoint(75, 430))
  assert.equal(phone.layout.current_speed.x, pointerType === "touch" ? 30 : 75)
}
// Soft lock: a finger swiping across an unarmed widget scrolls past it; a tap or a short hold arms it.
{
  const soft = editor().vm
  const finger = (x, y) => largePoint(x, y, { pointerType: "touch" })
  const start = { ...soft.layout.current_speed }, selected = soft.state.selected
  soft.startDrag("current_speed", finger(640, 30))
  assert.equal(soft.state.drag, null, "an unarmed widget waits before it grabs")
  soft.moveDrag(finger(640, 200))
  soft.endDrag(finger(640, 200))
  assert.deepEqual(soft.layout.current_speed, start)
  assert.equal(soft.state.history.undo.length, 0)
  assert.equal(soft.state.selected, selected, "a swipe does not select")
  assert.equal(soft.state.touchArmed, null)
  soft.startDrag("current_speed", finger(640, 30))
  soft.endDrag(finger(640, 30))
  assert.equal(soft.state.touchArmed, "current_speed", "a tap arms the widget")
  assert.equal(soft.state.selected, "current_speed")
  assert.equal(soft.state.history.undo.length, 0)
  soft.startDrag("current_speed", finger(640, 30))
  assert.equal(soft.state.drag?.id, "current_speed", "an armed widget grabs at once")
  soft.moveDrag(finger(600, 200))
  soft.endDrag(finger(600, 200))
  assert.notDeepEqual(soft.layout.current_speed, start)
  assert.equal(soft.state.history.undo.length, 1)
  soft.undo()
  soft.state.touchArmed = null
  soft.startDrag("current_speed", finger(640, 30))
  soft.promotePendingTouch()
  assert.equal(soft.state.drag?.id, "current_speed", "holding still grabs the widget")
  assert.equal(soft.state.touchArmed, "current_speed")
  soft.cancelDrag()
  assert.deepEqual(soft.layout.current_speed, start)
  soft.state.touchArmed = null
  soft.startDrag("current_speed", finger(640, 30))
  soft.cancelDrag()
  soft.promotePendingTouch()
  assert.equal(soft.state.drag, null, "a cancelled press never grabs later")
  soft.state.touchArmed = "current_speed"
  soft.state.selected = "current_speed"
  soft.previewPointerDown({ button: 0, target: { closest: () => ({}) } })
  assert.equal(soft.state.selected, "current_speed", "tapping a widget keeps it selected")
  soft.previewPointerDown({ button: 0, target: { closest: () => null } })
  assert.equal(soft.state.selected, null, "tapping empty preview space lets go of the widget")
  assert.equal(soft.state.touchArmed, null)
}
const targetVisibility = editor().vm
targetVisibility.profile.widgets.pip = { ...widget("Side camera", "pip_camera", 60, 60, 400, 300), layer: "underlay" }
targetVisibility.layout.pip = { x: 400, y: 300, enabled: true }
targetVisibility.startDrag("current_speed", largePoint(640, 30))
targetVisibility.moveDrag(largePoint(464, 430))
assert.equal(targetVisibility.layout.current_speed.x, 460)
assert.ok(targetVisibility.state.snapGuides.some(guide => guide.label === "Side camera"))
targetVisibility.cancelDrag()
targetVisibility.togglePreviewVisibility("pip")
targetVisibility.startDrag("current_speed", largePoint(640, 30))
targetVisibility.moveDrag(largePoint(464, 430))
assert.equal(targetVisibility.layout.current_speed.x, 464)
targetVisibility.cancelDrag()
targetVisibility.startDrag("current_speed", largePoint(640, 30))
targetVisibility.moveDrag(largePoint(443, 430))
assert.equal(targetVisibility.layout.current_speed.x, 443, "torque arc footprint must not attract other widgets")
targetVisibility.cancelDrag()

const invalidSnap = editor().vm
invalidSnap.selectProfile("compact")
invalidSnap.$refs.preview.getBoundingClientRect = () => ({ left: 0, top: 0, width: 536, height: 240 })
invalidSnap.state.data.metadata.profiles.compact.reservedZones = [{ label: "Reserved", x: 174, y: 180, width: 282, height: 54 }]
const smallPoint = (x, y) => ({ ...snappedDrag.event(x, y), pointerType: "mouse" })
invalidSnap.startDrag("max_speed", smallPoint(0, 0))
invalidSnap.moveDrag(smallPoint(100, 18)) // Speed limit's top attracts to y=20, overlapping the reserved zone.
assert.equal(clampPlacement(invalidSnap.profile, "max_speed", 100, 20, invalidSnap.layout), null)
assert.deepEqual(invalidSnap.layout.max_speed, { x: 100, y: 18, enabled: true })
assert.deepEqual(invalidSnap.state.snapGuides, [{ axis: 'y', value: 180, kind: 'zone', label: 'a reserved area' }])
assert.equal(invalidSnap.state.placementError, "")
invalidSnap.moveDrag(smallPoint(100, 100))
assert.deepEqual(invalidSnap.layout.max_speed, { x: 100, y: 18, enabled: true })
assert.ok(invalidSnap.state.placementError)
invalidSnap.cancelDrag()

const traySnap = editor().vm
traySnap.layout.current_speed.enabled = false
traySnap.startDrag("current_speed", largePoint(2400, 0), true)
traySnap.moveDrag(largePoint(324, 550)) // Widget center follows the tray pointer.
assert.equal(traySnap.layout.current_speed.x, 30)
assert.equal(traySnap.layout.current_speed.enabled, true)
assert.ok(traySnap.state.snapGuides.length)
traySnap.moveDrag(largePoint(2400, 550))
assert.equal(traySnap.layout.current_speed.enabled, false)
assert.deepEqual(traySnap.state.snapGuides, [])
traySnap.cancelDrag()
assert.equal(traySnap.layout.current_speed.enabled, false)

const clampedSnap = editor().vm
Object.assign(clampedSnap.profile.widgets.driver_monitor, { expandable: false, bounds: { x: 30, y: 30, width: 300, height: 1020 } })
clampedSnap.layout.current_speed.x = 184
clampedSnap.startDrag("driver_monitor", largePoint(88, 808))
clampedSnap.moveDrag(largePoint(187, 400)) // Current speed at 184 is beyond the mover's own bounds.
assert.equal(clampedSnap.layout.driver_monitor.x, 138)
assert.deepEqual(clampedSnap.state.snapGuides.filter(guide => guide.axis === "x"),
  [{ axis: "x", value: 330, kind: "bounds", label: "the edge" }], "a clamped widget reports the edge it rests on, not the target it missed")
clampedSnap.moveDrag(largePoint(400, 400)) // Pushed far past the edge, it still reports resting on it.
assert.equal(clampedSnap.layout.driver_monitor.x, 138)
assert.ok(clampedSnap.state.snapGuides.some(guide => guide.axis === "x" && guide.value === 330 && guide.kind === "bounds"))
clampedSnap.cancelDrag()

const resizeSnap = editor().vm
resizeSnap.profile.widgets.map = { ...widget("Map", "nav_map", 200, 200, 300, 300),
  box: { minWidth: 100, maxWidth: 1000, minHeight: 100, maxHeight: 1000 } }
resizeSnap.layout.map = { x: 300, y: 300, width: 200, height: 200, enabled: true }
const resizePoint = (x, y, options = {}) => ({ ...largePoint(x, y, options), stopPropagation() {} })
resizeSnap.startResize("map", resizePoint(500, 500))
resizeSnap.moveDrag(resizePoint(564, 593)) // Right and bottom edges meet the cruise card's (568, 597).
assert.deepEqual([resizeSnap.layout.map.width, resizeSnap.layout.map.height], [268, 297])
assert.deepEqual([resizeSnap.layout.map.x, resizeSnap.layout.map.y], [300, 300])
assert.equal(resizeSnap.state.snapGuides.length, 2)
resizeSnap.endDrag(resizePoint(564, 593))
assert.deepEqual(resizeSnap.state.snapGuides, [])
assert.equal(resizeSnap.state.history.undo.length, 1)
resizeSnap.undo()
resizeSnap.startResize("map", resizePoint(500, 500))
resizeSnap.moveDrag(resizePoint(564, 593, { altKey: true }))
assert.deepEqual([resizeSnap.layout.map.width, resizeSnap.layout.map.height], [264, 293])
assert.deepEqual(resizeSnap.state.snapGuides, [])
resizeSnap.cancelDrag()
resizeSnap.profile.widgets.map.box.maxWidth = 250
resizeSnap.startResize("map", resizePoint(500, 500))
resizeSnap.moveDrag(resizePoint(564, 593))
assert.equal(resizeSnap.layout.map.width, 250)
assert.deepEqual(resizeSnap.state.snapGuides, [])
resizeSnap.cancelDrag()

const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage"), preferences = new Map()
try {
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: key => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value)
  } })
  assert.equal(editor().vm.state.hiddenPreviewWidgets.compact.pip_left, true)
  assert.equal(OnroadLayoutPage.setup({ projection: true }).state.hiddenPreviewWidgets.compact.pip_left, undefined)
  preferences.set("gx-layout-preview-visibility-v2:comma", JSON.stringify({ compact: { pip_left: false } }))
  assert.equal(editor().vm.state.hiddenPreviewWidgets.compact.pip_left, false)
  preferences.delete("gx-layout-preview-visibility-v2:comma")
  const preference = editor().vm
  assert.equal(preference.state.snapEnabled, true)
  preference.toggleSnap()
  assert.equal(preferences.get("gx-layout-snap-v1"), "0")
  assert.equal(editor().vm.state.snapEnabled, false)
  assert.equal(OnroadLayoutPage.setup({ projection: true }).state.snapEnabled, false)
  preference.toggleSnap()
  assert.equal(preferences.get("gx-layout-snap-v1"), "1")
  assert.equal(editor().vm.state.snapEnabled, true)
  Object.defineProperty(globalThis, "localStorage", { configurable: true, get() { throw new Error("Storage blocked") } })
  const blocked = editor().vm
  assert.equal(blocked.state.snapEnabled, true)
  blocked.toggleSnap()
  assert.equal(blocked.state.snapEnabled, false)
} finally {
  if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage)
  else delete globalThis.localStorage
}
for (const [guides, expected] of [
  [[{ axis: "x", kind: "center" }, { axis: "y", kind: "center" }], "Centered on the screen"],
  [[{ axis: "x", kind: "center" }], "Centered across"],
  [[{ axis: "y", kind: "center" }], "Centered top to bottom"],
  [[{ label: "Home" }, { label: "Home" }, { label: "Work" }], "Lined up with Home and Work"],
  [[{ label: "the edge" }, { label: "Home" }], "At the edge, lined up with Home"],
  [[{ axis: "x", kind: "center", label: "the center" }, { axis: "y", kind: "bounds", label: "the edge" }], "Centered across, at the edge"],
  [[{ axis: "y", kind: "center", label: "the center" }, { axis: "x", kind: "widget", label: "Home" }, { axis: "y", kind: "widget", label: "Work" }],
    "Centered top to bottom, lined up with Home"],
]) {
  snapVm.state.snapGuides = guides
  assert.equal(snapVm.snapSummary, expected)
}
for (const clear of [() => snapVm.selectProfile("compact")]) {
  snapVm.state.snapGuides = [{ axis: "x", value: 30, kind: "bounds", label: "the edge" }]
  clear()
  assert.deepEqual(snapVm.state.snapGuides, [])
}
console.log("Layout snapping integration: drag, touch, targets, fallback, resize, history, preference and keyboard passed")

// Layer visibility is local to the arrangement preview, including required widgets.
for (const projection of [false, true]) {
  const visibility = editor().vm
  visibility.projection = projection
  const original = copy(visibility.state.draft)
  const order = visibility.layerWidgets.map(widget => widget.id)
  visibility.profile.widgets.current_speed.required = true
  visibility.togglePreviewVisibility("current_speed")
  assert.equal(visibility.previewHidden("current_speed"), true)
  assert.equal(visibility.renderWidgets.some(widget => widget.id === "current_speed"), false)
  assert.deepEqual(visibility.layerWidgets.map(widget => widget.id), order)
  assert.deepEqual(visibility.state.draft, original)
  assert.equal(visibility.dirty, false)
  assert.equal(visibility.canUndo, false)
  visibility.state.profile = "compact"
  assert.equal(visibility.previewHidden("current_speed"), false)
  visibility.state.profile = "large"
  visibility.togglePreviewVisibility("current_speed")
  assert.equal(visibility.renderWidgets.some(widget => widget.id === "current_speed"), true)
  assert.deepEqual(visibility.state.draft, original)
}

const dmEditor = editor().vm
dmEditor.changePosition("driver_monitor", 700, 600)
dmEditor.selectProfile("compact")
dmEditor.changePosition("driver_monitor", 90, 70)
assert.deepEqual(dmEditor.state.draft.layouts.large.driver_monitor, { x: 700, y: 600, enabled: true })
assert.deepEqual(dmEditor.layout.driver_monitor, { x: 90, y: 70, enabled: true })
dmEditor.changePosition("driver_monitor", 200, 190) // Clamped to the bottom edge; nothing reserves this space now.
assert.deepEqual(dmEditor.layout.driver_monitor, { x: 200, y: 180, enabled: true })
dmEditor.remove("driver_monitor")
assert.equal(dmEditor.layout.driver_monitor.enabled, false)
dmEditor.add("driver_monitor")
assert.equal(dmEditor.layout.driver_monitor.enabled, true)
dmEditor.resetLayout()
assert.deepEqual(dmEditor.layout.driver_monitor, { x: 16, y: 10, enabled: true })
assert.equal(dmEditor.state.draft.layouts.large.driver_monitor.x, 700)

const wheelEditor = editor().vm
wheelEditor.state.selected = "steering_wheel"
wheelEditor.resizeSelected({ target: { value: "240" } })
assert.equal(wheelEditor.layout.steering_wheel.size, 240)
assert.equal(wheelEditor.renderWidgets.find((widget) => widget.id === "steering_wheel").width, 240)
wheelEditor.undo()
assert.equal(wheelEditor.layout.steering_wheel.size, 192)
wheelEditor.redo()
assert.equal(wheelEditor.layout.steering_wheel.size, 240)
wheelEditor.selectProfile("compact")
wheelEditor.state.selected = "steering_wheel"
wheelEditor.resizeSelected({ target: { value: "70" } })
assert.deepEqual(wheelEditor.layout.steering_wheel, { x: 21, y: 170, enabled: true, size: 70 })
assert.equal(wheelEditor.state.draft.layouts.large.steering_wheel.size, 240)
wheelEditor.resetLayout()
assert.equal(wheelEditor.layout.steering_wheel.size, 50)
assert.equal(wheelEditor.state.draft.layouts.large.steering_wheel.size, 240)
function rotationSnapshot() {
  const sample = snapshot()
  sample.metadata.profiles.large.widgets.steering_wheel.rotateToggle = true
  sample.metadata.profiles.large.widgets.steering_wheel.default.rotate = false
  sample.defaults.layouts.large.steering_wheel.rotate = false
  return sample
}

{
  const sample = rotationSnapshot()
  assert.equal(validSnapshot(sample), true, "Version 16 documents may omit the new opt-in")
  const wheel = sample.document.layouts.large.steering_wheel
  wheel.rotate = true
  assert.equal(validSnapshot(sample), true)
  assert.equal(previewDocument(sample.document).layouts.large.steering_wheel.rotate, true)
  for (const invalid of [null, "true", 1]) {
    wheel.rotate = invalid
    assert.equal(validSnapshot(sample), false)
  }
  wheel.rotate = false
  sample.document.layouts.compact.steering_wheel.rotate = false
  assert.equal(validSnapshot(sample), false)
  delete sample.document.layouts.compact.steering_wheel.rotate
  sample.metadata.profiles.compact.widgets.steering_wheel.rotateToggle = true
  assert.equal(validSnapshot(sample), false)
  delete sample.metadata.profiles.compact.widgets.steering_wheel.rotateToggle
  sample.document.layouts.large.driver_monitor.rotate = true
  assert.equal(validSnapshot(sample), false)
  delete sample.document.layouts.large.driver_monitor.rotate
  delete sample.metadata.profiles.large.widgets.steering_wheel.rotateToggle
  assert.equal(validSnapshot(sample), false, "Capability metadata is required for the new field")
}

{
  const { vm, calls } = editor()
  vm.state.data = rotationSnapshot()
  vm.state.data.supportedProfiles = ["large", "compact"]
  vm.state.draft = copy(vm.state.data.document)
  vm.state.selected = "steering_wheel"
  assert.equal(vm.canRotateWheel, true)
  vm.setWheelRotation("On")
  assert.equal(vm.layout.steering_wheel.rotate, true)
  vm.undo()
  assert.equal(vm.layout.steering_wheel.rotate, undefined)
  vm.redo()
  vm.save()
  assert.equal(calls.at(-1).layouts.large.steering_wheel.rotate, true)
  vm.selectProfile("compact")
  vm.state.selected = "steering_wheel"
  assert.equal(vm.canRotateWheel, false)
  vm.setWheelRotation("On")
  assert.equal(vm.layout.steering_wheel.rotate, undefined)
  vm.resetLayout()
  assert.equal(vm.state.draft.layouts.large.steering_wheel.rotate, true)
  vm.selectProfile("large")
  vm.state.selected = "steering_wheel"
  vm.state.data.metadata.projection = true
  assert.equal(vm.canRotateWheel, false)
  vm.setWheelRotation("Off")
  assert.equal(vm.layout.steering_wheel.rotate, true)
  delete vm.state.data.metadata.projection
  vm.setWheelRotation("Off")
  assert.equal(vm.layout.steering_wheel.rotate, false)
  vm.setWheelRotation("On")
  vm.resetLayout()
  assert.equal(vm.layout.steering_wheel.rotate, false)
  assert.match(ONROAD_LAYOUT_TEMPLATE, /v-if="canRotateWheel"[^\n]*Rotate with steering/)
}

const dragWheel = editor()
dragWheel.vm.state.selected = "steering_wheel"
dragWheel.vm.resizeSelected({ target: { value: "240" } })
dragWheel.vm.startDrag("steering_wheel", dragWheel.event(954, 197.5))
dragWheel.vm.moveDrag(dragWheel.event(964, 197.5))
dragWheel.vm.endDrag(dragWheel.event(964, 197.5))
assert.deepEqual(dragWheel.vm.layout.steering_wheel, { x: 1590, y: 75, enabled: true, size: 240 })
assert.equal(dragWheel.captures.size, 0)


const torqueEditor = editor().vm
torqueEditor.changePosition("torque_bar", 500, 650)
torqueEditor.selectProfile("compact")
torqueEditor.changePosition("torque_bar", 174, 179)
assert.deepEqual(torqueEditor.renderWidgets.map(widget => widget.id), torqueEditor.layerWidgets.map(widget => widget.id).reverse())
assert.equal(torqueEditor.state.draft.layouts.large.torque_bar.x, 500)
assert.equal(torqueEditor.layout.torque_bar.y, 179)
torqueEditor.remove("torque_bar")
assert.equal(torqueEditor.layout.torque_bar.enabled, false)
torqueEditor.add("torque_bar")
assert.equal(torqueEditor.layout.torque_bar.enabled, true)
const { vm, event, emitted, calls, backdropCalls, captures } = editor()
// The comma's real screen loads behind the arrangement with the editor.
assert.deepEqual(backdropCalls.map((call) => Array.isArray(call) ? call[0] : call).slice(-2), ["start", "update"])
assert.deepEqual(backdropCalls.at(-1).slice(2, 5), ["large", "general", false])
assert.equal(vm.dirty, false)
vm.changePosition("current_speed", 700, 200)
vm.selectProfile("compact")
vm.changePosition("max_speed", 200, 18)
vm.state.selected = "driver_monitor"
vm.color("cardFill", "#112233aa")
vm.resetLayout()
assert.equal(vm.layout.max_speed.x, 0)
assert.equal(vm.state.draft.layouts.large.current_speed.x, 700)
assert.equal(vm.selectedColors.cardFill, "#112233AA")
vm.changePosition("max_speed", 200, 18)
vm.resetColors()
assert.equal(vm.selectedColors.cardFill, "#00000000")
assert.equal(vm.layout.max_speed.x, 200)
vm.state.data.metadata.profiles.compact.reservedZones = [{ label: "Reserved", x: 174, y: 200, width: 100, height: 40 }]
vm.changePosition("max_speed", 200, 65)
assert.equal(vm.layout.max_speed.y, 18)
assert.ok(vm.state.placementError)
const compactPoint = (x, y) => event(100 + x * 1080 / 536, 100 + y * 540 / 240)
vm.startDrag("speed_limit", compactPoint(350, 40))
vm.moveDrag(compactPoint(350, 100))
assert.equal(vm.layout.speed_limit.y, 80)
vm.endDrag(compactPoint(350, 100))
assert.equal(vm.layout.speed_limit.y, 80)
assert.equal(vm.state.drag, null)
vm.selectProfile("large")
assert.equal(vm.layout.current_speed.x, 700)
vm.onKey("current_speed", { key: "ArrowRight", shiftKey: true, preventDefault() {} })
assert.equal(vm.layout.current_speed.x, 710)
vm.onKey("current_speed", { key: "Delete", preventDefault() {} })
assert.equal(vm.state.removeConfirm, "current_speed")
assert.equal(vm.layout.current_speed.enabled, true)
vm.confirmRemove()
assert.equal(vm.layout.current_speed.enabled, false)
assert.equal(vm.inactiveWidgets.length, 1)
vm.startDrag("current_speed", event(1300, 100), true)
vm.moveDrag(event(500, 300))
assert.equal(vm.layout.current_speed.enabled, true)
assert.equal(vm.inactiveWidgets.length, 1) // Keep the captured tray element mounted during the drag.
assert.equal(vm.state.drag.fromTray, true)
assert.deepEqual({ ...vm.layout.current_speed }, { x: 510, y: 250, enabled: true })
assert.equal(captures.has(1), true)
vm.endDrag(event(500, 300))
assert.equal(captures.size, 0)
assert.equal(vm.inactiveWidgets.length, 0)
vm.startDrag("current_speed", event(400, 250))
vm.moveDrag(event(2000, 2000))
assert.deepEqual({ ...vm.layout.current_speed }, { x: 1250, y: 750, enabled: true })
vm.cancelDrag()
assert.deepEqual({ ...vm.layout.current_speed }, { x: 510, y: 250, enabled: true })
vm.remove("current_speed")
vm.startDrag("current_speed", event(1300, 100), true)
vm.moveDrag(event(500, 300, 2)) // A second pointer cannot change this drag.
assert.equal(vm.layout.current_speed.enabled, false)
vm.endDrag(event(1300, 100))
assert.equal(vm.layout.current_speed.enabled, false)
vm.add("current_speed")
assert.deepEqual({ ...vm.layout.current_speed }, { x: 510, y: 250, enabled: true })
vm.color("text", "invalid")
assert.match(vm.state.colorError, /eight hex digits/)
assert.equal(vm.selectedColors.text, "#FFFFFFFF")
vm.colorRgb("text", { target: { value: "#abcdef" } })
vm.colorAlpha("text", { target: { value: "128" } })
assert.equal(vm.selectedColors.text, "#ABCDEF80")
// Driving scenes do not leave a CEM editing placeholder behind.
assert.doesNotMatch(OnroadLayoutPage.template, /data-preview-source="cem-hint"/)
// The Small screen shows the tap-areas chip under the layout instead of over it.
assert.match(OnroadLayoutPage.template, /state\.profile !== 'compact'" class="gx-layout__stage-chip gx-pill" aria-hidden="true"><i class="bi bi-grid-3x3-gap"><\/i>Tap areas/)
assert.match(OnroadLayoutPage.template, /state\.profile === 'compact'" class="gx-layout__stage-chip gx-layout__stage-chip--below gx-pill"/)
// One scene dropdown, grouped, with every scene exactly once.
assert.deepEqual(vm.sceneGroups.map(group => group.label), ["Edit everything", "Preview driving scenario", "Preview Automatic End to End scenario", "Preview speed limit scenario"])
assert.deepEqual(vm.sceneGroups.flatMap(group => group.scenes.map(scene => scene.id)).sort(), vm.scenes.map(scene => scene.id).sort())
// Compact exposes its pedal and display-only states just like the large screen.
vm.state.scene = "slc_display"
vm.selectProfile("compact")
assert.equal(vm.state.scene, "slc_display")
const smallScenes = vm.sceneGroups.flatMap(group => group.scenes.map(scene => scene.id))
for (const id of ["slc_pedal", "slc_display", "slc_retained"]) assert.ok(smallScenes.includes(id), id)
assert.ok(smallScenes.includes("slc_unavailable") && smallScenes.includes("slc_disengaged"))
vm.selectProfile("large")
assert.equal(vm.sceneGroups.flatMap(group => group.scenes).length, vm.scenes.length)
// The preview names the one saved layout; scenarios only preview it.
const layoutName = (projection, profile) => OnroadLayoutPage.computed.layoutName.call({ projection, state: { profile } })
assert.deepEqual([layoutName(false, "large"), layoutName(false, "compact"), layoutName(true, "large")], ["Big layout", "Small layout", "StarPort layout"])
assert.match(OnroadLayoutPage.template, /:data-collapsed-label="scene\.shortLabel \|\| scene\.label"/)
assert.match(OnroadLayoutPage.template, /<template #note>Scenarios only preview your one <strong>\{\{ layoutName \}\}<\/strong>/)
assert.match(OnroadLayoutPage.template, /<p v-else class="gx-note gx-layout__scenario-note">One scenario · Edits your whole layout<\/p>/)
assert.match(OnroadLayoutPage.template, /<GalaxySelect class="gx-field gx-field--full" aria-label="Preview scene"/)
// The widget open in Edit glows; the sources panel is a layout setting, not an on-screen toggle.
assert.match(OnroadLayoutPage.template, /'is-editing': state\.showEditingAids && state\.inspectorPanel === 'edit' && state\.selected === widget\.id/)
// Sources sit inside the cruise card (or a card right under it), so its box grows and a low card moves up to fit.
vm.state.data.metadata.profiles.large.widgets.cruise_limits.sourcesExtent = { inline: 76, card: 84 }
vm.state.selected = "cruise_limits"
const cardBefore = { ...vm.layout.cruise_limits }
vm.layout.cruise_limits.y = 1050 - 522
vm.setSpeedSources("speedSources", true)
assert.equal(vm.state.draft.speedSources, true)
assert.equal(vm.profile.widgets.cruise_limits.height, 522 + 76)
assert.equal(vm.layout.cruise_limits.y, 1050 - 522 - 76)
vm.setSpeedSources("speedSourcesCard", true)
assert.equal(vm.profile.widgets.cruise_limits.height, 522 + 84)
assert.equal(vm.layout.cruise_limits.y, 1050 - 522 - 84)
vm.undo(); vm.undo()
assert.notEqual(vm.state.draft.speedSources, true)
assert.equal(vm.profile.widgets.cruise_limits.height, 522)
assert.equal(vm.layout.cruise_limits.y, 1050 - 522)
Object.assign(vm.layout.cruise_limits, cardBefore)
vm.state.selected = "current_speed"
vm.setSpeedSources("speedSources", true)
assert.notEqual(vm.state.draft.speedSources, true) // Only from the cruise widget's own panel.
vm.state.selected = "cruise_limits"
assert.doesNotMatch(OnroadLayoutPage.template, /speedAlign|Text alignment/)
assert.equal(OnroadLayoutPage.methods.setSpeedAlign, undefined)
vm.setSpeedSources("palette", true)
assert.equal(vm.state.draft.palette === true, false) // Only the two sources settings.
// Moving or removing widgets keeps the same backdrop; scene and size changes replace it.
const backdropCount = backdropCalls.length
vm.changePosition("current_speed", 720, 220)
vm.changePosition("current_speed", 510, 250)
vm.remove("current_speed")
vm.add("current_speed")
assert.equal(backdropCalls.length, backdropCount)
vm.selectProfile("compact")
assert.equal(backdropCalls.at(-1)[2], "compact")
vm.state.scene = "braking"
assert.equal(backdropCalls.at(-1)[3], "braking")
vm.selectProfile("large")
vm.state.scene = "engaged"
vm.color("text", "#ABCDEF81")
assert.equal(backdropCalls.length, backdropCount + 5) // Color edits change the real screen too.
vm.color("text", "#ABCDEF80")
const draggingCount = backdropCalls.length
vm.startDrag("current_speed", event(500, 200))
vm.moveDrag(event(700, 250))
vm.cancelDrag()
assert.equal(backdropCalls.length, draggingCount)
vm.state.data.editable = false
assert.equal(backdropCalls.at(-1), "stop")
vm.state.data.editable = true
vm.requestLeave("reload")
assert.equal(vm.state.discard, "reload")
assert.equal(calls.length, 0)
assert.equal(vm.editable, false)
vm.state.discard = null
vm.save()
assert.equal(calls.length, 1)
assert.equal(calls[0].layouts.compact.max_speed.x, 200)
vm.requestLeave("back")
assert.equal(emitted.length, 0)
vm.leave("back")
assert.deepEqual(emitted, [["close"]])
vm.state.data.editable = false
const parkedDraft = copy(vm.state.draft)
vm.changePosition("current_speed", 99, 99); vm.remove(); vm.resetLayout(); vm.resetColors(); vm.color("text", "#00000000"); vm.save()
assert.deepEqual(copy(vm.state.draft), parkedDraft)
assert.equal(calls.length, 1)

const historyEditor = editor()
const history = historyEditor.vm
assert.equal(history.canUndo, false)
assert.equal(history.stockChanged, false)
history.resetToStock()
assert.equal(history.state.history.undo.length, 0)
history.remove("current_speed")
history.changePosition("current_speed", 700, 200) // Disabled widgets keep editable positions.
assert.equal(history.state.history.undo.length, 2)
history.undo()
assert.deepEqual(copy(history.layout.current_speed), { x: 640, y: 30, enabled: false })
history.undo()
assert.deepEqual(copy(history.layout.current_speed), { x: 640, y: 30, enabled: true })
history.redo()
history.redo()
assert.deepEqual(copy(history.layout.current_speed), { x: 700, y: 200, enabled: false })
history.selectProfile("compact")
history.changePosition("max_speed", 200, 18)
history.undo()
assert.equal(history.layout.max_speed.x, 0)
assert.equal(history.state.draft.layouts.large.current_speed.x, 700)
history.redo()
assert.equal(history.layout.max_speed.x, 200)

const dragEditor = editor()
const dragged = dragEditor.vm
const beforeDrag = copy(dragged.state.draft)
dragged.startDrag("current_speed", dragEditor.event(500, 150))
dragged.moveDrag(dragEditor.event(600, 200))
dragged.moveDrag(dragEditor.event(700, 250))
assert.equal(dragged.state.history.undo.length, 0)
dragged.undo() // History cannot replace a draft during an active gesture.
assert.equal(dragged.state.drag.id, "current_speed")
dragged.endDrag(dragEditor.event(700, 250))
assert.equal(dragged.state.history.undo.length, 1)
const afterDrag = copy(dragged.state.draft)
dragged.undo()
assert.deepEqual(copy(dragged.state.draft), beforeDrag)
dragged.redo()
assert.deepEqual(copy(dragged.state.draft), afterDrag)
dragged.startDrag("current_speed", dragEditor.event(700, 250))
dragged.moveDrag(dragEditor.event(800, 300))
dragged.cancelDrag()
assert.deepEqual(copy(dragged.state.draft), afterDrag)
assert.equal(dragged.state.history.undo.length, 1)
assert.equal(dragged.state.history.redo.length, 0)
dragged.remove("current_speed")
const beforeTray = copy(dragged.state.draft)
const historySize = dragged.state.history.undo.length
dragged.startDrag("current_speed", dragEditor.event(1300, 100), true)
dragged.moveDrag(dragEditor.event(500, 300))
dragged.endDrag(dragEditor.event(500, 300))
assert.equal(dragged.state.history.undo.length, historySize + 1)
dragged.undo()
assert.deepEqual(copy(dragged.state.draft), beforeTray)

const colorEditor = editor().vm
colorEditor.colorAlpha("text", { target: { value: "200" } })
colorEditor.colorAlpha("text", { target: { value: "180" } })
colorEditor.colorAlpha("text", { target: { value: "160" } })
assert.equal(colorEditor.state.history.undo.length, 1)
colorEditor.undo()
assert.equal(colorEditor.selectedColors.text, "#FFFFFFFF")
colorEditor.redo()
assert.equal(colorEditor.selectedColors.text, "#FFFFFFA0")
colorEditor.finishColorEdit()
colorEditor.colorRgb("text", { target: { value: "#abcdef" } })
colorEditor.colorRgb("text", { target: { value: "#123456" } })
assert.equal(colorEditor.state.history.undo.length, 2)
colorEditor.undo()
assert.equal(colorEditor.selectedColors.text, "#FFFFFFA0")
colorEditor.colorText("text", { target: { value: "#01020304" } })
assert.equal(colorEditor.canRedo, false) // A fresh edit replaces the redo branch.

const stockFixture = editor()
const stockEditor = stockFixture.vm
stockEditor.changePosition("current_speed", 700, 200)
stockEditor.remove("driver_monitor")
stockEditor.changePosition("driver_monitor", 100, 700)
stockEditor.selectProfile("compact")
stockEditor.changePosition("max_speed", 200, 18)
stockEditor.state.selected = "driver_monitor"
stockEditor.color("cardFill", "#11223344")
const beforeStock = copy(stockEditor.state.draft)
const beforeStockHistory = stockEditor.state.history.undo.length
stockEditor.resetToStock()
assert.deepEqual(copy(stockEditor.state.draft), stockEditor.state.data.defaults)
assert.equal(stockEditor.state.history.undo.length, beforeStockHistory + 1)
assert.match(stockEditor.state.notice, /Save to apply/)
stockEditor.undo()
assert.deepEqual(copy(stockEditor.state.draft), beforeStock)
stockEditor.redo()
assert.deepEqual(copy(stockEditor.state.draft), stockEditor.state.data.defaults)
stockFixture.publish({ status: "ready", data: { ...snapshot(), document: copy(stockEditor.state.draft) },
  draft: copy(stockEditor.state.draft), notice: "Colors and both layouts saved." })
assert.equal(stockEditor.canUndo, false)
assert.equal(stockEditor.canRedo, false)
stockEditor.changePosition("max_speed", 100, 18)
assert.equal(stockEditor.canUndo, true)
stockFixture.publish({ status: "ready", error: "Reload failed." })
assert.equal(stockEditor.canUndo, true) // Failed reads keep the current draft and history.
stockFixture.publish({ status: "ready", data: snapshot(), draft: copy(snapshot().document) })
assert.equal(stockEditor.canUndo, false)
assert.equal(stockEditor.canRedo, false)
stockEditor.state.data.editable = false
stockEditor.changePosition("max_speed", 200, 18)
stockEditor.undo()
stockEditor.resetToStock()
assert.deepEqual(copy(stockEditor.state.draft), snapshot().document)
assert.match(OnroadLayoutPage.template, /Reset to stock StarPilot/)
assert.match(OnroadLayoutPage.template, /@click="undo"/)
assert.match(OnroadLayoutPage.template, /@click="redo"/)
assert.match(OnroadLayoutPage.template, /class="gx-layout__remove gx-icon-btn"/)
assert.match(OnroadLayoutPage.template, /Remove widget/)
assert.doesNotMatch(OnroadLayoutPage.template, />Remove from layout</)
assert.match(OnroadLayoutPage.template, /:clock24-hour="!!state\.draft\.clock24Hour"/)
assert.match(LayoutWidgetPreview.template, /clock24Hour \? '18:00' : '12:00 PM'/)

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
function feedFixture() {
  const requests = [], updates = [], timers = new Map(); let nextTimer = 0, unauthorized = 0
  const feed = new OnroadLayoutFeed({ publish: (value) => updates.push(value), unauthorized: () => { unauthorized++ },
    fetcher: (url, options) => new Promise((resolve) => requests.push({ url, options, resolve })),
    later: (fn, ms) => { fn.delay = ms; timers.set(++nextTimer, fn); return nextTimer }, cancelTimer: (id) => timers.delete(id) })
  async function reply(index, body = snapshot(), status = 200) {
    requests[index].resolve({ ok: status === 200, status, json: async () => body }); await flush()
  }
  function fire(ms) {
    const entry = [...timers.entries()].find(([, fn]) => fn.delay === ms)
    if (!entry) return false
    timers.delete(entry[0]); entry[1](); return true
  }
  return { feed, requests, updates, timers, reply, fire, get unauthorized() { return unauthorized } }
}
const normal = feedFixture()
normal.feed.start()
assert.equal(normal.requests[0].url, "./api/ui/layout")
const legacyAlignment = snapshot()
legacyAlignment.document.speedAlign = "right"
await normal.reply(0, legacyAlignment)
const draft = copy(normal.feed.data.document); draft.layouts.compact.max_speed.x = 80
normal.feed.save(draft)
normal.feed.load(); normal.feed.save(draft)
assert.equal(normal.requests.length, 2) // No load or second save may race a dispatched save.
assert.deepEqual(JSON.parse(normal.requests[1].options.body), { revision: "saved-revision", document: draft })
assert.equal(normal.requests[1].options.credentials, "same-origin")
await normal.reply(1, { ...snapshot(), document: draft, revision: "new-revision" })
assert.equal(normal.updates.at(-1).draft.layouts.compact.max_speed.x, 80)
assert.equal(normal.updates.at(-1).draft.speedAlign, "right") // Unrelated edits preserve legacy layout fields.
assert.equal(normal.feed.data.revision, "new-revision")

for (const status of [409, 503, 400]) {
  const conflict = feedFixture(); conflict.feed.start(); await conflict.reply(0)
  conflict.feed.save(draft); await conflict.reply(1, {}, status)
  assert.equal(conflict.feed.needsReload, true)
  assert.equal(conflict.updates.at(-1).draft, undefined) // Failure never replaces the unsaved document.
  conflict.feed.save(draft); assert.equal(conflict.requests.length, 2)
  conflict.feed.load(); await conflict.reply(2)
  assert.equal(conflict.feed.needsReload, false)
}
const timeout = feedFixture(); timeout.feed.start(); await timeout.reply(0); timeout.feed.save(draft)
const expire = timeout.timers.get(timeout.feed.timer); expire()
assert.match(timeout.updates.at(-1).error, /checks the saved layout/)
assert.equal(timeout.requests[1].options.signal.aborted, true)
await timeout.reply(1, { ...snapshot(), document: draft })
assert.equal(timeout.feed.data.document.layouts.compact.max_speed.x, 0)
const late = feedFixture(); late.feed.start(); late.feed.stop(); await late.reply(0)
assert.equal(late.feed.data, null)
const invalid = feedFixture(); invalid.feed.start(); await invalid.reply(0, { ...snapshot(), editable: "yes" })
assert.equal(invalid.feed.data, null)
assert.equal(invalid.updates.at(-1).status, "unavailable")
const unauthorized = feedFixture(); unauthorized.feed.start(); await unauthorized.reply(0, {}, 401)
assert.equal(unauthorized.unauthorized, 1)

const settling = feedFixture()
settling.feed.start(); await settling.reply(0, { ...snapshot(), editable: false })
assert.equal(settling.updates.at(-1).data.editable, false)
assert.equal(settling.fire(5000), true)
assert.equal(settling.requests.length, 2)
await settling.reply(1, { ...snapshot(), editable: true })
assert.equal(settling.updates.at(-1).data.editable, true)
assert.equal([...settling.timers.values()].some((fn) => fn.delay === 5000), true)

const stoppedRetry = feedFixture()
stoppedRetry.feed.start(); await stoppedRetry.reply(0, { ...snapshot(), editable: false })
const pendingRetry = [...stoppedRetry.timers.values()].find((fn) => fn.delay === 5000)
stoppedRetry.feed.stop(); pendingRetry()
assert.equal(stoppedRetry.requests.length, 1)

const manualRetry = feedFixture()
manualRetry.feed.start(); await manualRetry.reply(0, { ...snapshot(), editable: false })
const cancelledRetry = [...manualRetry.timers.values()].find((fn) => fn.delay === 5000)
manualRetry.feed.load()
cancelledRetry()
assert.equal(manualRetry.requests.length, 2)
await manualRetry.reply(1, snapshot())
assert.equal(manualRetry.updates.at(-1).data.editable, true)

const boundedRetry = feedFixture()
boundedRetry.feed.start()
for (let index = 0; index < 4; index++) {
  await boundedRetry.reply(index, { ...snapshot(), editable: false })
  boundedRetry.fire(5000)
}
assert.equal(boundedRetry.requests.length, 5)
boundedRetry.feed.stop()
assert.equal([...boundedRetry.timers.values()].some((fn) => fn.delay === 5000), false)

const visual = SETTINGS_SECTIONS.find(({ id }) => id === "visual")
const rows = SettingsPage.computed.visibleRows.call({ initialPage: "hub", activeSection: visual,
  state: { data: { page: "hub" }, query: "" } })
assert.equal(rows.filter(({ row }) => row.page === "ui_layout").length, 0)
const navigated = [], host = { initialPage: "hub", state: {}, feed: { stop: () => navigated.push("stop"), load: () => assert.fail("Layout is not a generic settings endpoint"), start: (page) => navigated.push(page) } }
SettingsPage.methods.open.call(host, "ui_layout")
assert.equal(host.state.layoutOpen, true)
SettingsPage.methods.closeLayout.call(host)
assert.equal(host.state.section, "visual")
assert.deepEqual(navigated, ["stop", "hub"])
host.initialPage = "appearance"
SettingsPage.methods.open.call(host, "ui_layout")
SettingsPage.methods.closeLayout.call(host)
assert.deepEqual(navigated.slice(-2), ["stop", "appearance"])
const appSource = readFileSync(new URL("../web/js/app.js", import.meta.url), "utf8")
const editorSource = readFileSync(new URL("../web/js/onroad-layout.js", import.meta.url), "utf8")
const catalog = JSON.parse(readFileSync(new URL("../web/data/catalog.json", import.meta.url), "utf8"))
assert.ok(appSource.includes("['/theme_maker', '/theme_maker/starport'].includes(route.path)"))
assert.ok(appSource.includes(`:key="'layout:' + route.path" :projection="route.path ===`))
assert.ok(appSource.includes('@target="go($event ==='))
assert.match(appSource, /goFromMenu\(path\)/)
assert.match(appSource, /requestLeave\(proceed, presentation\)/)
assert.match(appSource, /@click="goFromMenu\(item\.path\)"/)
assert.equal(OnroadLayoutPage.template, ONROAD_LAYOUT_TEMPLATE, "the page uses the extracted template")
assert.equal(OnroadLayoutPage.components.LayoutWidgetPreview, LayoutWidgetPreview, "the template preview uses the actual component")
assert.match(OnroadLayoutPage.template, /<LayoutWidgetPreview :widget="widget"/)
assert.doesNotMatch(OnroadLayoutPage.template, /<LayoutWidgetPreview v-if="!state\.preview\.url"/)
assert.match(OnroadLayoutPage.template, /<image v-if="nativeBackdropReady" :href="layers\.backdrop\.url"/)
assert.match(OnroadLayoutPage.template, /:art="layers\.art"/)
{
  const layers = (art, backdrop, artCache = new Map(), screens = new Map(), profile = "large") =>
    OnroadLayoutPage.computed.layers.call({ projection: false, state: { profile, art, backdrop },
      artFeed: { artCache }, backdropFeed: { artCache: screens } })
  const art = { url: "blob:art-engaged", sprites: { sprites: { a: 1 } }, scene: "engaged", profile: "large", status: "ready" }
  const backdrop = { url: "blob:screen-pending", scene: "slc_pending", profile: "large", status: "ready" }
  const matched = { ...backdrop, scene: "engaged" }
  assert.deepEqual(layers(art, matched), { art, backdrop: matched }, "a matched pair is shown as is")
  const sheets = new Map([["large\nslc_pending", { url: "blob:art-pending", sprites: { sprites: { b: 2 } }, scene: "slc_pending" }]])
  const fromSheet = layers(art, backdrop, sheets)
  assert.deepEqual([fromSheet.art.url, fromSheet.art.scene, fromSheet.backdrop.url], ["blob:art-pending", "slc_pending", "blob:screen-pending"])
  const screens = new Map([["large\nengaged", { url: "blob:screen-engaged", scene: "engaged" }]])
  const fromScreen = layers(art, backdrop, new Map(), screens)
  assert.deepEqual([fromScreen.art.url, fromScreen.backdrop.url, fromScreen.backdrop.scene], ["blob:art-engaged", "blob:screen-engaged", "engaged"])
  const neither = layers(art, backdrop)
  assert.equal(neither.art.url, null, "never draw one scene's widgets over another scene's screen")
  assert.equal(neither.art.sprites, null)
  const otherProfile = { ...backdrop, profile: "compact" }
  assert.deepEqual(layers(art, otherProfile), { art, backdrop: otherProfile }, "a screen from another layout is not paired")
  assert.deepEqual(layers({ ...art, url: null }, backdrop).backdrop, backdrop)
}
assert.doesNotMatch(editorSource, /devicePreviewOpen|gx-layout__device|selectPreview/)
assert.doesNotMatch(OnroadLayoutPage.template, /devicePreviewOpen|gx-layout__device|selectPreview/)
const loadedCatalog = await loadCatalog({ fetcher: async (url) => ({ ok: true,
  json: async () => url.endsWith("catalog.json") ? catalog : { schemaVersion: 1, monitor: "local" },
}) })
assert.ok(loadedCatalog.tools.some(tool => tool.path === "/theme_maker"))
assert.equal(catalog.tools.find((tool) => tool.path === "/theme_maker")?.availability, "local-only")
console.log("Colors and layout: stable editor, device backdrop, placement, drag/cancel, resets, save races, errors, auth and Visual navigation passed")

const railEditor = editor().vm
railEditor.selectProfile("compact")
const stackId = "following_distance"
const stackKeys = ["model_confidence", "conditional_mode", stackId]
assert.deepEqual(railEditor.widgets.filter(w => stackKeys.includes(w.id)).map(w => w.label), ["Widget Stack"])
assert.deepEqual(railEditor.layout[stackId], {x: 467, y: 15, enabled: true})
railEditor.changePosition(stackId, 260, 90)
assert.deepEqual(stackKeys.map(id => railEditor.state.draft.layouts.compact[id].y), [30, 95, 160])
assert(stackKeys.every(id => railEditor.state.draft.layouts.compact[id].x === 260))
assert(validDocument(railEditor.state.draft, railEditor.state.data.metadata))
railEditor.remove(stackId)
assert(stackKeys.every(id => !railEditor.state.draft.layouts.compact[id].enabled))
assert.deepEqual(railEditor.inactiveWidgets.filter(w => stackKeys.includes(w.id)).map(w => w.id), [stackId])
railEditor.add(stackId)
assert(stackKeys.every(id => railEditor.state.draft.layouts.compact[id].enabled))
railEditor.undo()
assert.equal(railEditor.layout[stackId].enabled, false)
railEditor.resetToStock()
assert.deepEqual(railEditor.layout.conditional_mode, { x: 476, y: 80, enabled: true })
const bigEditor = editor().vm
const bigStack = widget("Following distance", stackId, 150, 200, 88, 804)
bigEditor.state.data.metadata.profiles.large.widgets[stackId] = bigStack
bigEditor.state.draft.layouts.large[stackId] = copy(bigStack.default)
assert.deepEqual(bigEditor.layout[stackId], {x: 63, y: 525, enabled: true})
bigEditor.changePosition(stackId, 340, 300)
assert.deepEqual(bigEditor.state.draft.layouts.large[stackId], {x: 365, y: 579, enabled: true})
assert(validDocument(bigEditor.state.draft, bigEditor.state.data.metadata))
bigEditor.remove(stackId)
assert.equal(bigEditor.layout[stackId].enabled, false)
bigEditor.add(stackId)
assert.deepEqual(bigEditor.layout[stackId], {x: 340, y: 300, enabled: true})
const badRail = snapshot()
badRail.metadata.profiles.compact.widgets.model_confidence.bounds.width = 900
assert.equal(validSnapshot(badRail), false)
assert.deepEqual(clampPlacement(data.metadata.profiles.compact, "conditional_mode", 260, 101), { x: 260, y: 101 })

const scoped = editor().vm
const legacyPalette = copy(scoped.state.draft.palette)
scoped.selectProfile('compact')
scoped.state.selected = 'conditional_mode'
assert.deepEqual(scoped.colorFields.map(({ id }) => id), ['cardFill', 'cardBorder'])
scoped.colorRgb('cardFill', { target: { value: '#224466' } })
assert.equal(scoped.selectedColors.cardFill, '#224466A6') // Picking a color reveals a transparent frame.
assert.deepEqual(copy(scoped.state.draft.palette), legacyPalette)
assert.equal(widgetPalette(scoped.state.draft, scoped.state.data.metadata, 'compact', 'model_confidence').cardFill, '#00000000')
scoped.state.selected = 'following_distance'
scoped.color('text', '#FEDCBAFF')
assert.equal(scoped.selectedColors.text, '#FEDCBAFF')
scoped.undo()
assert.equal(scoped.selectedColors.text, '#FFFFFFFF')
assert.equal(scoped.state.draft.widgetColors.compact.conditional_mode.cardFill, '#224466A6')
scoped.redo()
scoped.resetColors()
assert.equal(scoped.selectedColors.text, '#FFFFFFFF')
assert.equal(scoped.state.draft.widgetColors.compact.conditional_mode.cardFill, '#224466A6')
scoped.selectProfile('large')
scoped.state.selected = 'driver_monitor'
assert.equal(scoped.selectedColors.cardFill, '#00000000')
scoped.color('cardFill', '#11223344')
assert.equal(scoped.state.draft.widgetColors.compact.conditional_mode.cardFill, '#224466A6')
scoped.state.selected = 'torque_bar'
assert.equal(scoped.colorFields.length, 0)
const beforeUnsupported = copy(scoped.state.draft)
scoped.color('text', '#11223344')
assert.deepEqual(copy(scoped.state.draft), beforeUnsupported)
assert.equal(validDocument(scoped.state.draft, scoped.state.data.metadata), true)
for (const mutate of [
  doc => { doc.widgetColors.large.current_speed = { cardFill: '#FFFFFFFF' } },
  doc => { doc.widgetColors.compact.speed_limit = { text: '#FFFFFFFF' } },
  doc => { doc.widgetColors.large.unknown = {} },
  doc => { doc.widgetColors.compact = [] },
  doc => { doc.widgetColors.compact.driver_monitor = { cardFill: true } },
]) {
  const invalid = copy(scoped.state.draft); mutate(invalid)
  assert.equal(validDocument(invalid, scoped.state.data.metadata), false)
}
const migrated = editor().vm
migrated.state.draft.palette.text = '#FF0000FF'
migrated.state.selected = 'current_speed'
assert.equal(migrated.selectedColors.text, '#FF0000FF')
migrated.resetColors()
assert.equal(migrated.selectedColors.text, '#FFFFFFFF')
assert.equal(widgetPalette(migrated.state.draft, migrated.state.data.metadata, 'large', 'cruise_limits').text, '#FF0000FF')
console.log('Widget colors: real fields, visible picks, profile/widget isolation, undo/reset, legacy inheritance and invalid fields passed')
const savedSelection = editor()
savedSelection.vm.selectProfile('compact')
savedSelection.vm.state.selected = 'driver_monitor'
savedSelection.vm.color('cardFill', '#12345680')
const savedData = snapshot()
savedData.document = copy(savedSelection.vm.state.draft)
savedSelection.publish({ status: 'ready', data: savedData, draft: copy(savedData.document) })
assert.equal(savedSelection.vm.state.selected, 'driver_monitor')
assert.equal(savedSelection.vm.selectedColors.cardFill, '#12345680')

const roadEditor = editor().vm
roadEditor.roadRgb('path', { target: { value: '#FF1122' } })
assert.equal(roadEditor.roadMode, 'color')
assert.equal(roadEditor.roadColors.path, '#FF1122FF')
roadEditor.roadAlpha('path', { target: { value: '128' } })
assert.equal(roadEditor.roadGradient[0].alpha, 128 / 255)
assert.equal(roadEditor.roadLabel('pathEdge'), 'Path border')
roadEditor.selectProfile('compact')
assert.equal(roadEditor.roadMode, 'acceleration')
assert.equal(roadEditor.roadLabel('pathEdge'), 'Closest lane markings')
roadEditor.setRoadMode('rainbow')
assert.equal(roadEditor.roadGradient.length, 12)
roadEditor.undo()
assert.equal(roadEditor.roadMode, 'acceleration')
roadEditor.redo()
assert.equal(roadEditor.roadMode, 'rainbow')
roadEditor.resetRoad()
assert.deepEqual(copy(roadEditor.state.draft.roadColors.compact), {})
assert.equal(roadEditor.state.draft.roadColors.large.path, '#FF112280')
roadEditor.roadColor('pathEdge', '#AABBCCFF')
assert.equal(validDocument(roadEditor.state.draft, roadEditor.state.data.metadata), true)
for (const mutate of [
  doc => { doc.roadColors.large.pathMode = 'garbage' },
  doc => { doc.roadColors.compact.path = 1 },
  doc => { doc.roadColors.large = [] },
  doc => { doc.roadColors.compact.fake = '#123456FF' },
]) {
  const invalid = copy(roadEditor.state.draft); mutate(invalid)
  assert.equal(validDocument(invalid, roadEditor.state.data.metadata), false)
}
roadEditor.resetToStock()
assert.deepEqual(copy(roadEditor.state.draft.roadColors), { large: {}, compact: {} })
console.log('Road colors: original defaults, custom/rainbow modes, alpha, profile separation, undo/reset and validation passed')

// Moving the sign keeps the whole draft and the layer order.
const overlap = editor().vm
const bigBefore = copy(overlap.state.draft.layouts.large)
overlap.selectProfile('compact')
overlap.changePosition('speed_limit', 330, 108)
assert.equal(overlap.layout.speed_limit.y, 108)
assert.equal(validDocument(overlap.state.draft, overlap.state.data.metadata), true)
assert.deepEqual(copy(overlap.state.draft.layouts.large), bigBefore)
const originalOrder = overlap.renderWidgets.map(widget => widget.id)
overlap.state.selected = 'speed_limit'
assert.deepEqual(overlap.renderWidgets.map(widget => widget.id), originalOrder)

// A header that would leave the screen moves below the widget.
overlap.changePosition('speed_limit', 330, 0)
assert.equal(overlap.layout.speed_limit.y, 0)
assert.equal(validDocument(overlap.state.draft, overlap.state.data.metadata), true)
assert.equal(overlap.renderWidgets.find(widget => widget.id === "speed_limit").visualHeaderY, 140)
assert.equal(overlap.renderWidgets.find(widget => widget.id === "speed_limit").visualInsetTop, 0)
assert.equal(overlap.renderWidgets.find(widget => widget.id === "speed_limit").visualInsetBottom, 32)

const synchronizedDrag = editor()
const syncVm = synchronizedDrag.vm
const dragDraft = syncVm.state.draft
syncVm.startDrag("current_speed", synchronizedDrag.event(500, 150))
syncVm.moveDrag(synchronizedDrag.event(600, 200))
const remote = snapshot()
remote.revision = "f".repeat(64)
synchronizedDrag.publish({ status: "ready", data: remote, draft: copy(remote.document) })
assert.equal(syncVm.state.draft, dragDraft)
assert.equal(syncVm.state.drag.id, "current_speed")
assert.equal(synchronizedDrag.captures.has(1), true)
syncVm.endDrag(synchronizedDrag.event(600, 200))
await Promise.resolve()
assert.equal(syncVm.state.draft, dragDraft)
assert.equal(syncVm.state.needsReload, true)
assert.equal(syncVm.state.history.undo.length, 1)

// Persisted documents hold both layouts; connected hardware exposes its supported target only.
const compactHardware = editor().vm
compactHardware.state.data.supportedProfiles = ['compact']
compactHardware.state.profile = 'compact'
compactHardware.selectProfile('large')
assert.equal(compactHardware.state.profile, 'compact')
const largeHardware = editor().vm
largeHardware.state.data.supportedProfiles = ['large']
largeHardware.selectProfile('compact')
assert.equal(largeHardware.state.profile, 'large')

// Layer movement changes only stacking, supports undo/reset, and rejects corrupt orders.
const layers = editor().vm
const positionsBefore = copy(layers.state.draft.layouts)
const initialLayers = layers.layerWidgets.map(widget => widget.id)
layers.reorderLayer(initialLayers.at(-1), initialLayers[0])
assert.equal(layers.layerWidgets[0].id, initialLayers.at(-1))
assert.equal(layers.renderWidgets.at(-1).id, initialLayers.at(-1))
assert.deepEqual(layers.state.draft.layouts, positionsBefore)
assert.equal(validDocument(layers.state.draft, layers.state.data.metadata), true)
const savedLayers = copy(layers.state.draft.widgetOrder)
layers.undo()
assert.equal(layers.state.draft.widgetOrder, undefined)
layers.redo()
assert.deepEqual(layers.state.draft.widgetOrder, savedLayers)
layers.selectProfile('compact')
layers.reorderLayer('max_speed', 'torque_bar')
assert.deepEqual(layers.state.draft.widgetOrder.large, savedLayers.large)
layers.resetLayout()
assert.deepEqual(layers.state.draft.widgetOrder, savedLayers)
for (const order of [[], ['unknown'], [...savedLayers.large, savedLayers.large[0]], savedLayers.large.map(() => savedLayers.large[0])]) {
  const invalid = copy(layers.state.draft)
  invalid.widgetOrder.large = order
  assert.equal(validDocument(invalid, layers.state.data.metadata), false)
}
layers.selectProfile('large')
layers.resetLayout()
assert.equal(layers.state.draft.widgetOrder, undefined)
console.log('Widget layer order: movement, selection, profile isolation, validation, undo and reset passed')


// Display preferences travel beside the layout and join the draft.
const displayRows = [
  { key: "DeveloperSidebar", label: "Developer Sidebar", group: "Big layout", choices: ["Off", "On"], available: true, reason: "", requires: "" },
  { key: "ShowBrakeStatus", label: "Wheel brake and acceleration colors", group: "widget", choices: ["Off", "On"], available: true, reason: "", requires: "" },
  { key: "HideLeadMarker", label: "Lead Indicator", group: "Lead car", choices: ["Off", "On"], available: true, reason: "", requires: "" },
  { key: "LeadInfo", label: "Lead Info", group: "Lead car", choices: ["Off", "Distance", "Speed", "Relative speed"], available: true, reason: "", requires: "HideLeadMarker" },
  { key: "SignalMetrics", label: "C4 turn signal animation", group: "Alerts and borders", choices: ["Off", "On"], available: true, reason: "", requires: "" },
]
const withDisplayData = () => ({ ...snapshot(), display: { rows: copy(displayRows),
  values: { DeveloperSidebar: "On", ShowBrakeStatus: "Off", HideLeadMarker: "Off", LeadInfo: "Off", SignalMetrics: "Off" },
  defaults: { DeveloperSidebar: "Off", ShowBrakeStatus: "Off", HideLeadMarker: "Off", LeadInfo: "Off", SignalMetrics: "Off" } } })
const fordData = withDisplayData()
fordData.display.rows.push({ ...displayRows[1], key: "WheelBrakeLights", label: "Light wheel with brake lights" })
fordData.display.values.WheelBrakeLights = fordData.display.defaults.WheelBrakeLights = "Off"
const fordEditor = editor().vm
fordEditor.state.data = withDisplay(fordData)
fordEditor.state.draft = copy(fordEditor.state.data.document)
fordEditor.setDisplay("ShowBrakeStatus", "On")
fordEditor.setDisplay("WheelBrakeLights", "On")
assert.equal(fordEditor.displayValue("ShowBrakeStatus"), "Off")
assert.equal(fordEditor.displayValue("WheelBrakeLights"), "On")
fordEditor.setDisplay("ShowBrakeStatus", "On")
assert.equal(fordEditor.displayValue("WheelBrakeLights"), "Off")

const merged = withDisplay(withDisplayData())
assert.equal(validSnapshot(merged), true)
assert.deepEqual(merged.document.display, { ...merged.defaults.display, DeveloperSidebar: "On" })
assert.equal(previewDocument(snapshot().document).developerSidebar, false)
assert.equal(merged.display.length, 5)
assert.deepEqual(layoutDocument(merged.document), snapshot().document)
assert.equal(validDocument({ ...merged.document, display: { SignalMetrics: true } }, merged.metadata), false)
assert.equal(validDocument({ ...merged.document, showMaxSpeed: "no" }, merged.metadata), false)

const display = editor()
display.vm.state.data = merged; display.vm.state.draft = copy(merged.document)
assert.deepEqual(display.vm.displayGroups.map(group => [group.name, group.rows.map(row => row.key)]),
  [["Big layout", ["DeveloperSidebar"]], ["Alerts and borders", ["SignalMetrics"]]])
display.vm.setDisplay("DeveloperSidebar", "Off")
assert.equal(display.vm.displaySettingRow(display.vm.displayRow("DeveloperSidebar")).value, "Off")
assert.equal(display.vm.dirty, true)
assert.equal(previewDocument(display.vm.state.draft).developerSidebar, false)
assert.equal(display.backdropCalls.at(-1)[1].developerSidebar, false, "the draft choice reaches the native backdrop")
assert.deepEqual(layoutDocument(display.vm.state.draft), snapshot().document, "preview changes never rewrite widget positions")
assert.equal(display.vm.roadBounds.width, 2100)
assert.equal(display.vm.previewX("steering_wheel"), 1888)
assert.equal(display.vm.previewX("current_speed"), 640)
assert.equal(display.vm.previewX("cruise_limits"), 88)
assert.ok(display.vm.previewSnapTargets("steering_wheel").some(target =>
  target.axis === "x" && target.label === "Current speed" && target.line === "center" && target.value === 630))
const wheelPoint = x => ({ ...display.event(100 + x / 2, 150), pointerType: "mouse", altKey: true })
display.vm.startDrag("steering_wheel", wheelPoint(1900))
display.vm.moveDrag(wheelPoint(1920))
assert.equal(display.vm.layout.steering_wheel.x, 1608, "dragging saves the movement without adding the runtime anchor offset")
display.vm.endDrag(wheelPoint(1920))
display.vm.undo()
const wide = editor()
wide.vm.state.data = merged; wide.vm.state.draft = copy(merged.document)
wide.vm.setDisplay("DeveloperSidebar", "Off")
// With the sidebar hidden every widget reaches the whole screen; with it showing, only the road beside it.
wide.vm.changePosition("cruise_limits", 5000, 100)
assert.equal(wide.vm.layout.cruise_limits.x, 2130 - 480)
assert.equal(wide.vm.previewX("cruise_limits"), 2130 - 480)
wide.vm.changePosition("steering_wheel", -999, 75)
assert.equal(wide.vm.layout.steering_wheel.x, -270)
assert.equal(wide.vm.previewX("steering_wheel"), 30, "a right-anchored widget reaches the left edge")
assert.equal(validDocument(wide.vm.state.draft, wide.vm.state.data.metadata), true)
wide.vm.setDisplay("DeveloperSidebar", "On")
assert.equal(wide.vm.limitProfile.widgets.steering_wheel.bounds, undefined)
assert.equal(wide.vm.previewX("cruise_limits"), 1830 - 480, "a position from the wider screen is shown inside the road")
assert.equal(wide.vm.previewX("steering_wheel"), 30)
wide.vm.changePosition("cruise_limits", 5000, 100)
assert.equal(wide.vm.layout.cruise_limits.x, 1830 - 480)
assert.equal(display.vm.previewX("steering_wheel"), 1888)
display.vm.undo()
assert.equal(display.vm.displayValue("DeveloperSidebar"), "On")
assert.equal(display.vm.roadBounds.width, 1800)
assert.equal(display.vm.previewX("steering_wheel"), 1588)
assert.equal(previewDocument(display.vm.state.draft).developerSidebar, true)
for (const sidebar of ["Off", "On"]) {
  const allWidgets = editor().vm
  allWidgets.state.data = copy(merged); allWidgets.state.draft = copy(merged.document)
  for (const id of ["pip_left", "pip_right"]) {
    allWidgets.profile.widgets[id] = { ...widget(id, "pip_camera", 600, 600, 54, 426), layer: "underlay", colors: {},
      expandable: true, bounds: { x: 30, y: 30, width: 2100, height: 1020 } }
    allWidgets.layout[id] = { x: 54, y: 426, enabled: true }
  }
  allWidgets.setDisplay("DeveloperSidebar", sidebar)
  for (const [id, widget] of Object.entries(allWidgets.profile.widgets)) {
    const [width, height] = documentHelpers.widgetSize(widget, allWidgets.layout[id])
    for (const [x, y] of [[-9999, -9999], [-9999, 9999], [9999, -9999], [9999, 9999]]) {
      allWidgets.changePosition(id, x, y)
      assert.equal(allWidgets.previewX(id), x < 0 ? 30 : (sidebar === "Off" ? 2130 : 1830) - width, id)
      assert.equal(allWidgets.layout[id].y, y < 0 ? 30 : 1050 - height, id)
      assert.equal(validDocument(allWidgets.state.draft, allWidgets.state.data.metadata), true, id)
    }
  }
}

const shiftedTray = editor(), shifted = shiftedTray.vm
shifted.state.data = { ...merged, supportedProfiles: ["large", "compact"] }; shifted.state.draft = copy(merged.document)
shifted.setDisplay("DeveloperSidebar", "Off")
shifted.layout.steering_wheel.enabled = false
const trayPoint = x => ({ ...shiftedTray.event(100 + x / 2, 200), pointerType: "mouse", altKey: true })
shifted.startDrag("steering_wheel", trayPoint(1900), true)
shifted.moveDrag(trayPoint(1940))
assert.equal(shifted.previewX("steering_wheel") + 96, 1940, "a tray drop stays centered under the pointer")
shifted.endDrag(trayPoint(1940))
shifted.selectProfile("compact")
assert.equal(shifted.expandedRoad, false)
assert.equal(shifted.roadBounds.width, 476)
const leadInfo = display.vm.displayRow("LeadInfo")
assert.equal(display.vm.displaySettingRow(leadInfo).reason, "Turn on Lead Indicator first")
display.vm.setDisplay("LeadInfo", "Distance")
assert.equal(display.vm.displayValue("LeadInfo"), "Off", "blocked until the draft shows the Lead indicator")
display.vm.setDisplay("HideLeadMarker", "On")
display.vm.setDisplay("LeadInfo", "Distance")
assert.equal(display.vm.displayValue("LeadInfo"), "Distance")
assert.equal(display.vm.dirty, true)
display.vm.undo(); display.vm.undo()
assert.equal(display.vm.dirty, false)
display.vm.openLeadEditor()
assert.equal(display.vm.state.inspectorPanel, "lead")
assert.equal(display.vm.leadRows.length, 2)
display.vm.setDisplay("HideLeadMarker", "On")
display.vm.setDisplay("LeadInfo", "Relative speed")
assert.equal(display.vm.leadPreviewLabel, "+4 mph")
display.vm.roadColor("leadMarker", "#22CCFFFF")
assert.equal(display.vm.leadColor, "#22CCFFFF")
assert.equal(validDocument(display.vm.state.draft, display.vm.state.data.metadata), true)
display.vm.resetRoad()
assert.equal(display.vm.leadColor, "#22CCFFFF")
display.vm.state.data.supportedProfiles = ["large", "compact"]
display.vm.selectProfile("compact")
assert.equal(display.vm.leadColor, "#FFFFFFFF")
display.vm.selectProfile("large")
display.vm.resetLeadColor()
assert.equal(display.vm.leadColor, "#FFFFFFFF")
display.vm.undo()
assert.equal(display.vm.leadColor, "#22CCFFFF")
display.vm.resetToStock()
display.vm.state.selected = "current_speed"
display.vm.setSpeedDisplay("speed")
assert.equal(display.vm.state.draft.showMaxSpeed, false)
assert.equal(display.vm.speedDisplay, "speed")
assert.equal(validDocument(display.vm.state.draft, display.vm.state.data.metadata), true)
display.vm.setSpeedDisplay("max")
assert.deepEqual([display.vm.state.draft.showMaxSpeed, display.vm.state.draft.hideCurrentSpeed, display.vm.speedDisplay], [true, true, "max"])
display.vm.setSpeedDisplay("hidden")
assert.equal(display.vm.speedDisplay, "max")
display.vm.state.draft.showMaxSpeed = false
assert.equal(display.vm.speedDisplay, "max")
display.vm.resetToStock()
assert.deepEqual(display.vm.state.draft, merged.defaults)
assert.match(OnroadLayoutPage.template, /state\.inspectorPanel = 'display'">Options<\/button>/)
assert.doesNotMatch(OnroadLayoutPage.template, /Follow Appearance Settings/)
assert.equal(OnroadLayoutPage.setup({ mode: "local", unauthorized() {}, initialPanel: "display" }).state.inspectorPanel, "display")
assert.equal(OnroadLayoutPage.setup({ mode: "local", unauthorized() {}, initialPanel: "display", projection: true }).state.inspectorPanel, "widgets")

// Target switches must not be swallowed while a layout loads or a drag flag lingers.
const switching = editor()
switching.vm.state.status = "loading"
let proceeded = 0
switching.vm.requestLeave(() => { proceeded++ })
assert.equal(proceeded, 1)
switching.vm.state.status = "ready"
switching.vm.state.layerDrag = { id: "current_speed", pointerId: 9, rows: [], before: copy(switching.vm.state.draft) }
switching.vm.requestLeave(() => { proceeded++ })
assert.equal(switching.vm.state.layerDrag, null, "a stray layer drag is cancelled")
assert.equal(proceeded, 2)
switching.vm.state.status = "saving"
switching.vm.requestLeave(() => { proceeded++ })
assert.equal(proceeded, 2, "an in-flight save finishes first")
assert.match(OnroadLayoutPage.template, /<section class="gx-settings gx-layout" aria-label="Colors and layout" :aria-busy/)
assert.match(OnroadLayoutPage.template, /<div class="gx-layout__workspace" :inert="busy">/)

// An explicit reload replaces a background poll instead of being dropped.
const reloading = feedFixture()
reloading.feed.start(); await reloading.reply(0, withDisplayData())
assert.equal(reloading.feed.data.document.display.SignalMetrics, "Off")
reloading.feed.load(true)
assert.equal(reloading.requests.length, 2)
reloading.feed.load(true)
assert.equal(reloading.requests.length, 2, "polls never stack")
reloading.feed.load()
assert.equal(reloading.requests.length, 3)
assert.equal(reloading.updates.at(-1).status, "loading")
await reloading.reply(2, withDisplayData())
assert.equal(reloading.updates.at(-1).notice, "Reloaded the saved layout.")
assert.ok(reloading.updates.at(-1).draft)
const settled = reloading.updates.length
await reloading.reply(1, withDisplayData())
assert.equal(reloading.updates.length, settled, "the replaced poll is ignored")
const failedSave = feedFixture()
failedSave.feed.start(); await failedSave.reply(0, withDisplayData())
failedSave.feed.save(failedSave.feed.data.document)
await failedSave.reply(1, { ...withDisplayData(), failed: ["Lead Info"] })
assert.match(failedSave.updates.at(-1).notice, /did not change: Lead Info/)
console.log('Display options, target switching and reload during polling passed')

// A closed developer sidebar makes the torque arc taller than its narrow-road box.
{
  const sample = snapshot(), profile = sample.metadata.profiles.large
  profile.widgets.cruise_limits.height = 194
  profile.widgets.cruise_limits.confirmation = { x: 172, y: -12, width: 388 * Math.hypot(2160,1080) / 1800, height: 168 * Math.hypot(2160,1080) / 1800 }
  profile.widgets.torque_bar.confirmationObstacle = { x: 0, y: -48, width: 1250, height: 289 }
  assert.equal(documentHelpers.overlapsReserved(profile, 'cruise_limits', 88, 535, sample.document.layouts.large), true)
  delete profile.widgets.torque_bar.confirmationObstacle
  assert.equal(documentHelpers.overlapsReserved(profile, 'cruise_limits', 88, 535, sample.document.layouts.large), false)
  profile.widgets.cruise_limits.height = 252
  assert.equal(documentHelpers.overlapsReserved(profile, 'cruise_limits', 88, 520, sample.document.layouts.large), true)
}


// Ford-only catalog visibility keeps the saved placement available after switching cars.
const fog = snapshot()
for (const [profile, x, y, width, height] of [["large", 165, 294, 112, 70], ["compact", 220, 12, 45, 28]]) {
  const definition = { ...widget("Rear fog indicator", "rear_fog", width, height, x, y), colors: {}, hidden: false }
  fog.metadata.profiles[profile].widgets.rear_fog = definition
  fog.document.layouts[profile].rear_fog = { ...definition.default }
}
fog.defaults = copy(fog.document)
assert.equal(validSnapshot(fog), true)
const context = { profile: fog.metadata.profiles.compact, layout: fog.document.layouts.compact }
assert.ok(OnroadLayoutPage.computed.widgets.call(context).some(widget => widget.id === "rear_fog"))
context.profile.widgets.rear_fog.hidden = true
assert.ok(!OnroadLayoutPage.computed.widgets.call(context).some(widget => widget.id === "rear_fog"))
assert.equal(context.layout.rear_fog.enabled, true)
assert.equal(validSnapshot(fog), true)
context.profile.widgets.rear_fog.hidden = "yes"
assert.equal(validSnapshot(fog), false)
context.profile.widgets.rear_fog.hidden = false
context.profile.widgets.max_speed.hidden = true
assert.equal(validSnapshot(fog), false)
console.log("Ford rear fog: make visibility, saved placement and strict metadata passed")

// Reserve the taller notice while keeping the opened buttons at their existing size.
{
  const sample = snapshot(), profile = sample.metadata.profiles.compact
  profile.widgets.max_speed.width = 146
  profile.widgets.speed_limit = { ...profile.widgets.speed_limit, width: 128, height: 144,
    confirmation: { x: -172, y: -8, width: 328, height: 159 } }
  sample.document.layouts.compact.speed_limit = { x: 320, y: 16, enabled: true }
  assert.equal(documentHelpers.overlapsReserved(profile, 'speed_limit', 320, 16, sample.document.layouts.compact), false)
  assert.equal(validDocument(sample.document, sample.metadata), true)
  assert.equal(documentHelpers.overlapsReserved(profile, 'speed_limit', 320, 20, sample.document.layouts.compact), true)
  assert.equal(documentHelpers.overlapsReserved(profile, 'speed_limit', 320, 24, sample.document.layouts.compact), true)
  assert.equal(documentHelpers.overlapsReserved(profile, 'speed_limit', 317, 16, sample.document.layouts.compact), true)
  assert.equal(clampPlacement(profile, 'speed_limit', 330, 16, sample.document.layouts.compact).x, 320)
}

// The device writes version 17 with full-panel C4 side cameras.
{
  const sample = snapshot()
  assert.equal(validDocument(sample.document, sample.metadata), true)
  sample.document.version = 16
  assert.equal(validDocument(sample.document, sample.metadata), false)
}

const speedAdjustment = snapshot()
speedAdjustment.document.speedDisplayOffset = -1.7
assert.ok(validDocument(speedAdjustment.document, speedAdjustment.metadata))
assert.equal(layoutDocument({ ...speedAdjustment.document, display: {} }).speedDisplayOffset, -1.7)
for (const invalidOffset of [true, null, "1", NaN, Infinity, -5.1, 5.1]) {
  const document = { ...speedAdjustment.document, speedDisplayOffset: invalidOffset }
  assert.equal(validDocument(document, speedAdjustment.metadata), false)
}
assert.ok(SETTINGS_SECTIONS.find(section => section.id === "device").pages.includes("developer"))


// C4 has one locked camera widget covering the road panel.
{
  const sample = snapshot()
  const profile = sample.metadata.profiles.compact
  for (const side of ["left"]) {
    const id = `pip_${side}`
    profile.widgets[id] = widget("Adj Spot Camera", "pip_camera", 536, 240, 0, 0)
    profile.widgets[id].bounds = { x: 0, y: 0, width: 536, height: 240 }
    sample.document.layouts.compact[id] = { x: 0, y: 0, enabled: side === "left" }
    assert.deepEqual(clampPlacement(profile, id, 300, 100, sample.document.layouts.compact), { x: 0, y: 0 })
    assert.deepEqual(documentHelpers.widgetSize(profile.widgets[id], sample.document.layouts.compact[id]), [536, 240])
  }
  assert.equal(validDocument(sample.document, sample.metadata), true)
  const vm = editor().vm
  vm.state.data = sample; vm.state.draft = copy(sample.document); vm.state.profile = "compact"
  assert.deepEqual(vm.cameraIds, ["pip_left"])
  assert.deepEqual(vm.lockedCameraIds, ["pip_left"])
  const original = copy(vm.state.draft)
  assert.equal(vm.previewHidden("pip_left"), true)
  assert.equal(vm.renderWidgets.some(widget => widget.id === "pip_left"), false)
  vm.togglePreviewVisibility("pip_left")
  assert.equal(vm.previewHidden("pip_left"), false)
  assert.equal(vm.renderWidgets.some(widget => widget.id === "pip_left"), true)
  assert.deepEqual(vm.state.draft, original)
  assert.equal(vm.dirty, false)
}


// The actual Vue preview uses the same device-specific silhouettes as onroad.
{
  const render = compile(LayoutWidgetPreview.template, { decodeEntities: value => value.replaceAll("&amp;", "&") })
  const nodes = vnode => [vnode, ...(Array.isArray(vnode.children) ? vnode.children.flatMap(nodes) : [])]
  for (const [profile, width, height, shape] of [["large", 600, 600, "circle"], ["compact", 476, 240, "rect"]]) {
    const tree = render({ widget: widget("Adj Spot Camera", "pip_camera", width, height, 0, 0),
      palette: {}, sprite: null, native: false, profile }, [])
    const camera = nodes(tree).find(node => node.type === shape)
    assert.ok(camera, `${profile} renders a ${shape}`)
    assert.equal(nodes(tree).some(node => node.type === (shape === "rect" ? "circle" : "rect")), false)
    if (shape === "rect") assert.deepEqual([camera.props.width, camera.props.height, camera.props.rx], [476, 240, 52.8])
  }
}

// Horizon's speed cluster and sign use their visible positions even when a wide-screen sign is clamped.
{
  const { vm, event } = editor()
  const meta = vm.state.data.metadata.profiles.large.widgets
  Object.assign(meta.current_speed, { width: 580, height: 220 })
  Object.assign(meta.cruise_limits, { width: 240, height: 252, scale: { min: 50, max: 150, default: 100 } })
  const cluster = vm.layout.current_speed, sign = vm.layout.cruise_limits
  Object.assign(cluster, { x: 88, y: 85 })
  Object.assign(sign, { x: 1868, y: 60, scale: 100 })
  vm.state.snapEnabled = false
  const point = (x, y) => ({ ...event(100 + x / 2, 100 + y / 2), pointerType: "mouse" })
  assert.equal(vm.previewX("cruise_limits"), 1590)
  vm.startDrag("cruise_limits", point(1630, 80))
  vm.moveDrag(point(1610, 80))
  assert.equal(sign.x, 1570, "First movement tracks the rendered sign, including the sidebar clamp")
  vm.moveDrag(point(490, 80))
  assert.equal(sign.x, 1570, "An overlapping drop keeps the last valid placement")
  vm.moveDrag(point(720, 80))
  vm.endDrag(point(720, 80))
  assert.equal(sign.x, 680, "The sign sits directly beside the speed cluster at the upper left")
  assert.deepEqual({ ...cluster }, { x: 88, y: 85, enabled: true })
  vm.changePosition("current_speed", 100, 400)
  assert.equal(cluster.y, 400)
  assert.equal(sign.x, 680)
}

{
  const { vm } = editor(), saved = copy(vm.state.draft)
  const source = copy(saved), [first] = Object.keys(source.layouts.large)
  source.layouts.large[first].enabled = !source.layouts.large[first].enabled
  const chosen = async (screen, document) => { const text = await encodeLayoutBackup(screen, document); return { target: { value: "x", files: [{ size: text.length, text: async () => text }] } } }
  const good = await chosen("large", exportLayout(source, "large", vm.state.data.metadata))
  await vm.importLayoutFile(good)
  assert.equal(good.target.value, "")
  assert.equal(vm.state.fileError, "")
  assert.equal(vm.state.draft.layouts.large[first].enabled, source.layouts.large[first].enabled)
  assert.deepEqual(vm.state.draft.layouts.compact, saved.layouts.compact)
  assert.match(vm.state.notice, /imported into your draft/)
  assert.equal(vm.canUndo, true)
  vm.undo()
  assert.deepEqual(vm.state.draft, saved)
  assert.equal(vm.state.fileWarning, "")
  await vm.importLayoutFile(await chosen("compact", exportLayout(source, "compact", vm.state.data.metadata)))
  assert.match(vm.state.fileError, /Small \(comma four\)/)
  const older = exportLayout(source, "large", vm.state.data.metadata)
  older.version = 3
  delete older.layouts.large[first]
  await vm.importLayoutFile(await chosen("large", older))
  assert.match(vm.state.fileWarning, /left off/)
  assert.equal(vm.state.draft.layouts.large[first].enabled, vm.state.data.metadata.profiles.large.widgets[first].required === true)
  vm.undo()
  assert.deepEqual(vm.state.draft, saved)
  vm.selectProfile("compact")
  assert.equal(vm.state.fileError, "")
  console.log("Theme maker layout import: draft, undo, wrong screen and error clearing passed")
}
assert.match(ONROAD_LAYOUT_TEMPLATE, /feedback="draft" v-if="selectedWidget\.collapseToggle"/, "Collapse when paused only changes the draft")

for (const profile of ["large", "compact"]) {
  const { vm } = editor()
  vm.state.profile = profile
  vm.setWidgetBarAutoHide(false)
  assert.equal(vm.state.draft.autoHideWidgetBar, false)
  vm.setWidgetBarAutoHide("On")
  assert.equal(vm.state.draft.autoHideWidgetBar, false)
  vm.setWidgetBarAutoHide(true)
  assert.equal(Object.hasOwn(vm.state.draft, "autoHideWidgetBar"), false)
}

{
  const layout = { nav_card: { x: 96, y: 16 }, signal_prompt: { x: 98, y: 98, size: 'small' }, clock: { x: 330, y: 3 } }
  const sizes = { full: [280, 140], medium: [280, 140], small: [220, 110] }
  const vm = {
    state: { selected: 'nav_card' }, layout, layers: null, previewHidden: () => false,
    layerWidgets: [{ id: 'clock', width: 118, height: 20 }, { id: 'signal_prompt', kind: 'signal_prompt', width: 280, height: 140, sizes },
      { id: 'nav_card', width: 368, height: 142 }]
  }
  const order = () => OnroadLayoutPage.computed.renderWidgets.call(vm).map(widget => widget.id)
  assert.deepEqual(order(), ['nav_card', 'signal_prompt', 'clock'], 'a placed prompt follows the layer list')
  layout.signal_prompt.size = 'full'
  assert.deepEqual(order(), ['signal_prompt', 'nav_card', 'clock'], 'the full-screen outline stays clear of other widgets')
}
