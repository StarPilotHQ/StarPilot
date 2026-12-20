import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { NAV, primaryTab } from '../web/js/bottom-nav.js'
import { CONTROL_CATEGORIES } from '../web/js/settings.js'

assert.deepEqual(NAV.map(item => item.name), ['Home', 'Controls', 'Navigation', 'Updates', 'Routes'])
for (const [path, index] of [['/', 0], ['/settings', 1], ['/controls/category/navigation', 1], ['/navigation/maps', 1], ['/navigation/setup', 1], ['/navigation', 2], ['/system', 3], ['/recordings/segment', 4]]) {
  assert.equal(primaryTab(path), index, path)
}
assert.deepEqual(CONTROL_CATEGORIES.find(item => item.id === "navigation").tools, ["/navigation/maps", "/navigation/setup"])
const app = readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../web/css/galaxy.css', import.meta.url), 'utf8')
assert.match(app, /class="gx-nav-section gx-nav-section--controls"/)
assert.match(app, /NAV\.filter\(item => item\.path !== '\/settings'\)/)
assert.match(app, /v-for="category in CONTROL_CATEGORIES"[^\n]*active:controlsCategory === category\.id/)
assert.doesNotMatch(css, /\.gx-nav-section--controls\s*\{[^}]*display:\s*none/)
console.log('Destination and settings navigation use their respective primary tabs')
