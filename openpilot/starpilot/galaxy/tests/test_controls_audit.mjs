import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { CONTROL_CATEGORIES, SettingsPage } from '../web/js/settings.js'

const catalog = JSON.parse(readFileSync(new URL('../web/data/catalog.json', import.meta.url))).tools
const category = id => CONTROL_CATEGORIES.find(item => item.id === id)
const paths = CONTROL_CATEGORIES.flatMap(item => item.tools)
assert.equal(CONTROL_CATEGORIES.length, 9)
assert.equal(new Set(paths).size, paths.length, 'Each tool has one Controls location')
const cameraGroups = SettingsPage.computed.controlGroups.call({
  controlCategory: category('cameras'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} },
})
assert.deepEqual(cameraGroups.flatMap(group => group.entries.map(row => row.page)), ['pip', 'sentry'])
assert.equal(cameraGroups[0].entries.find(row => row.page === 'pip').label, 'Adj Spot Camera & Preview')
const sounds = SettingsPage.computed.controlGroups.call({ controlCategory: category('sounds'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} } })
assert.equal(sounds[0].entries[0].page, 'sounds', 'volume settings remain accessible even when the hub omits the page')
assert.match(SettingsPage.methods.openControl.toString(), /\/controls\/page\//)
assert(category('cameras').tools.includes('/cameras/pip'), 'Crop editor remains available separately')
for (const path of ['/theme_maker', '/controls/page/favorites']) assert(category('visual').tools.includes(path))
for (const path of ['/galaxy', '/networks', '/bluetooth', '/starport', '/controls/page/data']) assert(category('connections').tools.includes(path))
for (const path of ['/controls/page/sounds', '/controls/page/browser_preferences']) assert(!paths.includes(path), `${path} is a settings page`)
const visual = SettingsPage.computed.controlGroups.call({ controlCategory: category('visual'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} } })
assert.deepEqual(visual[0].entries.map(row => row.page), ['display'], 'the layout editor is represented only in Tools')
for (const path of ['/logs/monitor', '/logs/crashes', '/logs/tmux', '/logs/troubleshoot', '/logs/help']) assert(category('system').tools.includes(path))
assert(!paths.includes('/logs') && !paths.includes('/cameras') && !paths.includes('/system'))
assert.match(SettingsPage.template, /<CamerasPage[^>]*embedded/)
assert.match(SettingsPage.template, /<ModelsPage/)
assert.deepEqual(category("navigation").tools, ["/navigation/maps", "/navigation/setup"])
for (const tool of catalog.flatMap(item => [item, ...(item.children || [])])) {
  const represented = paths.includes(tool.path) || ['/cameras', '/logs', '/system', '/manage_models', '/navigation', '/navigation/maps', '/navigation/setup'].includes(tool.path)
  assert(represented, `Catalog feature is missing from Controls: ${tool.path}`)
}
const app = readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8')
for (const [path, id] of [['/logs', 'system'], ['/cameras', 'cameras']]) {
  assert(app.includes(`route.path === '${path}'`) && app.includes(`initial-section="${id}"`))
}
console.log('Controls categories cover catalog features without duplicate tool destinations')
