import assert from 'node:assert/strict'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { ControlsCategorySelector } from '../web/js/controls-category-selector.js'
import { CONTROL_CATEGORIES, SettingsPage } from '../web/js/settings.js'

let time = 0, sequence = 0, reduced = false
const frames = new Map()
globalThis.requestAnimationFrame = callback => { const id = ++sequence; frames.set(id, callback); return id }
globalThis.cancelAnimationFrame = id => frames.delete(id)
globalThis.matchMedia = () => ({ matches: reduced })
Object.defineProperty(performance, 'now', { value: () => time })
function advance(ms = 16) {
  time += ms
  const scheduled = [...frames.values()]
  frames.clear()
  for (const callback of scheduled) callback(time)
}
function settle() {
  let count = 0
  while (frames.size && count++ < 1000) advance()
  assert.ok(count < 1000, 'animation settles')
}
const changes = []
let focusCount = 0
// Pixel distances below use an 86px step; the wheel's own spacing is checked separately.
assert.equal(ControlsCategorySelector.data().stepSize, 124, 'labels with icons keep clear of their neighbours')
const picker = { ...ControlsCategorySelector.data(), stepSize: 86, categories: CONTROL_CATEGORIES, selected: 'driving',
  $emit(name, value) { assert.equal(name, 'select'); changes.push(value.id); this.selected = value.id },
  $nextTick(callback) { callback() }, $refs: { wheel: { querySelector: () => ({ focus() { focusCount++ } }) }, list: { focus() {}, querySelector() {} } },
}
for (const [name, method] of Object.entries(ControlsCategorySelector.methods)) picker[name] = method.bind(picker)
for (const [name, getter] of Object.entries(ControlsCategorySelector.computed)) Object.defineProperty(picker, name, { get: () => getter.call(picker) })
const pointer = (x, y, stamp, id = 1) => ({ isPrimary: true, pointerType: 'touch', pointerId: id, clientX: x, clientY: y, timeStamp: stamp,
  currentTarget: { setPointerCapture() {}, getBoundingClientRect: () => ({ left: 0, width: 300 }) } })
const item = slot => ({ slot, category: CONTROL_CATEGORIES[picker.wrap(slot)] })
const at = () => CONTROL_CATEGORIES[picker.centerIndex].id
const tap = (x, slip = 0) => { picker.pointerDown(pointer(x, 40, time)); if (slip) picker.pointerMove(pointer(x + slip, 40, time)); picker.pointerUp(pointer(x, 40, time)) }
const consumeClick = (detail = 1) => { let stopped = 0; picker.suppressPointerClick({ detail, preventDefault() { stopped++ }, stopPropagation() { stopped++ } }); return stopped }

// Touching the wheel must not change the spacing before any dragging occurs.
const beforeTouch = picker.itemStyle(1).transform
picker.pointerDown(pointer(150, 40, -20))
assert.equal(picker.itemStyle(1).transform, beforeTouch, 'pointer-down keeps category spacing stable')
picker.pointerUp(pointer(150, 40, -10))

// A slow, long drag follows the finger without a two-category cap or premature page updates.
picker.pointerDown(pointer(320, 40, 0))
picker.pointerMove(pointer(-110, 42, 1000))
assert.ok(Math.abs(picker.position - 5) < 0.01)
assert.equal(picker.selected, 'driving')
assert.deepEqual(picker.neighbors.map(entry => entry.slot), [1, 2, 3, 4, 5, 6, 7, 8, 9])
assert.equal(picker.neighbors.at(-1).category.id, CONTROL_CATEGORIES[9 % CONTROL_CATEGORIES.length].id, 'the wheel loops past its last category')
picker.pointerUp(pointer(-110, 42, 1200))
assert.equal(picker.mode, 'spring')
assert.equal(picker.selected, 'driving', 'the page is not changed while moving')
assert.equal(consumeClick(), 2, 'a drag cannot trigger a category tap')
settle()
assert.equal(picker.selected, 'navigation')
assert.equal(picker.position, 5)

