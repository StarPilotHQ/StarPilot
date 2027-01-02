import assert from "node:assert/strict"
import { SettingsFeed, SettingsPage, SETTINGS_SECTIONS, sentryMonitorStatus } from "../web/js/settings.js"

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
const response = (body, status = 200) => ({ ok: status === 200, status, json: async () => body,
  clone() { return response(body, status) } })

function fixture() {
  const requests = [], states = []
  const timers = new Map()
  let nextTimer = 0
  let unauthorized = 0
  const feed = new SettingsFeed({ publish: (state) => states.push(state), unauthorized: () => { unauthorized++ },
    later: (fn, ms) => { assert.ok([1500, 3000, 4000, 5000, 10000, 15000].includes(ms)); const id = ++nextTimer; timers.set(id, { fn, ms }); return id },
    cancelTimer: (id) => timers.delete(id),
    fetcher: (url, options) => new Promise((resolve) => requests.push({ url, options, resolve })) })
  async function reply(index, body, status = 200) { requests[index].resolve(response(body, status)); await flush() }
  function expire() {
    assert.equal(timers.size, 1)
    const [id, { fn, ms }] = timers.entries().next().value
    assert.equal(ms, 4000)
    timers.delete(id)
    fn()
  }
  function firePoll() {
    const entry = [...timers.entries()].find(([, timer]) => [1500, 5000, 10000, 15000].includes(timer.ms))
    assert.ok(entry)
    timers.delete(entry[0]); entry[1].fn()
  }
  return { feed, requests, states, reply, expire, firePoll, timers, get unauthorized() { return unauthorized } }
}

const lane = { page: "lane", title: "Lane Centering", subtitle: "Saved preference", parked: true, view: "opaque-view",
  rows: [{ revision: "row-1", label: "Enable Lane Centering", value: "Off", available: true, action: true, page: "", confirm: false,
    choices: ["Off", "On"], step: 0, repairValue: "" }] }

// Returning to a visited page renders it immediately, but its old view cannot be edited
// until the server has supplied a fresh snapshot.
{
  const cache = new Map(), requests = [], states = []
  const feed = new SettingsFeed({ cache, publish: state => states.push(state), later: () => 1, cancelTimer: () => {},
    fetcher: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })) })
  feed.start('hub')
  requests[0].resolve(response({ ...lane, page: 'hub' })); await flush()
  feed.load('lane')
  requests[1].resolve(response(lane)); await flush()
  feed.load('hub')
  assert.equal(states.at(-1).status, 'refreshing')
  assert.equal(states.at(-1).data.page, 'hub')
  await feed.preview(0, 1)
  assert.equal(requests.length, 3)
  requests[2].resolve(response({ ...lane, page: 'hub', view: 'fresh' })); await flush()
  assert.equal(states.at(-1).data.view, 'fresh')
  feed.stop()
  feed.start('lane')
  assert.equal(states.at(-1).data.page, 'lane')
  assert.equal(states.at(-1).status, 'refreshing')
  requests[3].resolve(response(lane)); await flush()
  feed.stop()
}

// A slow read of a visited page keeps showing it instead of blanking the screen.
{
  const cache = new Map(), requests = [], states = []
  let expire
  const feed = new SettingsFeed({ cache, publish: state => states.push(state), later: (fn, ms) => { if (ms === 4000) expire = fn; return ms }, cancelTimer: () => {},
    fetcher: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })) })
  feed.start('hub')
  requests[0].resolve(response({ ...lane, page: 'hub' })); await flush()
  feed.load('lane')
  requests[1].resolve(response(lane)); await flush()
  feed.load('hub')
  expire()
  assert.equal(states.at(-1).status, 'ready')
  assert.equal(states.at(-1).data.page, 'hub')
  assert.match(states.at(-1).error, /Reconnecting/)
  feed.stop()
}

const normal = fixture()
normal.feed.start()
assert.equal(normal.requests[0].url, "./api/settings/pages/hub")
await normal.reply(0, { ...lane, page: "hub" })
normal.feed.load("lane")
await normal.reply(1, lane)
normal.feed.preview(0, 1)
assert.equal(normal.requests[2].url, "./api/settings/preview")
assert.deepEqual(JSON.parse(normal.requests[2].options.body), { view: "opaque-view", row: 0, direction: 1 })
await normal.reply(2, { intent: "opaque-intent", question: "Save this preference?", proposed: "On" })
assert.equal(normal.states.at(-1).pending.question, "Save this preference?")
assert.equal(normal.requests.length, 3) // Preview never saves.
normal.feed.confirm()
assert.equal(normal.states.at(-1).pending, null)
assert.equal(normal.states.at(-1).status, "saving")
normal.feed.load("hub") // Back or Refresh cannot supersede a dispatched save with an early stale read.
assert.equal(normal.requests.length, 4)
assert.equal(normal.feed.page, "lane")
assert.deepEqual(JSON.parse(normal.requests[3].options.body), { intent: "opaque-intent", confirmed: true, page: "lane" })
await normal.reply(3, { saved: true })
assert.equal(normal.requests[4].url, "./api/settings/pages/lane?view=opaque-view")
await normal.reply(4, { ...lane, view: "refreshed-view", rows: [{ ...lane.rows[0], value: "On" }] })
assert.equal(normal.states.at(-1).data.rows[0].value, "On")

