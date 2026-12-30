import assert from 'node:assert/strict'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { ControlsCategorySelector } from '../web/js/controls-category-selector.js'
import { CONTROL_CATEGORIES, SettingsPage } from '../web/js/settings.js'

assert.doesNotMatch(SettingsPage.template, /ControlsCategorySelector|gx-category-clearance/, 'Controls lends its category switch to the bottom bar')
assert.ok(SettingsPage.computed.barCategory, 'a category root registers with the bottom bar')
for (const component of [ControlsCategorySelector, SettingsPage]) compile(component.template, {
  onError: error => { throw error }, decodeEntities: value => value.replaceAll('&amp;', '&'),
})

const routes = { id: 'destination:/recordings', path: '/recordings', label: 'Routes' }
const models = CONTROL_CATEGORIES.find(category => category.id === 'models')
const events = []
const picker = {
  ...ControlsCategorySelector.data(),
  categories: [routes, models],
  $emit: (...args) => events.push(args),
  $el: { querySelector: () => ({ focus() {} }) },
}
for (const [name, method] of Object.entries(ControlsCategorySelector.methods)) picker[name] = method.bind(picker)
for (const [name, getter] of Object.entries(ControlsCategorySelector.computed)) Object.defineProperty(picker, name, { get: getter })
assert.deepEqual(picker.groups.map(group => group.items), [[routes], [models]])
picker.toggle()
picker.choose(models)
assert.deepEqual(events.pop(), ['select', models])
assert.equal(picker.open, false)
picker.toggle()
picker.edit()
assert.equal(picker.open, true, 'Manage bar stays in the All Pages panel')
assert.equal(picker.ordering, true)
picker.close()
assert.equal(picker.ordering, false)
