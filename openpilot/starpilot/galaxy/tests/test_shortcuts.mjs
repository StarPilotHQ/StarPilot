import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
globalThis.localStorage = { store: {}, getItem(key) { return this.store[key] ?? null }, setItem(key, value) { this.store[key] = String(value) } }
const { barItems, buildDestinations, decayedScore, destinationFor, homeShortcuts, recordVisit, shortcuts, setBarPins, setPins } = await import('../web/js/shortcuts.js')
const { BarShortcuts, CustomizeNav } = await import('../web/js/customize-nav.js')
const { NAV } = await import('../web/js/bottom-nav.js')
const { CONTROL_CATEGORIES, SETTINGS_SECTIONS, SettingsPage, categoryDestinations, controlToolsForCategory } = await import('../web/js/settings.js')

const tools = [{ path: '/cameras/live', name: 'Live Camera', icon: 'bi-camera-video' }, { path: '/starport', name: 'StarPort', icon: 'bi-car-front' },
  { path: '/galaxy', name: 'Galaxy', icon: 'bi-stars', children: [{ path: '/networks', name: 'Networks', icon: 'bi-wifi' }] }]
const destinations = buildDestinations({ nav: NAV, categories: CONTROL_CATEGORIES, tools, categoryTools: category => controlToolsForCategory(category, tools) })
const paths = destinations.map(item => item.path)
assert.equal(new Set(paths).size, paths.length, 'destinations have no duplicates')
assert.equal(destinations.find(item => item.path === '/settings').name, 'Settings', 'primary tabs keep their names')
for (const path of ['/controls/category/visual', '/networks', '/settings/recovery', '/controls/page/favorites']) assert.ok(paths.includes(path), path)

assert.equal(destinationFor('/recordings/2026-12-20--10-00-00', destinations).path, '/recordings')
assert.equal(destinationFor('/', destinations), null, 'Home is never counted')

const initial = ['/settings', '/system', '/controls/category/models', '/navigation', '/zerog']
assert.deepEqual(barItems(destinations).map(item => item.path), initial)
assert.equal(shortcuts.fixed, '/settings')
const reset = { bar: true, pins: [], fixed: null }
CustomizeNav.methods.reset.call(reset)
assert.deepEqual(reset.pins, initial)
assert.equal(reset.fixed, '/settings')
const defaults = ['/controls/category/models', '/settings', '/recordings']
setBarPins(defaults)
const restored = await import('../web/js/shortcuts.js?restore')
assert.deepEqual(restored.shortcuts.bar, defaults)
assert.equal(restored.shortcuts.fixed, null, 'saved layouts without a fixed shortcut remain unpinned')
assert.deepEqual(barItems(destinations).map(item => item.path), defaults)
const draft = { bar: true, pins: [...defaults] }
CustomizeNav.methods.toggleFixed.call(draft, '/recordings')
CustomizeNav.methods.toggleFixed.call(draft, '/settings')
assert.equal(draft.fixed, '/settings')
assert.equal(shortcuts.fixed, null, 'pin changes wait for Save')
setBarPins(draft.pins, draft.fixed)
assert.equal(JSON.parse(localStorage.store['galaxy-bar-fixed']), '/settings')
const strips = () => BarShortcuts.computed.strips.call({ items: barItems(destinations) })
assert.deepEqual(strips().map(strip => strip.items.map(item => item.path)), [['/settings'], [defaults[0], '/recordings']])
CustomizeNav.methods.toggleFixed.call(draft, '/settings')
setBarPins(draft.pins, draft.fixed)
assert.deepEqual(strips()[0].items.map(item => item.path), defaults, 'unpinning restores the original order')
for (const path of ['/system', '/networks', '/navigation', '/starport', '/galaxy']) CustomizeNav.methods.add.call(draft, path)
CustomizeNav.methods.add.call(draft, '/recordings')
assert.equal(draft.pins.length, 8, 'bar pins have no fixed limit or duplicates')
assert.equal(CustomizeNav.computed.full.call(draft), false)
assert.equal(CustomizeNav.computed.full.call({ ...draft, bar: false }), true)
assert.deepEqual(shortcuts.bar, defaults, 'edits stay local until Save')
const homeBefore = [...shortcuts.pins]
CustomizeNav.methods.toggleFixed.call(draft, '/settings')
CustomizeNav.methods.remove.call(draft, '/settings')
assert.equal(draft.fixed, null)
CustomizeNav.methods.shift.call(draft, 1, -1)
setBarPins(draft.pins)
assert.deepEqual(barItems(destinations).map(item => item.path), draft.pins)
assert.equal(shortcuts.bar[0], '/recordings')
setBarPins([])
assert.deepEqual(barItems(destinations), [], 'empty bars stay empty')
setBarPins(['/recordings'], '/recordings')
assert.deepEqual(strips().map(strip => strip.fixed), [true], 'a lone pin needs no scrolling strip')
setBarPins(['/system'], '/recordings')
assert.equal(shortcuts.fixed, null, 'removed pins cannot come back on reload')
setBarPins(['/networks', '/recordings', '/settings'])
assert.deepEqual(shortcuts.pins, homeBefore)
assert.deepEqual(JSON.parse(localStorage.store['galaxy-bar-pins']), shortcuts.bar)
assert.deepEqual(barItems(destinations.filter(item => item.path !== '/networks')).map(item => item.path), ['/recordings', '/settings'])
assert.equal(barItems(destinations)[0].path, '/networks', 'a temporarily unavailable tool keeps its slot')
const items = barItems(destinations)
assert.equal(BarShortcuts.computed.active.call({ items, current: '/recordings/route' }).path, '/recordings')
assert.equal(BarShortcuts.computed.active.call({ items, current: '/controls/category/driving' }).path, '/settings')
setBarPins(defaults)