const immediate = fixture()
immediate.feed.start("lane")
await immediate.reply(0, lane)
immediate.feed.preview(0, 1)
await immediate.reply(1, { intent: "quick-intent", question: "Save?", proposed: "On" })
immediate.feed.confirm()
await immediate.reply(2, { saved: true, page: { ...lane, view: "fresh-view", rows: [{ ...lane.rows[0], value: "On" }] } })
assert.equal(immediate.states.at(-1).status, "ready")
assert.equal(immediate.states.at(-1).data.view, "fresh-view")
assert.equal(immediate.requests.length, 3, "the save response supplies the fresh page without another blocking request")
immediate.feed.stop()

const refreshed = fixture()
refreshed.feed.start("lane")
await refreshed.reply(0, lane)
const keyContext = { state: { data: lane } }
const originalKey = SettingsPage.methods.rowKey.call(keyContext, lane.rows[0], 0)
refreshed.feed.load()
assert.equal(refreshed.states.at(-1).status, "ready")
assert.equal(refreshed.states.at(-1).data, lane)
await refreshed.reply(1, { ...lane, view: "new-view", rows: structuredClone(lane.rows) })
keyContext.state.data = refreshed.states.at(-1).data
assert.equal(SettingsPage.methods.rowKey.call(keyContext, keyContext.state.data.rows[0], 0), originalKey)
refreshed.feed.preview(0, 1)
assert.equal(JSON.parse(refreshed.requests[2].options.body).view, "new-view")
assert.equal(SettingsPage.methods.rowKey.call(keyContext, { ...lane.rows[0], revision: "new-vehicle" }, 0), originalKey)
assert.equal(SettingsPage.methods.rowKey.call(keyContext, { ...lane.rows[0], available: false }, 0), originalKey)
assert.equal(SettingsPage.methods.rowKey.call(keyContext, { ...lane.rows[0], value: "On" }, 0), originalKey)
refreshed.feed.load("torque")
assert.equal(refreshed.states.at(-1).status, "loading")
assert.equal(refreshed.states.at(-1).data, null)
refreshed.feed.stop()

const conflict = fixture()
conflict.feed.start()
await conflict.reply(0, lane)
conflict.feed.preview(0, 1)
await conflict.reply(1, { intent: "expired", question: "Save?" })
conflict.feed.confirm()
await conflict.reply(2, { error: "Changed" }, 409)
assert.equal(conflict.requests[3].url, "./api/settings/pages/hub")
await conflict.reply(3, lane)
assert.match(conflict.states.at(-1).error, /could not be confirmed/)

const stalePreview = fixture()
stalePreview.feed.start("standard/acceleration")
await stalePreview.reply(0, { ...lane, page: "standard/acceleration" })
stalePreview.feed.preview(0, 1)
await stalePreview.reply(1, { error: "Changed" }, 409)
assert.equal(stalePreview.states.at(-1).status, "unavailable")
assert.equal(stalePreview.states.at(-1).data, null)
assert.equal(stalePreview.feed.data, null)
assert.equal(stalePreview.states.at(-1).pending, null)
stalePreview.feed.load()
await stalePreview.reply(2, { ...lane, page: "standard/acceleration", view: "new-source" })
assert.equal(stalePreview.states.at(-1).data.view, "new-source")

const cancel = fixture()
cancel.feed.start()
await cancel.reply(0, lane)
cancel.feed.preview(0, 1)
await cancel.reply(1, { intent: "cancelled", question: "Save?" })
cancel.feed.cancel()
cancel.feed.confirm()
assert.equal(cancel.requests.length, 2)

const late = fixture()
late.feed.start()
late.feed.stop()
late.feed.start()
await late.reply(0, lane)
assert.equal(late.states.at(-1).status, "loading")
await late.reply(1, lane)
late.feed.preview(0, 1)
late.feed.stop() // Navigation or logout unmounts the page.
await late.reply(2, { intent: "stale", question: "Old confirmation" })
assert.equal(late.states.at(-1).status, "idle")
assert.equal(late.states.at(-1).pending, null)