// A fast flick coasts beyond the release point, then magnetically settles once.
const priorChanges = changes.length
picker.pointerDown(pointer(250, 40, 2000))
picker.pointerMove(pointer(164, 42, 2030))
picker.pointerUp(pointer(164, 42, 2040))
assert.equal(picker.mode, 'momentum')
const releasedAt = picker.position
advance(); advance(100)
assert.ok(picker.position > releasedAt)
assert.equal(changes.length, priorChanges, 'momentum does not repeatedly change the page')
consumeClick(); settle()
assert.ok(picker.position > releasedAt + 1)
assert.ok(picker.position < releasedAt + 4, 'a hard flick stays within a few categories')
assert.equal(changes.length, priorChanges + 1)
assert.equal(picker.position, Math.round(picker.position))
assert.equal(picker.selected, at())

// A keyboard or screen reader click on a neighbor moves to it; one on the centered label opens the list.
picker.choose(4); settle()
const neighbor = item(picker.centerSlot + 1)
picker.activate(neighbor)
assert.equal(picker.mode, 'spring')
settle()
assert.equal(picker.selected, neighbor.category.id)
picker.activate(item(picker.centerSlot))
assert.equal(picker.open, true)
time += 400
tap(150)
assert.equal(consumeClick(), 2, 'the click after a handled tap does nothing more')
assert.equal(picker.open, false, 'tapping the centered category again closes the list')
tap(150)
assert.equal(consumeClick(0), 0, 'a keyboard click is never swallowed')
assert.equal(picker.open, true)
const key = value => ({ key: value, preventDefault() {} })
const listRows = Math.ceil(CONTROL_CATEGORIES.length / 2)
picker.listKey(key('Home')); picker.listKey(key('ArrowLeft'))
assert.equal(picker.highlighted, 0, 'the left column has nothing further left')
picker.listKey(key('ArrowRight'))
assert.equal(picker.highlighted, listRows, 'right moves across to the second column')
picker.listKey(key('ArrowRight'))
assert.equal(picker.highlighted, listRows)
picker.listKey(key('ArrowLeft'))
assert.equal(picker.highlighted, 0)
picker.listKey(key('End'))
picker.listKey(key('Enter'))
settle()
assert.equal(picker.selected, CONTROL_CATEGORIES.at(-1).id)
assert.ok(focusCount > 0, 'keyboard selection returns focus to the centered category')
picker.step(1); settle()
assert.equal(picker.selected, 'driving', 'stepping past the last category loops to the first')
picker.step(-1); settle()
assert.equal(picker.selected, CONTROL_CATEGORIES.at(-1).id, 'stepping back from the first loops to the last')
const beforePick = picker.centerSlot
picker.choose(1); settle()
assert.equal(picker.centerSlot, beforePick + 2, 'a pick takes the short way around')
assert.equal(picker.neighbors.filter(entry => entry.category).length, 9, 'both sides of the wheel stay filled')

// Quick taps on an end step once each, even mid-animation, and open one page.
picker.choose(0); settle()
const beforeTaps = changes.length
for (let i = 0; i < 3; i++) { tap(280); consumeClick(); advance(); advance() }
settle()
assert.equal(at(), CONTROL_CATEGORIES[3].id)
assert.equal(changes.length, beforeTaps + 1, 'categories passed on the way are not opened')
assert.equal(picker.open, false)
tap(20); settle()
assert.equal(at(), CONTROL_CATEGORIES[2].id)

// The center opens the list only for a still thumb on a wheel that has been at rest.
tap(150)
assert.equal(picker.open, false, 'a tap right after a step is ignored')
time += 400
tap(150, 6)
assert.equal(picker.open, false, 'a tap that slides is ignored')
tap(150)
assert.equal(picker.open, true)
picker.open = false

// Away from its page, the centered name goes there and only its chevron opens the list.
const chevronTap = x => { picker.pointerDown({ ...pointer(x, 40, time), target: { closest: () => ({}) } }); picker.pointerUp(pointer(x, 40, time)); consumeClick() }
const current = picker.selected, beforeCenter = changes.length
picker.selected = ''
time += 400
chevronTap(196)
assert.equal(picker.open, true, 'the chevron opens the list, even near a neighbor')
tap(150)
assert.equal(picker.open, false, 'a tap on the center closes an open list')
assert.equal(changes.length, beforeCenter)
tap(150)
assert.equal(picker.open, false)
assert.deepEqual(changes.slice(beforeCenter), [current])
assert.equal(picker.selected, current)

