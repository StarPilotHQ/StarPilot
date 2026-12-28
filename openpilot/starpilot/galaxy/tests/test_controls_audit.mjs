import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
globalThis.localStorage = { getItem: () => null, setItem() {} }
const { NAV } = await import('../web/js/bottom-nav.js')
const { buildDestinations } = await import('../web/js/shortcuts.js')
const { CONTROL_CATEGORIES, SETTINGS_SECTIONS, SettingsPage, controlToolsForCategory } = await import('../web/js/settings.js')

const catalog = JSON.parse(readFileSync(new URL('../web/data/catalog.json', import.meta.url))).tools
const category = id => CONTROL_CATEGORIES.find(item => item.id === id)
const paths = CONTROL_CATEGORIES.flatMap(item => item.tools)
assert.equal(CONTROL_CATEGORIES.length, 10)
assert.equal(new Set(paths).size, paths.length, 'Each tool has one Controls location')
const cameraGroups = SettingsPage.computed.controlGroups.call({
  controlCategory: category('cameras'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} },
})
assert.deepEqual(cameraGroups.flatMap(group => group.entries.map(row => row.page)), [], 'each camera page is listed once, with its settings')
assert(SettingsPage.computed.visibleSections.call({ sections: SETTINGS_SECTIONS, state: { pageLevels: {} }, advancedMode: false })
  .some(section => section.id === 'cameras'), 'Sentry settings still render inside the Sentry page')
const sounds = SettingsPage.computed.controlGroups.call({ controlCategory: category('sounds'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} } })
assert.equal(sounds[0].entries[0].page, 'sounds', 'volume settings remain accessible even when the hub omits the page')
assert.match(SettingsPage.methods.openControl.toString(), /\/controls\/page\//)
assert(category('cameras').tools.includes('/cameras/pip'), 'Adj Spot Camera stays listed')
for (const path of ['/theme_maker', '/controls/page/favorites']) assert(category('visual').tools.includes(path))
for (const path of ['/galaxy', '/networks', '/bluetooth', '/starport', '/controls/page/data']) assert(category('connections').tools.includes(path))
assert.equal(category('connections').tools.indexOf('/bluetooth/uniden'), category('connections').tools.indexOf('/bluetooth') + 1, 'Uniden setup sits beside Bluetooth pairing')
assert(category('system').cards.find(card => card.id === 'device').items.includes('/device-preferences'), 'Force Drive State sits under Device & System')
for (const path of ['/controls/page/sounds', '/controls/page/browser_preferences']) assert(!paths.includes(path), `${path} is a settings page`)
const visual = SettingsPage.computed.controlGroups.call({ controlCategory: category('visual'), advancedMode: false,
  state: { data: { rows: [] }, pageLevels: {} } })
assert.deepEqual(visual[0].entries.map(row => row.page), ['display'], 'the layout editor is listed once')
for (const path of ['/logs/monitor', '/logs/crashes', '/logs/tmux', '/logs/troubleshoot', '/logs/help']) assert(category('system').tools.includes(path))
assert(!paths.includes('/logs') && !paths.includes('/cameras') && !paths.includes('/system'))
assert.match(SettingsPage.template, /<CamerasPage[^>]*embedded/)
assert.match(SettingsPage.template, /<ModelsPage/)
assert.deepEqual(category("navigation").tools, ["/navigation", "/navigation/maps", "/navigation/setup", "/navigation/experimental"])
assert.equal(controlToolsForCategory(category("navigation"), catalog)[0].name, "Destination")
for (const tool of catalog.flatMap(item => [item, ...(item.children || [])])) {
  const represented = paths.includes(tool.path) || ['/system', '/navigation'].includes(tool.path) ||
    CONTROL_CATEGORIES.some(item => tool.path === '/controls/category/' + item.id)
  assert(represented, `Catalog feature is missing from Controls: ${tool.path}`)
}
const app = readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8')
for (const path of ['/cameras', '/logs', '/manage_models']) assert(!app.includes(`'${path}'`), `${path} is not a second address for a Controls page`)
const listed = buildDestinations({ nav: NAV, categories: CONTROL_CATEGORIES, tools: catalog, categoryTools: item => controlToolsForCategory(item, catalog) })
assert.deepEqual(listed.filter(item => item.group === 'Tools').map(item => item.path), [], 'every page is listed under its own section')
assert.equal(new Set(listed.map(item => item.name)).size, listed.length, 'no two pages share a name')
console.log('Controls categories cover catalog features without duplicate tool destinations')