const expired = fixture()
expired.feed.start()
await expired.reply(0, {}, 401)
assert.equal(expired.unauthorized, 1)
assert.equal(expired.states.at(-1).status, "idle")

assert.match(SettingsPage.template, /v-if="state.pending"/)
assert.match(SettingsPage.template, /:disabled="!!state\.error \|\| !row\.available"/)
assert.match(SettingsPage.template, /Local settings are unavailable in preview/)
assert.match(SettingsPage.template, /sentryStatus.detail/)
// Driving Screen Widgets opens the layout editor on its Display tab; target switches go through the router.
assert.match(SettingsPage.template, /:initial-panel="state\.layoutPanel" @target="openLayoutTarget"/)
assert.doesNotMatch(SettingsPage.template, /Use Colors &amp; Layout to arrange widgets and change colors/)
assert.match(SettingsPage.template, /Configure lane-change assistance, signal timing, steering pace and following gap\./)
assert.match(SettingsPage.template, /Adjust acceleration, braking and following for each driving personality\./)
assert.match(SettingsPage.template, /Tune low-speed following and jerk, blending toward Aggressive at higher speeds\./)
const app = (await import('node:fs')).readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8')
assert.match(app, /route\.path === '\/appearance'"[^\n]*initial-page="display"/)
const pageRows = SettingsPage.computed.visibleRows.call({ state: { data: { rows: [
  { label: "SLC", value: "Off", reason: "" }, { label: "Lane Centering", value: "On", reason: "" },
] } } })
assert.deepEqual(pageRows.map(({ index }) => index), [0, 1]) // Keep the original owner row indices.

const developerRows = [{ label: "Use VOACC", value: "Off", reason: "" }, { label: "StarPort", value: "", reason: "", heading: true },
  { label: "Stay on Wi-Fi", value: "On", reason: "" }, { label: "Allow H.265 video", value: "Off", reason: "" }]
const cardsFor = () => {
  const view = { state: { data: { rows: developerRows } }, initialPage: "developer", activeSection: {} }
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  return SettingsPage.computed.rowCards.call(view).map(({ title, entries }) => [title, entries.map(({ index }) => index)])
}
assert.deepEqual(cardsFor(), [["", [0]], ["StarPort", [2, 3]]], "a heading row starts its own card")

// Every Tesla control sits under a heading, so Wheel Controls has no empty first card there. Other pages keep theirs.
const headedCards = (page, control) => {
  const rows = [{ id: "heading:tesla_assign_wheel", label: "Right Scroll Wheel", value: "", reason: "How these work.", heading: true },
    { id: control, label: "Nudge left", value: "Unassigned", reason: "" }]
  const view = { state: { data: { page, rows } }, initialPage: "hub", activeSection: {} }
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  return SettingsPage.computed.rowCards.call(view).map(({ title, desc }) => [title, desc || ""])
}
assert.deepEqual(headedCards("wheel", "tesla_input:right_wheel_left"), [["Right Scroll Wheel", "How these work."]])
assert.deepEqual(headedCards("wheel", "wheel:distance"), [["", ""], ["Right Scroll Wheel", "How these work."]])
assert.deepEqual(headedCards("vehicle", "tesla_input:right_wheel_left").length, 2)

const experimentRows = [{ label: "Stay on Wi-Fi", value: "On", reason: "" }, { key: "heading:experiments", label: "Specific car experiments", value: "", reason: "", heading: true, collapsed: true },
  { label: "Try experimental fixes", value: "Off", reason: "" }]
const experimentCards = (state) => {
  const view = { state: { query: "", data: { rows: experimentRows }, ...state }, initialPage: "developer", activeSection: {} }
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  return SettingsPage.computed.rowCards.call(view).map(({ title, open }) => [title, open])
}
assert.deepEqual(experimentCards({ openCards: null }), [["", true], ["Specific car experiments", true]], "the first collapsible group starts open")
assert.deepEqual(experimentCards({ openCards: [] }), [["", true], ["Specific car experiments", false]])
assert.deepEqual(experimentCards({ openCards: ["heading:experiments"] }), [["", true], ["Specific car experiments", true]])
const toggled = { state: { openCards: [] }, get rowCards() { return [{ key: 'heading:experiments', open: this.state.openCards.includes('heading:experiments') }] } }
SettingsPage.methods.toggleCard.call(toggled, "heading:experiments")
assert.deepEqual(toggled.state.openCards, ["heading:experiments"])
SettingsPage.methods.toggleCard.call(toggled, "heading:experiments")
assert.deepEqual(toggled.state.openCards, [])

const conditional = fixture()
conditional.feed.start()
await conditional.reply(0, { ...lane, page: "hub", rows: [{ label: "Conditional driving modes", page: "conditional",
  value: "Development saved settings", available: true, action: false }] })
conditional.feed.load("conditional")
assert.equal(conditional.requests[1].url, "./api/settings/pages/conditional")
await conditional.reply(1, { ...lane, page: "conditional", rows: [{ ...lane.rows[0], label: "Driving Mode",
  value: "Stock", choices: ["Stock", "Conditional Experimental", "Conditional Chill"] }] })
conditional.feed.preview(0, 1)
await conditional.reply(2, { intent: "mode-once", question: "Save for a later drive?", proposed: "Conditional Experimental" })
assert.equal(conditional.states.at(-1).pending.proposed, "Conditional Experimental")
conditional.feed.stop() // Navigation revokes the pending one-time intent locally.
conditional.feed.confirm()
assert.equal(conditional.requests.length, 3)

const manual = fixture()
manual.feed.start()
await manual.reply(0, { ...lane, page: "hub" })
manual.feed.load("conditional/cem")
await manual.reply(1, { ...lane, page: "conditional/cem", rows: [{ ...lane.rows[0],
  label: "Remember manual choice", value: "Off", reason: "Clears this mode's remembered choice before saving" }] })
manual.feed.preview(0, 1)
await manual.reply(2, { intent: "persist-once", question: "Clear old choice and save?", proposed: "On" })
assert.equal(manual.states.at(-1).pending.proposed, "On")
manual.feed.confirm()
await manual.reply(3, { saved: true })
assert.equal(manual.requests[4].url, "./api/settings/pages/conditional%2Fcem?view=opaque-view")
await manual.reply(4, { ...lane, page: "conditional/cem", rows: [{ ...lane.rows[0],
  label: "Remember manual choice", value: "On" }] })
assert.equal(manual.states.at(-1).data.rows[0].value, "On")

// An ignored AbortSignal must not leave the page loading or replace a fresh view.
const timeout = fixture()
timeout.feed.start()
timeout.expire()
assert.equal(timeout.states.at(-1).status, "unavailable")
assert.match(timeout.states.at(-1).error, /Reconnecting/)
assert.equal(timeout.requests[0].options.signal.aborted, true)
timeout.feed.load("lane")
await timeout.reply(1, { ...lane, view: "new-view" })
await timeout.reply(0, { ...lane, view: "late-view" })
assert.equal(timeout.states.at(-1).data.view, "new-view")
assert.equal(timeout.timers.size, 1)
timeout.feed.stop()

// Losing a save response cannot prove that the already dispatched save failed.
const uncertain = fixture()
uncertain.feed.start()
await uncertain.reply(0, lane)
uncertain.feed.preview(0, 1)
await uncertain.reply(1, { intent: "one-shot", question: "Save?" })
uncertain.feed.confirm()
uncertain.feed.preview(0, 1) // Do not overlap an in-flight save with a new intent.
uncertain.feed.load("slc")
assert.equal(uncertain.requests.length, 3)
uncertain.expire()
assert.match(uncertain.states.at(-1).error, /Checking saved values/)
assert.equal(uncertain.states.at(-1).data, null)
assert.equal(uncertain.requests.length, 3) // Neither retry the POST nor silently read and claim failure.
uncertain.feed.confirm()
assert.equal(uncertain.requests.length, 3)
uncertain.feed.load()
await uncertain.reply(3, { ...lane, rows: [{ ...lane.rows[0], value: "On" }] })
await uncertain.reply(2, { saved: true })
assert.equal(uncertain.requests.length, 4)
assert.equal(uncertain.states.at(-1).data.rows[0].value, "On")

// Awaiting an old credential error body must not revoke a newer session/view.
const staleAccess = fixture()
staleAccess.feed.start()
let finishAccessBody
staleAccess.requests[0].resolve({ ok: false, status: 503,
  clone: () => ({ json: () => new Promise((resolve) => { finishAccessBody = resolve }) }) })
await flush()
staleAccess.feed.stop()
staleAccess.feed.start()
await staleAccess.reply(1, lane)
finishAccessBody({ code: "access_unavailable" })
await flush()
assert.equal(staleAccess.unauthorized, 0)
assert.equal(staleAccess.states.at(-1).data.view, lane.view)

// The same retirement applies when headers arrived but the success body stalls.
const bodyTimeout = fixture()
bodyTimeout.feed.start()
let finishBody
bodyTimeout.requests[0].resolve({ ok: true, status: 200,
  json: () => new Promise((resolve) => { finishBody = resolve }) })
await flush()
bodyTimeout.expire()
bodyTimeout.feed.load("lane")
await bodyTimeout.reply(1, { ...lane, view: "after-body-timeout" })
finishBody(lane)
await flush()
assert.equal(bodyTimeout.states.at(-1).data.view, "after-body-timeout")
assert.equal(bodyTimeout.timers.size, 1)
bodyTimeout.feed.stop()

// An older save's post-error read cannot attach its warning to a different page.
const replacedRead = fixture()
replacedRead.feed.start()
await replacedRead.reply(0, lane)
replacedRead.feed.preview(0, 1)
await replacedRead.reply(1, { intent: "uncertain", question: "Save?" })
replacedRead.feed.confirm()
await replacedRead.reply(2, {}, 409)
assert.equal(replacedRead.requests.length, 4)
replacedRead.feed.load("slc")
await replacedRead.reply(4, { ...lane, page: "slc", view: "new-page" })
await replacedRead.reply(3, lane)
assert.equal(replacedRead.states.at(-1).data.view, "new-page")
assert.equal(replacedRead.states.at(-1).error, "")

// Scalar controls preserve the original one-gesture save through the guarded owner.
const scalar = fixture()
scalar.feed.start("lane")
await scalar.reply(0, lane)
const savingScalar = scalar.feed.previewValue(0, "On")
assert.equal(scalar.states.at(-1).status, "updating")
assert.deepEqual(JSON.parse(scalar.requests[1].options.body), { view: "opaque-view", row: 0, value: "On" })
await scalar.reply(1, { intent: "scalar-once", question: "Save?", proposed: "On" })
assert.equal(scalar.states.some((state) => state.pending !== null), false)
assert.equal(scalar.requests[2].url, "./api/settings/confirm")
await scalar.reply(2, { saved: true })
assert.equal(scalar.states.at(-1).data.view, lane.view) // Keep the familiar rows during refresh.
assert.equal(scalar.states.at(-1).status, "saving")
await scalar.reply(3, { ...lane, view: "scalar-saved", rows: [{ ...lane.rows[0], value: "On" }] })
await savingScalar
assert.equal(scalar.states.at(-1).data.rows[0].value, "On")

const scalarRetired = fixture()
scalarRetired.feed.start("lane")
await scalarRetired.reply(0, lane)
scalarRetired.feed.previewValue(0, "On")
scalarRetired.feed.stop()
await scalarRetired.reply(1, { intent: "retired-scalar", proposed: "On" })
assert.equal(scalarRetired.requests.length, 2) // A hidden control never confirms its late preview.

const scalarRejected = fixture()
scalarRejected.feed.start("lane")
await scalarRejected.reply(0, lane)
scalarRejected.feed.previewValue(0, "On")
await scalarRejected.reply(1, { error: "Unavailable" }, 400)
assert.equal(scalarRejected.requests.length, 2)
assert.equal(scalarRejected.states.at(-1).status, "ready")
assert.equal(scalarRejected.states.at(-1).data.rows[0].value, "Off")

// A fresh parked reading can arrive after the first page response.
const parkedRecovery = fixture()
parkedRecovery.feed.start("lane")
await parkedRecovery.reply(0, { ...lane, parked: false })
assert.equal(parkedRecovery.timers.size, 1)
parkedRecovery.firePoll()
assert.equal(parkedRecovery.requests[1].url, "./api/settings/pages/lane?view=opaque-view")
assert.equal(parkedRecovery.states.at(-1).status, "ready")
assert.equal(parkedRecovery.states.at(-1).data.view, lane.view)
await parkedRecovery.reply(1, { ...lane, view: "fresh-parked" })
assert.equal(parkedRecovery.states.at(-1).data.parked, true)
assert.equal(parkedRecovery.timers.size, 1)
parkedRecovery.feed.stop()

// A background parked read yields to a user action and cannot replace its preview.
const parkedEdit = fixture()
parkedEdit.feed.start("lane")
await parkedEdit.reply(0, { ...lane, parked: false })
parkedEdit.firePoll()
parkedEdit.feed.preview(0, 1)
assert.equal(parkedEdit.requests[1].options.signal.aborted, true)
assert.equal(parkedEdit.requests[2].url, "./api/settings/preview")
await parkedEdit.reply(2, { intent: "edit", question: "Save?" })
await parkedEdit.reply(1, { ...lane, view: "stale-background" })
assert.equal(parkedEdit.states.at(-1).pending.intent, "edit")
assert.equal(parkedEdit.states.at(-1).data.view, lane.view)
assert.equal(parkedEdit.timers.size, 0)
parkedEdit.feed.cancel()
assert.equal(parkedEdit.timers.size, 1)
parkedEdit.feed.stop()
assert.equal(parkedEdit.timers.size, 0)

const parkedTimeout = fixture()
parkedTimeout.feed.start("lane")
await parkedTimeout.reply(0, { ...lane, parked: false })
parkedTimeout.firePoll()
parkedTimeout.expire()
assert.equal(parkedTimeout.states.at(-1).status, "ready")
assert.equal(parkedTimeout.states.at(-1).data.view, lane.view)
assert.match(parkedTimeout.states.at(-1).error, /Reconnecting/)
assert.equal(parkedTimeout.timers.size, 1)
parkedTimeout.feed.stop()

const wheelSection = SETTINGS_SECTIONS.find((section) => section.id === "wheel")
assert.equal(wheelSection.label, "Wheel Controls")
assert.deepEqual(wheelSection.pages, ["wheel"])
const wheelFeed = fixture()
wheelFeed.feed.start("wheel")
assert.equal(wheelFeed.requests[0].url, "./api/settings/pages/wheel")
wheelFeed.feed.stop()

const sentryLive = fixture()
sentryLive.feed.start("sentry")
const sentryPage = { ...lane, page: "sentry", parked: true, subtitle: "Arming · 82s" }
await sentryLive.reply(0, sentryPage)
sentryLive.firePoll()
assert.equal(sentryLive.states.at(-1).status, "ready")
await sentryLive.reply(1, { ...sentryPage, subtitle: "Arming · 81s" })
assert.equal(sentryLive.states.at(-1).data.subtitle, "Arming · 81s")
sentryLive.firePoll()
sentryLive.feed.preview(0, 1)
assert.equal(sentryLive.requests[2].options.signal.aborted, true)
await sentryLive.reply(3, { intent: "sentry-edit", question: "Save?" })
await sentryLive.reply(2, { ...sentryPage, subtitle: "Monitoring motion" })
assert.equal(sentryLive.states.at(-1).pending.intent, "sentry-edit")
assert.equal(sentryLive.states.at(-1).data.subtitle, "Arming · 81s")
sentryLive.feed.cancel()
sentryLive.firePoll()
sentryLive.expire()
assert.match(sentryLive.states.at(-1).data.subtitle, /unavailable/)
assert.equal(sentryLive.states.at(-1).data.rows, sentryPage.rows)
sentryLive.feed.stop()
assert.equal(sentryLive.timers.size, 0)

const htmlStates = []
const htmlFeed = new SettingsFeed({ publish: state => htmlStates.push(state),
  fetcher: async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError("Unexpected token '<'") } }),
  later: () => 1, cancelTimer: () => {} })