// A wide wheel goes straight to any name it shows.
const wide = x => ({ ...pointer(x, 40, time), currentTarget: { setPointerCapture() {}, getBoundingClientRect: () => ({ left: 0, width: 600 }) } })
const beforeWide = picker.centerSlot
for (const [x, move] of [[472, 2], [128, -2]]) {
  picker.pointerDown(wide(x)); picker.pointerUp(wide(x)); consumeClick()
  assert.equal(picker.target, picker.centerSlot + move)
  settle()
}
assert.equal(picker.centerSlot, beforeWide)

// Flicking up opens the list and flicking down closes it, from anywhere on the wheel.
const flick = (x, dy) => { picker.pointerDown(pointer(x, 40, time)); picker.pointerMove(pointer(x, 40 + dy / 2, time)); picker.pointerMove(pointer(x, 40 + dy, time)); picker.pointerUp(pointer(x, 40 + dy, time)); consumeClick() }
flick(20, -40)
assert.equal(picker.open, true)
flick(280, -40)
assert.equal(picker.open, true, 'a second flick up keeps it open')
flick(280, 40)
assert.equal(picker.open, false)
flick(150, -20)
assert.equal(picker.open, false, 'a short nudge is not a flick')
assert.equal(at(), CONTROL_CATEGORIES[2].id, 'a flick never changes the category')
picker.pointerDown(pointer(250, 40, time)); picker.pointerMove(pointer(100, 42, time + 20)); picker.pointerUp(pointer(100, 42, time + 25))
assert.equal(picker.mode, 'momentum')
advance(); tap(280); settle()
assert.equal(picker.open, false)
assert.equal(picker.selected, at(), 'a tap stops a spinning wheel')

// A finger catches a spinning wheel and the following click cannot open the dropdown.
picker.step(-1)
advance(); advance()
picker.pointerDown(pointer(150, 40, 3000))
assert.equal(picker.mode, 'drag')
assert.equal(frames.size, 0)
picker.pointerUp(pointer(150, 40, 3010))
assert.equal(consumeClick(), 2)
settle()
assert.equal(picker.open, false)

// Vertical scroll, cancellation, reduced motion, external selection and unmount cleanup.
const selectedBefore = picker.selected
picker.pointerDown(pointer(100, 40, 4000))
picker.pointerMove(pointer(110, 150, 4030))
picker.pointerUp(pointer(110, 150, 4040))
assert.equal(picker.selected, selectedBefore)
picker.pointerDown(pointer(100, 40, 5000))
picker.pointerMove(pointer(60, 42, 5030))
picker.pointerCancel(); settle()
assert.equal(picker.position, Math.round(picker.position))
picker.choose(3); settle()
reduced = true
picker.step(1)
assert.equal(picker.mode, 'idle')
assert.equal(frames.size, 0)
assert.equal(picker.selected, at())
reduced = false
picker.step(1)
assert.ok(frames.size)
picker.selected = 'cameras'
ControlsCategorySelector.watch.selected.call(picker)
assert.equal(frames.size, 0)
assert.equal(at(), 'cameras')
assert.equal(picker.browsing, true, 'settling on a new page keeps the wheel available')
picker.close()
assert.equal(picker.browsing, false, 'closing the wheel restores the shortcut bar')
picker.disabled = true
picker.step(1)
assert.equal(frames.size, 0)
picker.disabled = false
picker.step(1)
assert.ok(frames.size, 'a new animation was scheduled')
let removed = 0
globalThis.document = { removeEventListener() { removed++ } }
ControlsCategorySelector.beforeUnmount.call(picker)
assert.equal(frames.size, 0, 'unmount cancels the pending frame')
assert.equal(removed, 1)
assert.doesNotMatch(ControlsCategorySelector.template, /<Teleport/, 'the wheel lives inside the bottom bar')
assert.match(ControlsCategorySelector.template, /@pointermove="pointerMove"/)
assert.doesNotMatch(SettingsPage.template, /ControlsCategorySelector|gx-category-clearance/, 'Controls lends its category switch to the bottom bar')
assert.ok(SettingsPage.computed.barCategory, 'a category root registers with the bottom bar')
for (const component of [ControlsCategorySelector, SettingsPage]) compile(component.template, {
  onError: error => { throw error }, decodeEntities: value => value.replaceAll('&amp;', '&'),
})
console.log('Controls wheel: live drag, momentum, snapping, taps, endpoints, accessibility and cleanup passed')