// A fresh browser starts with three pins; unpinning them all falls back to first-run picks.
const day = 24 * 3600 * 1000, now = 100 * day
assert.deepEqual(homeShortcuts({ destinations, pins: shortcuts.pins, now }).items.slice(0, 3).map(item => item.short), ['Updates', 'Navigation', 'Routes'])
const fresh = homeShortcuts({ destinations, now })
assert.equal(fresh.pinned, false)
assert.ok(fresh.items.length > 0 && fresh.items.every(item => !['/', '/settings'].includes(item.path)))
assert.equal(fresh.items[0].path, '/cameras/live')

assert.deepEqual(destinations.filter(item => item.name === 'ZeroG').map(item => item.path), ['/zerog'])
assert.equal(destinationFor('/controls/category/zerog/source/module', destinations).path, '/zerog')
const originalPins = shortcuts.pins.slice()
setPins(['/controls/category/zerog', '/navigation', '/zerog'])
assert.deepEqual(shortcuts.pins, ['/zerog', '/navigation'], 'merge old ZeroG pins without losing their position')
setPins(originalPins)

// Visits outrank defaults, and recent visits outrank old ones.
let usage = {}
for (let i = 0; i < 5; i++) usage = recordVisit(usage, '/networks', now - 60 * day)
for (let i = 0; i < 2; i++) usage = recordVisit(usage, '/controls/category/visual', now - day)
usage = recordVisit(usage, '/settings', now)
assert.ok(decayedScore(usage['/networks'], now) < 1, 'old visits fade')
const habits = homeShortcuts({ destinations, usage, now })
assert.deepEqual(habits.items.slice(0, 2).map(item => item.path), ['/controls/category/visual', '/networks'])
assert.ok(!habits.items.some(item => item.path === '/settings'), 'Controls is on the bottom bar, so Home does not repeat it')
assert.equal(new Set(habits.items.map(item => item.path)).size, habits.items.length)