htmlFeed.start("aol")
await flush()
assert.equal(htmlStates.at(-1).status, "unavailable")
assert.equal(htmlStates.at(-1).data, null)
assert.equal(htmlStates.at(-1).error, "Galaxy could not load settings. Refresh to reconnect.")
htmlFeed.stop()

const sections = (await import('../web/js/settings.js')).SETTINGS_SECTIONS
assert(!sections.some(section => section.id === 'developer'))
assert.equal(sections.at(-1).id, 'connections')
assert.equal(sections.at(-1).label, 'Connections')
assert(!sections.some(section => section.id === 'localization'))
assert(sections.find(section => section.id === 'device').pages.includes('localization'))
assert(sections.find(section => section.id === 'connections').pages.includes('starport_options'))
assert(!sections.find(section => section.id === 'longitudinal').pages.includes('driving_options'))
assert.match(SettingsPage.template, /state.data\?\.page === 'data'/)

for (const subtitle of ["Off: Motion monitoring is disabled.", "Not armed: Battery is low or its charge cannot be checked.", "Not armed: The car is on or the device is shutting down."]) {
  assert.equal(sentryMonitorStatus({ subtitle }).label, "Disarmed")
  assert.equal(sentryMonitorStatus({ subtitle }).detail, subtitle)
}
const armingStatus = sentryMonitorStatus({ subtitle: "Arming · 82s: Monitoring begins after 90 seconds parked." })
assert.equal(armingStatus.tone, "warning")
assert.equal(armingStatus.label, "Arming · 82s")
const armedStatus = { subtitle: "Monitoring motion: Watching for movement while parked." }
assert.equal(sentryMonitorStatus(armedStatus).label, "Armed")
assert.equal(sentryMonitorStatus(armedStatus, "Connection lost").label, "Status unavailable")
assert.equal(sentryMonitorStatus({ subtitle: "Waiting for monitor: The monitor has not responded recently." }).label, "Status unavailable")
assert.equal(sentryMonitorStatus({ subtitle: "Motion monitor status is unavailable. Reconnecting automatically…" }).label, "Status unavailable")
assert.equal(sentryMonitorStatus(null).label, "Status unavailable")
assert.equal(sentryMonitorStatus({ subtitle: 42 }).label, "Status unavailable")

