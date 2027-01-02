import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { SentryEventsFeed, SentryEventsPage, validSentryEvents, timeline, ago } from '../web/js/sentry.js'
import { clipFragment, clipLayout } from '../web/js/clip-stream.js'
import { SentryPlayer } from '../web/js/sentry-player.js'
import { CamerasPage } from '../web/js/cameras.js'
import { SettingsPage } from '../web/js/settings.js'
const cameraTools = JSON.parse(readFileSync(new URL('../web/data/catalog.json', import.meta.url), 'utf8'))
  .tools.find(tool => tool.path === '/controls/category/cameras').children

const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve() }
const eventId = 'a'.repeat(32)
const inventory = { schemaVersion: 1, source: 'local', scanIncomplete: false, capacity: 512,
  events: [{ eventId, kind: 'warning', systemTimeMs: 1_700_000_000_000 }] }
assert.equal(validSentryEvents(inventory), true)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], images: ['wide', 'cabin'] }] }), true)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], images: ['../../secret'] }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], kind: 'armed' }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], kind: 'battery', voltage: 120, cutoff: 118 }] }), true)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], kind: 'battery' }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], voltage: 120, cutoff: 118 }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], path: '/secret' }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [inventory.events[0], inventory.events[0]] }), false)
assert.equal(validSentryEvents({ ...inventory, source: 'remote' }), false)
assert.match(SentryEventsPage.template, /device clock and may be inaccurate/)
assert.deepEqual(timeline([{ eventId: 'a', systemTimeMs: 1 }, { eventId: 'b', systemTimeMs: 3 }]).map(event => event.eventId), ['b', 'a'])
assert.equal(ago(0, 30_000), 'just now')
assert.equal(ago(0, 3 * 3600_000), '3h ago')
assert.equal(ago(0, 2 * 86400_000), '2d ago')
const stepper = { dates: ['2026-12-13', '2026-12-10', '2026-12-07'], stripDate: '2026-12-11' }
assert.equal(SentryEventsPage.computed.older.call(stepper), '2026-12-10')
assert.equal(SentryEventsPage.computed.newer.call(stepper), '2026-12-13')
assert.equal(SentryEventsPage.computed.older.call({ ...stepper, stripDate: '2026-12-07' }), '')
assert.match(SentryEventsPage.template, /<BalancedImage[^>]*imageUrl\(event, camera\(event\)\)/)
assert.equal(SentryEventsPage.methods.imageUrl({ eventId }, 'cabin'), './api/sentry/image/' + eventId + '/cabin')
assert.doesNotMatch(SentryEventsPage.template, /v-html|deleteEvent|Download/)
assert.doesNotMatch(CamerasPage.template, /MenuTile v-for="tool in tools"/)
assert.match(SentryEventsPage.template, /gx-tabs gx-segmented.*aria-label="Sentry views"/)
assert.match(SentryEventsPage.template, /@sentry-status="monitor = \$event"/)
const paths = []
const tabPage = { initialTab: 'events', go: path => paths.push(path) }
SentryEventsPage.methods.selectTab.call(tabPage, 'events')
SentryEventsPage.methods.selectTab.call(tabPage, 'settings')
tabPage.initialTab = 'settings'
SentryEventsPage.methods.selectTab.call(tabPage, 'events')
assert.deepEqual(paths, ['/cameras/sentry-settings', '/cameras/events'])
for (const section of ["events", "settings"]) assert.match(SentryEventsPage.template, new RegExp(`id="sentry-panel-${section}"`))
assert.match(SettingsPage.template, /id="sentry-panel-alerts"/)
assert.match(SettingsPage.template, /<SentryNotifications/)
assert.match(cameraTools.find(tool => tool.path === "/cameras/events").description, /View motion events/)
const app = readFileSync(new URL('../web/js/app.js', import.meta.url), 'utf8')
assert.match(app, /sentryPage.*\/cameras\/events[^>]*\/cameras\/sentry-settings/)
assert.match(app, /:initial-tab="route.path === '\/cameras\/events' \? 'events' : 'settings'"/)