// Mount the actual wheel and its parent selection binding.
const { createRenderer, nextTick } = await import('../web/vendor/vue/vue.esm-browser.js')
const hostNode = (type, text = '') => ({ type, text, props: {}, style: {}, children: [], parent: null, focus() {}, querySelector() {} })
const portal = hostNode('body')
globalThis.document = { addEventListener() {}, removeEventListener() {} }
const renderer = createRenderer({
  createElement: type => hostNode(type), createText: text => hostNode('text', text), createComment: text => hostNode('comment', text),
  setText: (node, text) => { node.text = text }, setElementText: (node, text) => { node.text = text; node.children = [] },
  patchProp: (node, name, _old, value) => { node.props[name] = value },
  insert: (node, parent, anchor) => { if (node.parent) { const old = node.parent.children.indexOf(node); if (old >= 0) node.parent.children.splice(old, 1) }
    node.parent = parent; const at = parent.children.indexOf(anchor); parent.children.splice(at < 0 ? parent.children.length : at, 0, node) },
  remove: node => { const at = node.parent?.children.indexOf(node); if (at >= 0) node.parent.children.splice(at, 1) },
  parentNode: node => node.parent, nextSibling: node => node.parent?.children[node.parent.children.indexOf(node) + 1] ?? null,
  querySelector: () => portal,
})
const app = renderer.createApp({ components: { ControlsCategorySelector }, data: () => ({ selected: 'driving', categories: CONTROL_CATEGORIES }),
  template: `<ControlsCategorySelector :categories="categories" :selected="selected" @select="selected = $event.id" />` })
app.config.compilerOptions.decodeEntities = value => value.replaceAll('&amp;', '&')
const root = hostNode('root')
const vm = app.mount(root)
const allNodes = node => [node, ...node.children.flatMap(allNodes)]
const visualButton = allNodes(root).find(node => node.type === 'button' && node.props['aria-label'] === 'Select Visual')
const centerButton = allNodes(root).find(node => node.type === 'button' && node.props['data-center'] === true)
assert.equal(centerButton.props['aria-label'], 'Driving, open categories')
assert.ok(allNodes(centerButton).some(node => node.type === 'i' && String(node.props.class).includes('bi-chevron-down')), 'the active category indicates its dropdown')
assert.ok(visualButton, 'neighboring labels are separate tappable controls')
visualButton.props.onClick()
assert.equal(vm.selected, 'driving', 'the mounted page remains unchanged during motion')
settle()
await nextTick()
assert.equal(vm.selected, 'visual')
app.unmount()
assert.equal(frames.size, 0)

// Off Controls, nothing is selected: the wheel rests on the last category and one tap still opens the list.
const idleRoot = hostNode('root')
const idle = renderer.createApp({ components: { ControlsCategorySelector }, data: () => ({ selected: '', picked: '', categories: CONTROL_CATEGORIES }),
  template: `<ControlsCategorySelector :categories="categories" :selected="selected" resting="visual" @select="picked = $event.id" />` })
idle.config.compilerOptions.decodeEntities = value => value.replaceAll('&amp;', '&')
const idleVm = idle.mount(idleRoot)
const idleCenter = allNodes(idleRoot).find(node => node.type === 'button' && node.props['data-center'] === true)
assert.equal(idleCenter.props['aria-label'], 'Visual, open categories')
assert.equal(idleCenter.props['aria-current'], null, 'the resting category does not claim to be open')
idleCenter.props.onClick()
await nextTick()
const visualOption = allNodes(idleRoot).find(node => node.props.id === 'gx-category-option-visual')
assert.ok(visualOption, 'the list opens without a page change first')
assert.equal(idleVm.picked, '')
visualOption.props.onClick()
await nextTick()
assert.equal(idleVm.picked, 'visual', 'the resting category can be picked')
idle.unmount()
