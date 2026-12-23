import assert from 'node:assert/strict'
globalThis.localStorage = { store: {}, getItem(key) { return this.store[key] ?? null }, setItem(key, value) { this.store[key] = String(value) } }
const { breadcrumbsFor, categoryFor } = await import('../web/js/breadcrumbs.js')
const { buildDestinations } = await import('../web/js/shortcuts.js')
const { NAV } = await import('../web/js/bottom-nav.js')
const { CONTROL_CATEGORIES, SETTINGS_SECTIONS, controlToolsForCategory } = await import('../web/js/settings.js')

const tools = [{ path: '/cameras/live', name: 'Live Camera' }, { path: '/cameras/events', name: 'Sentry' }, { path: '/theme_maker', name: 'Theme Maker' },
  { path: '/navigation/maps', name: 'Offline Maps' }, { path: '/galaxy', name: 'Galaxy', children: [{ path: '/networks', name: 'Networks' }] }, { path: '/appearance', name: 'Appearance' }]
const destinations = buildDestinations({ nav: NAV, categories: CONTROL_CATEGORIES, tools, categoryTools: category => controlToolsForCategory(category, tools) })
const names = path => breadcrumbsFor(path, { nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations }).map(crumb => crumb.name).join(' > ')

assert.equal(names('/'), '')
for (const path of ['/settings', '/navigation', '/system', '/recordings']) assert.equal(names(path), 'Home > ' + NAV.find(item => item.path === path).name, path + ' is top level')
assert.equal(names('/controls/category/visual'), 'Home > Visual')
assert.equal(names('/theme_maker'), 'Home > Visual > Colors & Layout')
assert.equal(names('/navigation/maps'), 'Home > Navigation > Offline Maps', 'the three navigation tabs share one parent')
assert.equal(names('/networks'), 'Home > Connections > Networks')
assert.equal(names('/bluetooth/uniden'), 'Home > Connections')
assert.equal(names('/device-preferences'), 'Home > System > Force Drive State')
assert.equal(names('/cameras/events/2026-12-20'), 'Home > Cameras > Sentry', 'an event opens under its tool')
assert.equal(names('/controls/page/aol'), 'Home > Driving', 'a settings page finds its category through its section')
assert.equal(names('/controls/page/power'), 'Home > System')
assert.equal(names('/controls/page/favorites'), 'Home > Visual > Quick Select')
assert.equal(names('/recordings/2026-12-20--10-00-00'), 'Home > Routes')
assert.equal(names('/appearance'), 'Home > Display', 'a tool outside every category leads back to Home')
const trail = breadcrumbsFor('/theme_maker', { nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations })
assert.deepEqual(trail.map(crumb => crumb.path), ['/', '/controls/category/visual', '/theme_maker'])
assert.deepEqual(trail.map(crumb => !!crumb.current), [false, false, true], 'only the open page is not a link')
const titled = (path, title) => breadcrumbsFor(path, { title, nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations }).map(crumb => crumb.name).join(' > ')
assert.equal(titled('/controls/page/aol', 'Always On Lateral'), 'Home > Driving > Always On Lateral')
assert.equal(titled('/controls/category/models', 'Vehicle'), 'Home > Vehicle', 'the wheel changes category without changing the address')
assert.equal(titled('/settings', 'Driving'), 'Home > Driving')
const held = path => categoryFor(path, { nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations })
for (const [path, category] of [['/navigation', 'navigation'], ['/navigation/maps', 'navigation'], ['/theme_maker', 'visual'], ['/controls/page/aol', 'driving'],
  ['/appearance', 'visual'], ['/driving/slc', 'driving'], ['/controls/category/models', 'models'], ['/', ''], ['/system', ''], ['/recordings', '']]) assert.equal(held(path), category, 'the bottom bar places ' + path)
console.log('Breadcrumbs: top-level pages, Controls categories, settings pages and child routes passed')