function fixture() {
  const requests = [], states = [], timers = new Map()
  let next = 0, revoked = 0
  const feed = new SentryEventsFeed({ publish: (state) => states.push(state), unauthorized: () => revoked++,
    fetcher: (url, options) => new Promise((resolve) => requests.push({ url, options, resolve })),
    later: (fn, ms) => { timers.set(++next, { fn, ms }); return next }, cancelTimer: (id) => timers.delete(id) })
  async function reply(index, body, code = 200) {
    requests[index].resolve({ status: code, ok: code === 200, json: async () => body })
    await flush()
  }
  return { feed, requests, states, timers, reply, get revoked() { return revoked } }
}
const normal = fixture()
normal.feed.start()
assert.equal(normal.requests[0].url, './api/sentry/events')
assert.equal(normal.requests[0].options.credentials, 'same-origin')
await normal.reply(0, inventory)
assert.equal(normal.feed.status, 'ready')
await flush()
assert.equal(normal.requests.length, 1, 'no repeated storage scan without manual refresh')
normal.feed.load()
await normal.reply(1, { ...inventory, events: [] })
assert.equal(normal.feed.data.events.length, 0)
normal.feed.stop()
assert.equal(normal.feed.data, null)

const auth = fixture()
auth.feed.start()
await auth.reply(0, { code: 'setup_required' }, 503)
assert.equal(auth.revoked, 1)
assert.equal(auth.feed.data, null)
const loggedOut = fixture()
loggedOut.feed.start()
await loggedOut.reply(0, {}, 401)
assert.equal(loggedOut.revoked, 1)
const unavailable = fixture()
unavailable.feed.start()
await unavailable.reply(0, { code: 'backend_unavailable' }, 503)
assert.equal(unavailable.revoked, 0)
assert.equal(unavailable.feed.status, 'unavailable')

const timedOut = fixture()
timedOut.feed.start()
assert.deepEqual([...timedOut.timers.values()].map((timer) => timer.ms), [10000, 4000])
const [timeoutId, timeout] = [...timedOut.timers.entries()].find(([, timer]) => timer.ms === 4000)
timedOut.timers.delete(timeoutId)
timeout.fn()
assert.equal(timedOut.feed.status, 'unavailable')
timedOut.feed.load()
assert.equal(timedOut.requests.length, 2)
await timedOut.reply(1, inventory)
await timedOut.reply(0, { ...inventory, events: [] })
assert.equal(timedOut.feed.data.events.length, 1)

const lateBody = fixture()
lateBody.feed.start()
let resolveBody
lateBody.requests[0].resolve({ status: 200, ok: true, json: () => new Promise((resolve) => { resolveBody = resolve }) })
await flush()
lateBody.feed.stop()
lateBody.feed.start()
await lateBody.reply(1, inventory)
resolveBody({ ...inventory, events: [] })
await flush()
assert.equal(lateBody.feed.data.events.length, 1)

const priorDocument = globalThis.document
const listeners = new Map()
globalThis.document = { hidden: true, addEventListener: (name, cb) => listeners.set(name, cb),
  removeEventListener: (name, cb) => { if (listeners.get(name) === cb) listeners.delete(name) } }
const page = { mode: 'local', $data: { status: 'idle', data: null, error: '' }, unauthorized() { throw new Error('revoked') } }
SentryEventsPage.created.call(page)
const pending = []
page.feed.fetcher = (url, options) => new Promise((resolve) => pending.push({ url, options, resolve }))
SentryEventsPage.mounted.call(page)
assert.equal(pending.length, 0)
document.hidden = false
listeners.get('visibilitychange')()
assert.equal(pending.length, 1)
page.initialTab = "settings"
SentryEventsPage.watch.initialTab.call(page)
assert.equal(page.$data.status, 'idle')
page.initialTab = "events"
SentryEventsPage.watch.initialTab.call(page)
assert.equal(pending.length, 2)
document.hidden = true
listeners.get('visibilitychange')()
assert.equal(page.$data.data, null)
SentryEventsPage.beforeUnmount.call(page)
assert.equal(listeners.size, 0)
globalThis.document = priorDocument

assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], personAgeMs: 10000, clip: true }] }), true)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], personAgeMs: 10001 }] }), false)
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], clip: '/private' }] }), false)
for (const trigger of ['approach', 'linger', 'impact', 'vehicle', 'obstruction']) {
  assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], trigger }] }), true)
}
assert.equal(validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], trigger: 'unknown' }] }), false)

const validEvidence = fields => validSentryEvents({ ...inventory, events: [{ ...inventory.events[0], ...fields }] })
assert.equal(validEvidence({ protected: true, media: { wide: 'mp4', cabin: 'h264' }, peakMg: 210 }), true)
for (const fields of [{ protected: 1 }, { media: { rear: 'mp4' } }, { media: { wide: '../file' } },
                      { vehicleAgeMs: 10001 }, { peakMg: -1 }, { nearSeconds: 1.2 }]) {
  assert.equal(validEvidence(fields), false)
}
assert.match(SentryEventsPage.template, /Cause unknown/)
assert.doesNotMatch(SentryEventsPage.template, /vehicle impact|collision detected/i)