// Vehicle-specific controls must remain reachable from the actual section filter.
const vehicleHub = {
  initialPage: "hub",
  activeSection: SETTINGS_SECTIONS.find(section => section.id === "lateral"),
  state: { query: "", data: { page: "hub", rows: [
    { label: "Always On Lateral", page: "aol", available: true },
    { label: "Vehicle Settings", page: "vehicle", available: true },
  ] } },
}
const vehicleLinks = SettingsPage.computed.visibleRows.call(vehicleHub)
assert.deepEqual(vehicleLinks.map(entry => entry.row.page), ["aol"])
assert.equal(vehicleLinks[0].index, 0, "navigation must retain the server row index")
const vehicleSection = SettingsPage.computed.activeSection.call({
  sections: SETTINGS_SECTIONS, state: { developerOpen: false, data: { page: "vehicle" } },
})
assert.equal(vehicleSection.id, "vehicle", "Vehicle Settings belongs to the dedicated Toggles tab")
for (const advancedMode of [false, true]) {
  const noFingerprint = {
    sections: SETTINGS_SECTIONS, activeSection: vehicleSection, vehicleSection: true, advancedMode,
    state: { pageLevels: { vehicle: [] }, data: { page: "vehicle", levels: [], rows: [], vehicleIdentified: false } },
    selectSection() { assert.fail("Vehicle selection must not navigate away") },
    feed: { load() { assert.fail("Vehicle selection must not return to the hub") } },
  }
  noFingerprint.visibleSections = SettingsPage.computed.visibleSections.call(noFingerprint)
  assert.ok(noFingerprint.visibleSections.includes(vehicleSection))
  SettingsPage.methods.ensureVisibleSelection.call(noFingerprint)
}
const brakeRows = SettingsPage.computed.visibleRows.call({
  initialPage: "hub", activeSection: vehicleSection,
  state: { query: "", data: { page: "vehicle", rows: [
    { label: "Disengage AOL on Brake", choices: ["Off", "On"], value: "Off", available: true },
  ] } },
})
assert.equal(brakeRows[0].row.label, "Disengage AOL on Brake")

