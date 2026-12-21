import assert from 'node:assert/strict'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { ControlsCategorySelector } from '../web/js/controls-category-selector.js'
import { CONTROL_CATEGORIES, SettingsPage } from '../web/js/settings.js'

let time = 0, sequence = 0, reduced = false
const frames = new Map()
globalThis.requestAnimationFrame = callback => { const id = ++sequence; frames.set(id, callback); return id }
globalThis.cancelAnimationFrame = id => frames.delete(id)
globalThis.matchMedia = () => ({ matches: reduced })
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
const picker = { ...ControlsCategorySelector.data(), categories: CONTROL_CATEGORIES, selected: 'driving',
  $emit(name, value) { assert.equal(name, 'select'); changes.push(value.id); this.selected = value.id },
  $nextTick(callback) { callback() }, $refs: { wheel: { querySelector: () => ({ focus() { focusCount++ } }) }, list: { focus() {}, querySelector() {} } },
}
for (const [name, method] of Object.entries(ControlsCategorySelector.methods)) picker[name] = method.bind(picker)
for (const [name, getter] of Object.entries(ControlsCategorySelector.computed)) Object.defineProperty(picker, name, { get: () => getter.call(picker) })
const pointer = (x, y, stamp, id = 1) => ({ isPrimary: true, pointerType: 'touch', pointerId: id, clientX: x, clientY: y, timeStamp: stamp,
  currentTarget: { clientWidth: 327, setPointerCapture() {} } })
const item = index => ({ index, category: CONTROL_CATEGORIES[index] })
const consumeClick = () => { let stopped = 0; picker.suppressDraggedClick({ preventDefault() { stopped++ }, stopPropagation() { stopped++ } }); return stopped }

// Touching the wheel must not change the spacing before any dragging occurs.
const beforeTouch = picker.itemStyle(1).transform
picker.pointerDown({ ...pointer(150, 40, -20), currentTarget: { clientWidth: 480 } })
assert.equal(picker.itemStyle(1).transform, beforeTouch, 'pointer-down keeps category spacing stable')
picker.pointerUp(pointer(150, 40, -10))

// A slow, long drag follows the finger without a two-category cap or premature page updates.
picker.pointerDown(pointer(320, 40, 0))
picker.pointerMove(pointer(-110, 42, 1000))
assert.ok(Math.abs(picker.position - 5) < 0.01)
assert.equal(picker.selected, 'driving')
assert.deepEqual(picker.neighbors.map(entry => entry.index), [1, 2, 3, 4, 5, 6, 7, 8])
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
assert.equal(changes.length, priorChanges + 1)
assert.equal(picker.position, Math.round(picker.position))
assert.equal(picker.selected, CONTROL_CATEGORIES[picker.position].id)

// Tapping a neighboring label animates to it; tapping the centered label opens the list.
picker.choose(4); settle()
const neighbor = item(picker.centerIndex + 1)
picker.onCategoryTap(neighbor)
assert.equal(picker.mode, 'spring')
settle()
assert.equal(picker.selected, neighbor.category.id)
picker.onCategoryTap(item(picker.centerIndex))
assert.equal(picker.open, true)
picker.pointerDown(pointer(150, 40, 2100))
picker.pointerUp(pointer(150, 40, 2110))
picker.onCategoryTap(item(picker.centerIndex))
assert.equal(picker.open, false, 'tapping the centered category again closes the list')
picker.onCategoryTap(item(picker.centerIndex))
assert.equal(picker.open, true)
const key = value => ({ key: value, preventDefault() {} })
picker.listKey(key('End'))
picker.listKey(key('Enter'))
settle()
assert.equal(picker.selected, CONTROL_CATEGORIES.at(-1).id)
assert.ok(focusCount > 0, 'keyboard selection returns focus to the centered category')
picker.step(1); settle()
assert.equal(picker.selected, CONTROL_CATEGORIES.at(-1).id, 'the last category is a hard endpoint')
assert.equal(picker.neighbors.at(-1).index, CONTROL_CATEGORIES.length - 1)
picker.choose(0); settle()
picker.step(-1); settle()
assert.equal(picker.selected, 'driving', 'the first category is a hard endpoint')
assert.equal(picker.neighbors[0].index, 0)

// Long drags and flicks cannot overshoot either endpoint.
picker.pointerDown(pointer(100, 40, 2200))
picker.pointerMove(pointer(600, 42, 2230))
assert.equal(picker.position, 0)
picker.pointerUp(pointer(600, 42, 2240)); consumeClick(); settle()
assert.equal(picker.selected, 'driving')
picker.choose(CONTROL_CATEGORIES.length - 2); settle()
picker.pointerDown(pointer(250, 40, 2300))
picker.pointerMove(pointer(150, 42, 2330))
picker.pointerUp(pointer(150, 42, 2340)); consumeClick(); settle()
assert.equal(picker.position, CONTROL_CATEGORIES.length - 1)
assert.equal(picker.selected, CONTROL_CATEGORIES.at(-1).id)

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
assert.equal(picker.selected, CONTROL_CATEGORIES[picker.position].id)
reduced = false
picker.step(1)
assert.ok(frames.size)
picker.selected = 'cameras'
ControlsCategorySelector.watch.selected.call(picker)
assert.equal(frames.size, 0)
assert.equal(CONTROL_CATEGORIES[picker.position].id, 'cameras')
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
assert.match(ControlsCategorySelector.template, /<Teleport to="body">/)
assert.match(ControlsCategorySelector.template, /@pointermove="pointerMove"/)
assert.match(SettingsPage.template, /gx-category-clearance/)
for (const component of [ControlsCategorySelector, SettingsPage]) compile(component.template, {
  onError: error => { throw error }, decodeEntities: value => value.replaceAll('&amp;', '&'),
})
console.log('Controls wheel: live drag, momentum, snapping, taps, endpoints, accessibility and cleanup passed')

// Mount the actual wheel, including its teleported buttons and parent selection binding.
const { createRenderer, nextTick } = await import('../web/vendor/vue/vue.esm-browser.js')
const hostNode = (type, text = '') => ({ type, text, props: {}, style: {}, children: [], parent: null })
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
const vm = app.mount(hostNode('root'))
const allNodes = node => [node, ...node.children.flatMap(allNodes)]
const visualButton = allNodes(portal).find(node => node.type === 'button' && node.props['aria-label'] === 'Select Visual')
const centerButton = allNodes(portal).find(node => node.type === 'button' && node.props['data-center'] === true)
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