// A clip still being recorded says so, per camera, until its file is saved.
assert.equal(validEvidence({ recording: ['wide', 'cabin'] }), true)
for (const recording of [true, ['rear'], ['wide', 'wide']]) assert.equal(validEvidence({ recording }), false)
assert.equal(SentryEventsPage.methods.recordingLabel({ recording: ['wide', 'cabin'] }), 'Recording clip…')
assert.equal(SentryEventsPage.methods.recordingLabel({ recording: ['cabin'], media: { wide: 'mp4' } }), 'Cabin clip still recording…')

// One play button opens the camera on show, or the first saved one.
const clipEvent = { eventId, media: { wide: 'mp4', cabin: 'mp4' }, images: ['wide', 'cabin'] }
const player = { cameras: { [eventId]: 'cabin' }, camera: SentryEventsPage.methods.camera }
SentryEventsPage.methods.play.call(player, clipEvent)
assert.equal(player.playing.camera, 'cabin')
SentryEventsPage.methods.play.call(player, { ...clipEvent, media: { wide: 'mp4', cabin: 'h264' } })
assert.equal(player.playing.camera, 'wide')
assert.deepEqual(SentryEventsPage.methods.rawClips({ media: { wide: 'mp4', cabin: 'h264' } }), ['cabin'])
assert.match(app, /<SentryEventsPage[^>]*:remote="!authState.localAccess"/)

const viewer = fields => Object.assign({ ...SentryPlayer.data.call({ initialCamera: 'wide' }), event: clipEvent, $refs: {}, $emit() {}, unauthorized() {} }, SentryPlayer.methods, fields)
const local = viewer({ remote: false })
local.start()
assert.equal(local.src, './api/sentry/video/' + eventId + '/wide')
let cleared = 0
local.$refs.video = { pause() {}, removeAttribute: name => { assert.equal(name, 'src'); cleared++ }, load() {} }
local.choose('cabin')
assert.equal(cleared, 1, 'switching cameras stops the previous download')
assert.equal(local.src, './api/sentry/video/' + eventId + '/cabin')
const before = local.generation
local.start()
assert.notEqual(local.generation, before, 'trying again rebuilds the video even at the same address')
assert.match(SentryPlayer.template, /<video[^>]*:key="generation"/)

// Away from home the clip comes over the video channel and no tunnel address is used.
const asked = []
const away = viewer({ remote: true, connect: async () => ({ sentry: async (...args) => {
  asked.push(args.slice(0, 3))
  return new Response(new Uint8Array(4), { status: 200, headers: { 'X-Footage-Size': '4' } })
} }) })
await away.start()
assert.deepEqual(asked, [[eventId, 'wide', 0]])
assert.match(away.src, /^blob:/)
URL.revokeObjectURL(away.src)
const gone = viewer({ remote: true, connect: async () => { throw new Error('No route') } })
await gone.start()
assert.equal(gone.error, 'No route')
assert.equal(gone.src, '')

// A clip arriving over the video channel is cut into one-second fragments at keyframes, with every byte of video intact.
const clipBytes = Uint8Array.from(atob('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'), char => char.charCodeAt(0))
const layout = clipLayout(clipBytes)
assert.equal(layout.codec, 'avc1.64001f')
assert.equal(layout.duration, 45 / 20)
assert.deepEqual(layout.fragments.map(({ start, end }) => [start, end]), [[0, 1], [1, 2], [2, 2.25]])
assert.equal(layout.fragments.at(-1).to, clipBytes.length)
layout.fragments.forEach((fragment, i) => {
  assert.equal(fragment.keys[0], true, 'each fragment can be decoded on its own')
  if (i) assert.equal(fragment.from, layout.fragments[i - 1].to)
  const bytes = clipFragment(clipBytes, fragment), moof = new DataView(bytes.buffer).getUint32(0)
  assert.deepEqual(bytes.subarray(moof + 8), clipBytes.subarray(fragment.from, fragment.to))
})
assert.equal(clipLayout(clipBytes.subarray(0, 200)), null, 'waits for the whole header')
assert.equal(clipLayout(new Uint8Array(64)), null, 'an unreadable file falls back to loading it whole')