// Browser settings cancel device polling and never require a device request.
{
  const { feed, requests, timers, reply } = fixture()
  feed.active = true
  const loading = feed.load('browser_preferences')
  assert.equal(requests[0].url, './api/settings/mode')
  await reply(0, { mode: 'simple' })
  await loading
  assert.equal(feed.data.page, 'browser_preferences')
  assert.equal(requests.length, 1)
  feed.scheduleParkedRefresh()
  assert.equal(timers.size, 0)
  const device = SETTINGS_SECTIONS.find(section => section.id === "device")
  const rows = SettingsPage.computed.visibleRows.call({initialPage:'hub', activeSection:device, state:{query:'', data:{page:'hub',rows:[]}}})
  assert.deepEqual(rows.map(({row})=>row.page), ['power','recording','browser_preferences','localization','developer'])
  feed.stop()
}


for (const page of ["aggressive", "standard", "relaxed"]) {
  const name = page[0].toUpperCase() + page.slice(1)
  for (const preset of ["StarPilot Default", "Close", "Custom"]) {
    const rows = [{ id: name + "Boost", label: "End to End Boost Strength" },
      { id: name + "Follow" }, { id: name + "FollowHigh" }, { id: name + "JerkSpeed" },
      { label: "Following", heading: true }, { id: "profile:" + page + ":following", value: preset }]
    if (preset === "Custom") rows.push({ id: "profile:" + page + ":following:0" })
    const view = { state: { data: { page, rows } }, initialPage: page, activeSection: {} }
    view.visibleRows = SettingsPage.computed.visibleRows.call(view)
    const cards = SettingsPage.computed.rowCards.call(view)
    assert.deepEqual(cards.map(card => card.entries.map(entry => entry.index)),
      [[0], preset === "StarPilot Default" ? [5, 1, 2] : preset === "Custom" ? [5, 6] : [5]])
    assert.equal(cards[0].jerkLink, true)
    view.state.jerkOpen = true
    const [jerk] = SettingsPage.computed.rowCards.call(view)
    assert.equal(jerk.title, "Jerk settings")
    assert.deepEqual(jerk.entries.map(entry => entry.index), [3])
    assert.equal(SettingsPage.methods.navigateBack.call(view), true)
    assert.equal(view.state.jerkOpen, false)
  }
}

