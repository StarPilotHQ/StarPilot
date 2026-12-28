import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { CONTROL_CATEGORIES, ControlsRows, ControlsSection, SettingsPage } from '../web/js/settings.js'

const category = id => CONTROL_CATEGORIES.find(item => item.id === id)
const stored = {}
globalThis.localStorage = { getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value } }
const catalog = JSON.parse(readFileSync(new URL('../web/data/catalog.json', import.meta.url))).tools
const state = { openControlSection: null, pageLevels: { starport_options: ['advanced'] }, data: { page: 'hub', rows: [
  { page: 'aol', label: 'Always On Lateral', levels: ['simple'] },
  { page: 'torque', label: 'Steering tuning', levels: ['advanced'] },
  { page: 'curve', label: 'Curves', levels: ['advanced'] },
  { page: 'wheel', label: 'Wheel Controls', levels: ['simple'], available: false, reason: 'Not supported' },
] } }
const context = { state, tools: catalog, controlCategory: category('driving'), advancedMode: false, controlIcon: (_page, icon) => icon }
for (const name of ['controlGroups', 'controlTools', 'controlCards', 'controlSectionIds', 'expandedControlSection']) {
  Object.defineProperty(context, name, { get: () => SettingsPage.computed[name].call(context) })
}
const card = id => context.controlCards.find(item => item.id === id)
const shown = id => card(id).rows.filter(row => row.visible).map(row => row.key)
assert.deepEqual(context.controlCards.map(item => item.id), ['lateral', 'longitudinal', 'wheel', 'tuning'])
assert.deepEqual(shown('lateral'), ['aol'], 'Advanced pages are hidden in Simple')
assert.deepEqual(shown('longitudinal'), ['/driving/longitudinal-curves'], 'a card keeps its tools when its settings are Advanced')
assert.deepEqual(shown('wheel'), ['wheel', '/bluetooth/controllers'], 'controllers sit with the wheel buttons')
assert.equal(card('wheel').rows[0].disabled, true)
assert.equal(card('wheel').rows[0].detail, 'Not supported')
context.advancedMode = true
assert.deepEqual(shown('lateral'), ['aol', 'torque'])
assert.deepEqual(shown('longitudinal'), ['curve', '/driving/longitudinal-curves'])
assert.equal(card('lateral').rows[1].advanced, true, 'Advanced-only pages have a marker')
state.data.rows = []
assert.deepEqual(context.controlCards.map(item => item.id), ['longitudinal', 'wheel', 'tuning'], 'a card with no pages is left out')

context.controlCategory = category('connections')
assert.deepEqual(shown('connections'), ['/networks', '/bluetooth', '/bluetooth/uniden', '/starport', 'starport_options', '/galaxy', '/controls/page/data'])
context.advancedMode = false
assert(!shown('connections').includes('starport_options'))
context.controlCategory = category('system')
assert(shown('device').includes('recording'))
for (const id of ['models', 'vehicle']) {
  context.controlCategory = category(id)
  assert.deepEqual(context.controlCards, [], id + ' is a full page')
}
for (const item of CONTROL_CATEGORIES) {
  assert.equal(SettingsPage.computed.heading.call({ initialPage: 'hub', controlCategory: item, title: 'Controls', state }), item.label, 'a category is titled by its own name')
  context.controlCategory = item
  context.advancedMode = true
  const rows = context.controlCards.flatMap(entry => entry.rows.map(row => row.key))
  assert.deepEqual(item.tools.filter(path => !rows.includes(path)), [], item.id + ' shows every tool')
}

const open = id => SettingsPage.methods.sectionOpen.call(context, id)
const toggle = id => SettingsPage.methods.toggleControlSection.call(context, id)
context.controlCategory = category('driving')
assert(!context.controlSectionIds.some(open), 'Driving sections start collapsed')
toggle('longitudinal')
assert(open('longitudinal'), 'a Driving section can be opened')
toggle('wheel')
assert(open('wheel') && !open('longitudinal'), 'opening a section closes the previous one')
toggle('wheel')
assert(!open('wheel') && !open('longitudinal'), 'the active section can be closed')
state.openControlSection = null
context.controlCategory = category('cameras')
assert(open('camera-snapshot'), 'the first expandable section opens after switching category')
assert.doesNotMatch(SettingsPage.template, /title="Tools"/, 'no page hides behind a generic Tools section')
assert.match(SettingsPage.template, /<WikiHelp v-if="initialPage !== 'hub'"/, 'the Controls header has no category wiki link')
assert.match(SettingsPage.template, /<ModelsPage v-if=/, 'Models renders directly in its category')
assert.match(ControlsSection.template, /:aria-expanded="open"/)
assert.match(ControlsSection.template, /:inert="!open"/)
for (const component of [SettingsPage, ControlsRows, ControlsSection]) compile(component.template, {
  onError: error => { throw error }, decodeEntities: text => text.replaceAll('&amp;', '&'),
})
console.log('Controls cards list every page and tool, preserve Simple/Advanced and open one section at a time')

// Exercise the disclosure with Vue's real renderer, including its accessibility state.
const { createRenderer, nextTick } = await import('../web/vendor/vue/vue.esm-browser.js')
const node = (type, text = '') => ({ type, text, props: {}, style: {}, children: [], parent: null })
const renderer = createRenderer({
  createElement: type => node(type), createText: text => node('text', text), createComment: text => node('comment', text),
  setText: (item, text) => { item.text = text }, setElementText: (item, text) => { item.text = text; item.children = [] },
  patchProp: (item, key, _old, value) => { item.props[key] = value },
  insert: (item, parent, anchor) => { if (item.parent) { const old = item.parent.children.indexOf(item); if (old >= 0) item.parent.children.splice(old, 1) }
    item.parent = parent; const at = parent.children.indexOf(anchor); parent.children.splice(at < 0 ? parent.children.length : at, 0, item) },
  remove: item => { const at = item.parent?.children.indexOf(item); if (at >= 0) item.parent.children.splice(at, 1) },
  parentNode: item => item.parent, nextSibling: item => item.parent?.children[item.parent.children.indexOf(item) + 1] ?? null,
})
const host = node('root')
const app = renderer.createApp({ components: { ControlsSection }, data: () => ({ open: 'lateral' }),
  template: `<div><ControlsSection v-for="id in ['lateral', 'wheel']" :key="id" :id="id" :title="id" icon="bi-car-front" :open="open === id" @toggle="open = open === $event ? null : $event"><span>{{ id }} contents</span></ControlsSection></div>` })
app.config.compilerOptions.decodeEntities = text => text.replaceAll('&amp;', '&')
app.mount(host)
const nodes = item => [item, ...item.children.flatMap(nodes)]
const buttons = () => nodes(host).filter(item => item.type === 'button')
assert.equal(buttons()[0].props['aria-expanded'], true)
assert.equal(buttons()[1].props['aria-expanded'], false)
buttons()[1].props.onClick()
await nextTick()
assert.equal(buttons()[0].props['aria-expanded'], false)
assert.equal(buttons()[1].props['aria-expanded'], true)
app.unmount()
