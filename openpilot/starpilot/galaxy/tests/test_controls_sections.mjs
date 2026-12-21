import assert from 'node:assert/strict'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { CONTROL_CATEGORIES, ControlsSection, SettingsPage } from '../web/js/settings.js'

const category = id => CONTROL_CATEGORIES.find(item => item.id === id)
const state = { category: 'driving', openControlSection: null, pageLevels: {}, data: { page: 'hub', rows: [
  { page: 'aol', label: 'Always On Lateral', levels: ['simple'] },
  { page: 'torque', label: 'Steering tuning', levels: ['advanced'] },
  { page: 'curve', label: 'Curves', levels: ['advanced'] },
  { page: 'wheel', label: 'Wheel Controls', levels: ['simple'] },
] } }
const context = { state, controlCategory: category('driving'), advancedMode: false, vehicleSection: false,
  controlTools: [{ path: '/tuning' }, { path: '/tuning/plots' }] }
for (const name of ['controlGroups', 'controlSectionIds', 'expandedControlSection']) {
  Object.defineProperty(context, name, { get: () => SettingsPage.computed[name].call(context) })
}
const select = id => SettingsPage.methods.toggleControlSection.call(context, id)
assert.deepEqual(context.controlSectionIds, ['lateral', 'wheel', 'tools'], 'empty and Advanced-only sections are hidden')
assert.equal(context.expandedControlSection, null, 'Driving sections start collapsed')
select('lateral')
assert.equal(context.expandedControlSection, 'lateral', 'a Driving section can be opened')
select('wheel')
assert.equal(context.expandedControlSection, 'wheel')
select('tools')
assert.equal(context.expandedControlSection, 'tools', 'opening tools closes the previous group')
select('tools')
assert.equal(context.expandedControlSection, null, 'the selected section can be collapsed')
context.advancedMode = true
assert.deepEqual(context.controlSectionIds, ['lateral', 'longitudinal', 'wheel', 'tools'])
assert.deepEqual(context.controlGroups.find(group => group.id === 'longitudinal').entries[0].levels, ['advanced'])
assert.match(SettingsPage.template, /settingLevel\(row\) === 'advanced'/, 'advanced-only subcategories have a marker')
select('longitudinal')
assert.equal(context.expandedControlSection, 'longitudinal')
context.advancedMode = false
assert.equal(context.expandedControlSection, null, 'a hidden Advanced section cannot remain open')
context.controlCategory = category('navigation')
context.state.openControlSection = null
assert.deepEqual(context.controlSectionIds, ['tools'])
assert.equal(context.expandedControlSection, 'tools', 'tool-only categories open their first section')
select('tools')
assert.equal(context.expandedControlSection, null, 'the user can still collapse it')
context.controlTools = [{ path: '/starport/audio' }]
assert.deepEqual(context.controlSectionIds, [], 'a single tool is shown directly without a disclosure')
context.controlTools = []
assert.deepEqual(context.controlSectionIds, [])
assert.equal(context.expandedControlSection, null, 'empty categories do not expose empty sections')
context.controlCategory = category('models')
context.state.openControlSection = null
assert.deepEqual(context.controlSectionIds, [], 'Models is a full page, not a disclosure')
assert.equal(context.expandedControlSection, null)
assert.match(SettingsPage.template, /<WikiHelp v-if="initialPage !== 'hub'"/, 'the Controls header has no category wiki link')
assert.match(SettingsPage.template, /<ModelsPage v-if=/, 'Models renders directly in its category')
assert.match(ControlsSection.template, /:aria-expanded="open"/)
assert.match(ControlsSection.template, /:inert="!open"/)
for (const component of [SettingsPage, ControlsSection]) compile(component.template, {
  onError: error => { throw error }, decodeEntities: text => text.replaceAll('&amp;', '&'),
})
console.log('Controls disclosures preserve visibility, exclusivity, and Simple/Advanced behavior')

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
