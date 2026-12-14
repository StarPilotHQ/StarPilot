import assert from "node:assert/strict"
import { FavoritesFeed, FavoritesPage } from "../web/js/favorites.js"
import { NavigationPage, validNavigation, sameSnapshot } from "../web/js/navigation.js"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"

for (const page of [FavoritesPage, NavigationPage]) {
  assert.equal(typeof compile(page.template, { decodeEntities: raw => raw }), "function")
}
const key = "__starpilot_controller_action__:set_speed"
const slot = { key, label: "Speed", value: 35, show_onroad: false, enabled: false }
const empty = { key: null, label: "", show_onroad: false, enabled: false }
const feed = new FavoritesFeed({ publish() {} })
feed.data = { editable: true, slots: [slot, empty, empty], options: [
  { key, label: "Speed", alphaLong: true }, { key: "bookmark", label: "Bookmark", available: false },
] }
feed.run = body => body.slots
assert.equal(feed.update(1, { key }), undefined)
assert.equal(feed.update(0, { value: 50 }), undefined)
assert.equal(feed.update(0, { enabled: true }), undefined)
assert.equal(feed.update(0, { show_onroad: true }), undefined)
assert.deepEqual(feed.update(1, { key: "bookmark" })[0], slot)
assert.equal(feed.update(0, { key: null })[0].key, null)
assert.equal(feed.update(0, { key: "bookmark" })[0].key, "bookmark")
feed.data.options[0].alphaLong = false
assert.equal(feed.update(1, { key })[1].key, key)

const state = { enabled: true, isMetric: false, hasKey: true, destination: null, favorites: [],
  status: "noDestination", instruction: null, route: [], revision: "a", turnSlowdownPercent: 50 }
assert(validNavigation({ ...state, slowdownAlphaLong: true }))
assert(!validNavigation({ ...state, slowdownAlphaLong: "true" }))
assert(!sameSnapshot(state, { ...state, slowdownAlphaLong: true }))
const nav = { available: true, data: { ...state, slowdownAlphaLong: true }, slowdownDraft: 70,
  reportSave() { throw new Error("Locked turn slowdown must not be submitted") } }
await NavigationPage.methods.saveSlowdown.call(nav)
NavigationPage.watch["data.slowdownAlphaLong"].call(nav, true)
assert.equal(nav.slowdownDraft, null)
nav.data = { ...state, slowdownUnavailable: true }
nav.slowdownDraft = 60
await NavigationPage.methods.saveSlowdown.call(nav)