// Returning to the settings tab refreshes immediately and removes the listener on stop.
{
  const listeners = new Map()
  globalThis.document = { hidden: false, addEventListener: (name, fn) => listeners.set(name, fn),
    removeEventListener: name => listeners.delete(name) }
  const { feed, requests, reply } = fixture()
  const loading = feed.start('lane')
  await reply(0, { page: 'lane', rows: [], view: 'a' })
  await loading
  document.hidden = true
  listeners.get('visibilitychange')()
  assert.equal(requests.length, 1)
  document.hidden = false
  listeners.get('visibilitychange')()
  assert.equal(requests.length, 2)
  feed.stop()
  assert.equal(listeners.has('visibilitychange'), false)
  delete globalThis.document
}

// A settings page other than the hub refreshes every 5 s, the motion monitor every 1.5 s, and a hidden page waits.
{
  const { feed, requests, timers, reply, firePoll } = fixture()
  const delays = () => [...timers.values()].map(timer => timer.ms)
  const loading = feed.start('lane')
  await reply(0, { page: 'lane', title: 'Lane', rows: [], view: 'a' })
  await loading
  assert.deepEqual(delays(), [5000])
  globalThis.document = { hidden: true }
  firePoll()
  assert.equal(requests.length, 1)
  assert.deepEqual(delays(), [5000])
  globalThis.document = { hidden: false }
  firePoll()
  assert.equal(requests.length, 2)
  delete globalThis.document
  feed.stop()
  globalThis.__galaxyBluetooth = true
  const second = fixture()
  const slow = second.feed.start('lane')
  await second.reply(0, { page: 'lane', title: 'Lane', rows: [], view: 'b' })
  await slow
  assert.deepEqual([...second.timers.values()].map(timer => timer.ms), [15000])
  second.feed.stop()
  delete globalThis.__galaxyBluetooth
  const third = fixture()
  const sentry = third.feed.start('sentry')
  await third.reply(0, { page: 'sentry', title: 'Sentry', subtitle: 'Monitoring motion', rows: [], view: 'c' })
  await sentry
  assert.deepEqual([...third.timers.values()].map(timer => timer.ms), [1500])
  third.feed.stop()
}