// Pins come first in the user's order, skip places this browser cannot open, and suggestions fill Home up to six.
const pinned = homeShortcuts({ destinations, pins: ['/system', '/gone', '/networks'], usage, now })
assert.equal(pinned.pinned, true)
assert.deepEqual(pinned.items.slice(0, 3).map(item => item.path), ['/system', '/networks', '/controls/category/visual'])
assert.equal(new Set(pinned.items.map(item => item.path)).size, pinned.items.length)
const many = destinations.filter(item => !['/', '/settings'].includes(item.path)).slice(0, 9).map(item => item.path)
assert.deepEqual(homeShortcuts({ destinations, pins: many, usage, now }).items.map(item => item.path), many.slice(0, 6), 'Home never shows more than six')
assert.equal(homeShortcuts({ destinations, pins: many.slice(0, 1), usage: Object.fromEntries(many.map(path => [path, { score: 1, at: now }])), now }).items.length, 6, 'one pin still fills six')
// Every row on every settings category page can be pinned to Home, under the name it has there.
const catalog = JSON.parse(readFileSync(new URL('../web/data/catalog.json', import.meta.url), 'utf8')).tools
const pinnable = buildDestinations({ nav: NAV, categories: CONTROL_CATEGORIES, tools: catalog, categoryTools: category => categoryDestinations(category, catalog) })
const byPath = new Map(pinnable.map(item => [item.path, item]))
// Opened from inside another page, or shown only in Advanced. Give any other new page a name in DEVICE_PAGES.
const UNLISTED = ['torque/developer', 'profiles/developer', 'personalities', 'aggressive', 'standard', 'relaxed', 'traffic']
const devicePages = SETTINGS_SECTIONS.filter(section => ['lateral', 'longitudinal', 'wheel'].includes(section.id)).flatMap(section => section.pages)
  .filter(page => !UNLISTED.includes(page))
let checked = 0
for (const category of CONTROL_CATEGORIES) {
  const page = { controlCategory: category, advancedMode: true, tools: catalog, state: { pageLevels: {}, data: { page: 'hub', rows: devicePages.map(id => ({ page: id, label: id, available: true })) } }, controlIcon: () => '' }
  page.controlGroups = SettingsPage.computed.controlGroups.call(page)
  page.controlTools = SettingsPage.computed.controlTools.call(page)
  for (const row of SettingsPage.computed.controlCards.call(page).flatMap(card => card.rows)) {
    const path = row.path || '/controls/page/' + row.page
    const item = byPath.get(path)
    assert.ok(item, category.label + ' lists ' + path + ', so Home can pin it')
    if (row.label !== row.page) assert.equal(item.name, row.label, path + ' has the same name on Home')
    assert.equal(item.group, category.label, path + ' is under its own category')
    checked++
  }
}
assert.ok(checked > 30, 'the category pages were read')
assert.equal(byPath.get('/navigation').name, 'Destination')
assert.equal(new Set(pinnable.map(item => item.short)).size, pinnable.length, 'no two Home tiles share a label')
assert.match(readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8'), /categoryTools: category => categoryDestinations\(category, tools\)/, 'the app offers the same list')
console.log('Shortcuts: destinations, visit decay, first-run picks and pins passed')

const rail = { clientWidth: 150, scrollWidth: 300, scrollLeft: 75 }
const bar = { $el: { querySelector: () => rail } }
const measure = () => BarShortcuts.methods.updateEdges.call(bar)
measure()
assert.deepEqual(bar.thumb, { width: '50%', left: '25%' })
rail.scrollWidth = 1500
rail.scrollLeft = 1400
measure()
assert.deepEqual(bar.thumb, { width: '18%', left: '82%' }, 'the thumb stays visible and within bounds during overscroll')
rail.scrollWidth = rail.clientWidth
measure()
assert.equal(bar.thumb, null, 'no scrollbar when all shortcuts fit')

const managed = { bar: true, pins: ['/system', '/settings', '/navigation'], fixed: '/settings', known: byPath }
for (const key of ['hasFixed', 'chosen']) Object.defineProperty(managed, key, { get: CustomizeNav.computed[key] })
assert.deepEqual(managed.chosen.map(item => item.path), ['/settings', '/system', '/navigation'])
CustomizeNav.methods.shift.call(managed, 1, -1)
assert.deepEqual(managed.pins, ['/system', '/settings', '/navigation'], 'cannot move above the fixed row')
CustomizeNav.methods.shift.call(managed, 1, 1)
assert.deepEqual(managed.pins, ['/navigation', '/settings', '/system'], 'arrows swap only scrolling shortcuts')
CustomizeNav.methods.toggleFixed.call(managed, '/settings')
assert.deepEqual(managed.chosen.map(item => item.path), managed.pins, 'unpin restores the saved position')
