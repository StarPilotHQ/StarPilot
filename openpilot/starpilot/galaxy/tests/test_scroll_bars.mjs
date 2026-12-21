import assert from 'node:assert/strict'
import { createScrollBars, scrollBarsBlocked } from '../web/js/scroll-bars.js'

const document = { querySelector: selector => {
  assert.doesNotMatch(selector, /focus/, 'a clicked navigation button must not block scrolling')
  return null
} }
assert.equal(scrollBarsBlocked({ drawerOpen: true, navPinned: true }, document), false, 'a pinned drawer does not block scrolling')
assert.equal(scrollBarsBlocked({ drawerOpen: true, navPinned: false }, document), true, 'an open overlay drawer keeps the bars visible')
assert.equal(scrollBarsBlocked({ drawerOpen: false, navPinned: false }, { querySelector: () => ({}) }), true, 'an open search or category list keeps the bars visible')

const bars = createScrollBars()
let hidden = false
const scroll = (y, blocked = false) => { hidden = bars.scroll(y, blocked, hidden); return hidden }
assert.equal(scroll(30), true, 'scrolling down hides the bars')
assert.equal(scroll(25), true, 'small movement does not cause flicker')
assert.equal(scroll(17), false, 'the bars appear at the top')
assert.equal(scroll(60), true)
assert.equal(scroll(45), false, 'scrolling up shows the bars away from the top')
assert.equal(scroll(100, true), false, 'an open menu keeps the bars visible')
assert.equal(scroll(105), false, 'closing a menu does not cause a jump')
assert.equal(scroll(115), true, 'scrolling resumes after a menu closes')
bars.reset(200)
assert.equal(scroll(195), true, 'resetting the anchor prevents a route change from being treated as a scroll')
assert.equal(scroll(180), false)
console.log('Galaxy navigation bars follow page scrolling')