// A refresh names the held view, and an unchanged reply keeps the page already shown.
{
  const { feed, requests, states, reply, firePoll } = fixture()
  const loading = feed.start('lane')
  assert.equal(requests[0].url, './api/settings/pages/lane')
  await reply(0, { page: 'lane', title: 'Lane', rows: [], view: 'a' })
  await loading
  const shown = feed.data
  firePoll()
  assert.equal(requests[1].url, './api/settings/pages/lane?view=a')
  await reply(1, { page: 'lane', unchanged: true, view: 'a' })
  assert.equal(feed.data, shown)
  assert.equal(states.at(-1).status, 'ready')
  assert.equal(states.at(-1).data, shown)
  firePoll()
  await reply(2, { page: 'lane', unchanged: true, view: 'other' })
  assert.equal(feed.data, shown)
  firePoll()
  await reply(3, { page: 'lane', title: 'Lane', rows: [], view: 'b' })
  assert.equal(feed.data.view, 'b')
  feed.stop()
}

// Sentry opens on the two primary switches. Grouping must preserve the device's edit indices.
{
  const rows = ['enabled', 'live', 'sensitivity', 'warning', 'person_score', 'growth', 'duration', 'vehicle_score',
    'vehicle_growth', 'obstruction_delay', 'threshold', 'vehicle', 'obstruction', 'cabin', 'approach', 'linger', 'impact']
    .map(key => ({ id: 'sentry:' + key, available: true, value: 'On' }))
  const view = { state: { data: { page: 'sentry', rows }, openCards: null }, initialPage: 'sentry', activeSection: {} }
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  const groups = () => SettingsPage.computed.rowCards.call(view)
  assert.deepEqual(groups().filter(card => card.open).map(card => card.title), ['Parked monitoring', 'Enhanced Sentry'])
  assert.deepEqual(groups().flatMap(card => card.entries.map(entry => entry.index)).sort((a, b) => a - b), rows.map((_, i) => i))
  view.state.openCards = ['group:people']
  assert.deepEqual(groups().filter(card => card.open).map(card => card.title), ['Parked monitoring', 'Enhanced Sentry', 'People'])
  assert.deepEqual(groups().find(card => card.title === 'People').entries.map(entry => entry.index), [14, 15, 4, 5, 6])
  const panels = () => SettingsPage.computed.settingsPanels.call({ state: view.state, rowCards: groups() })
    .filter(panel => panel.visible).map(panel => panel.sections.map(section => section.key))
  // Movement settings sit under Enhanced Sentry while it is on.
  const basic = ['group:monitor', 'group:motion']
  assert.deepEqual(panels(), [['group:monitor'], ['group:enhanced', 'group:people', 'group:vehicles', 'group:movement', 'group:recording']])
  rows[1].value = 'Off'
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  assert.deepEqual(panels(), [basic, ['group:enhanced']])
  rows[0].value = 'Off'
  view.visibleRows = SettingsPage.computed.visibleRows.call(view)
  assert.deepEqual(panels(), [['group:monitor']])
}
