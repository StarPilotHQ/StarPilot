import { ConnectionLogs } from "../web/js/local-access.js"
import assert from 'node:assert/strict'
import { compile } from '../web/vendor/vue/vue.esm-browser.js'
import { NetworksPage, validNetworks } from '../web/js/networks.js'
const network = (uuid, name, extra = {}) => ({ uuid, name, autoJoin: true, whileDriving: true, connected: false, metered: 'Auto', signal: null, ...extra })
const first = '11111111-1111-4111-8111-111111111111', second = '22222222-2222-4222-8222-222222222222'
const value = { version: 1, editable: true, prefer: 'wifi', order: ['wifi', 'cellular', 'bluetooth'], pauseHotspot: true, cellular: { enabled: true, connected: true, type: 'lte', operator: 'Carrier' },
  link: { link: 'wifi', changedAt: 0, changes: 0 }, networks: [network(first, 'Home', { connected: true }), network(second, 'Phone', { signal: 60 })] }
assert.equal(validNetworks(value), true)
assert.equal(validNetworks({ ...value, prefer: 'both' }), false)
assert.equal(validNetworks({ ...value, order: ['wifi', 'cellular'] }), false)
assert.equal(validNetworks({ ...value, order: ['wifi', 'wifi', 'bluetooth'] }), false)
assert.equal(validNetworks({ ...value, networks: [{ ...value.networks[0], metered: 'Sometimes' }] }), false)
compile(NetworksPage.template, { decodeEntities: text => text })
assert.ok(NetworksPage.template.includes('<GalaxyHotspot'))
assert.ok(NetworksPage.template.includes('<GxDialog v-if="joinOpen"'))
for (const label of ['Cellular data', 'Priority', 'Join while StarPort is on', 'Pause Galaxy hotspot while joining Wi-Fi'])
  assert.ok(NetworksPage.template.includes(label), label)
function instance() {
  const vm = { ...NetworksPage.data(), mode: 'local', unauthorized() {} }
  for (const [name, fn] of Object.entries(NetworksPage.methods)) vm[name] = fn.bind(vm)
  return vm
}
const vm = instance()
vm.active = true
vm.adopt(value)
assert.equal(vm.signalText(value.networks[0]), 'Connected')
assert.equal(vm.signalText(value.networks[1]), 'In range, signal 60%')
assert.equal(vm.networkSummary(value.networks[0]), 'Connected · Auto-join')
assert.equal(vm.isOpen(value.networks[0]), false)
vm.toggleNetwork(first)
assert.equal(vm.isOpen(value.networks[0]), true)
vm.toggleNetwork(first)
assert.equal(vm.isOpen(value.networks[0]), false)
const sent = []
globalThis.fetch = async (_url, options) => { sent.push(options?.body ? JSON.parse(options.body) : null); return { ok: true, json: async () => value } }
await vm.move(1, -1)
assert.deepEqual(sent.at(-1), { action: 'order', uuids: [second, first] })
assert.equal(vm.move(0, -1), undefined)
const delays = [], realTimeout = globalThis.setTimeout
globalThis.setTimeout = (fn, ms, ...rest) => { delays.push(ms); return realTimeout(fn, ms, ...rest) }
await vm.moveUplink(2, -1)
globalThis.setTimeout = realTimeout
assert.ok(delays.includes(60000), 'ranking Wi-Fi first can join a network, so it gets the long timeout')
assert.deepEqual(sent.at(-1), { action: 'uplinks', order: ['wifi', 'bluetooth', 'cellular'] })
assert.equal(vm.moveUplink(2, 1), undefined)
assert.equal(vm.uplinkDetail('wifi'), 'Connected to Home.')
assert.match(vm.uplinkDetail('bluetooth'), /^Off/)
await vm.setNetwork(value.networks[1], 'whileDriving', false)
assert.deepEqual(sent.at(-1), { action: 'network', uuid: second, setting: 'whileDriving', value: false })
await vm.openScan()
assert.equal(vm.adding, true)
assert.deepEqual(sent.at(-1), { action: 'scan' })
await vm.selectAvailable({ ssid: 'Cafe', signal: 75, security: 'open' })
assert.deepEqual(sent.at(-1), { action: 'join', ssid: 'Cafe', password: '' })
vm.selectAvailable({ ssid: 'Office', signal: 80, security: 'wpa' })
assert.equal(vm.joiningSsid, 'Office')
vm.joinPassword = 'my-wifi-password'
await vm.submitJoin()
assert.deepEqual(sent.at(-1), { action: 'join', ssid: 'Office', password: 'my-wifi-password', hidden: false })
assert.equal(vm.joiningSsid, '')
const sentBeforeForget = sent.length
assert.equal(await vm.forgetSaved(value.networks[0]), false)
assert.equal(sent.length, sentBeforeForget)
await vm.forgetSaved(value.networks[0])
assert.deepEqual(sent.at(-1), { action: 'forget', uuid: value.networks[0].uuid })
assert.equal(vm.forgetUuid, null)
assert.equal(validNetworks({ ...value, lastJoin: { ssid: 'Office', state: 'joining', error: '' } }), true)
assert.equal(validNetworks({ ...value, lastJoin: { ssid: 'Office', state: 'maybe', error: '' } }), false)
vm.adopt({ ...value, lastJoin: { ssid: 'Office', state: 'joining', error: '' } })
vm.joining = vm.snapshot.lastJoin.state === 'joining'
const sentWhileJoining = sent.length
assert.equal(await vm.send({ action: 'scan' }), false)
assert.equal(sent.length, sentWhileJoining)
vm.joining = false
vm.adopt({ ...value, editable: false })
const before = sent.length
assert.equal(await vm.send({ action: 'cellular', value: false }), false)
assert.equal(sent.length, before)
const companion = { protocol: 1, enabled: true, connected: true, active: true, bytes: 13212672 }
globalThis.fetch = async url => ({ ok: true, json: async () => String(url).includes('companion') ? companion : String(url).includes('bluetooth/pan') ? null : value })
await vm.refresh()
const phoneDetail = () => NetworksPage.computed.phoneDetail.call({
  ...vm,
  panActive: NetworksPage.computed.panActive.call(vm),
  panReady: NetworksPage.computed.panReady.call(vm),
  panWaiting: NetworksPage.computed.panWaiting.call(vm),
  panWaitingText: NetworksPage.computed.panWaitingText.call(vm),
  panRole: NetworksPage.computed.panRole.call(vm),
})
assert.equal(phoneDetail(), "Active · Android companion · 12.6 MB of the phone's mobile data today")
vm.phone = { ...companion, active: false }
assert.match(phoneDetail(), /^Ready · Android companion\./)
vm.phone = { ...companion, connected: false }
assert.equal(phoneDetail(), '')
vm.pan = { version: 1, enabled: true, address: 'AA:BB:CC:DD:EE:FF', state: 'active', connected: true, internetOk: true, carryingDefault: true, errorCode: null }
assert.equal(phoneDetail(), 'Active · iPhone Bluetooth hotspot')
vm.pan = { version: 1, enabled: true, address: 'AA:BB:CC:DD:EE:FF', state: 'connected', connected: true, internetOk: true, carryingDefault: false, errorCode: null }
assert.match(phoneDetail(), /^Ready · iPhone Bluetooth hotspot\. The comma uses it only when Wi-Fi and Cellular have no internet\.$/)
vm.pan = { version: 1, enabled: true, address: 'AA:BB:CC:DD:EE:FF', state: 'standby', connected: false, internetOk: false, carryingDefault: false, errorCode: null, detail: 'Standing by; Wi-Fi is in use.' }
assert.equal(vm.panStatusText({ address: 'AA:BB:CC:DD:EE:FF' }), 'Standing by · Standing by; Wi-Fi is in use.')
assert.match(phoneDetail(), /^Standing by · iPhone Bluetooth hotspot\./)
vm.snapshot = { ...vm.snapshot, order: ['bluetooth', 'wifi', 'cellular'] }
assert.equal(NetworksPage.computed.panRole.call(vm), 'The comma uses it first whenever the iPhone is nearby.')
vm.snapshot = { ...vm.snapshot, order: ['wifi', 'bluetooth', 'cellular'] }
assert.equal(NetworksPage.computed.panRole.call(vm), 'The comma uses it only when Wi-Fi has no internet.')
vm.snapshot = { ...vm.snapshot, order: value.order }
vm.pan = { version: 1, enabled: true, address: 'AA:BB:CC:DD:EE:FF', state: 'error', connected: false, internetOk: false, carryingDefault: false, errorCode: 'hotspot_unavailable' }
assert.match(phoneDetail(), /^Waiting for hotspot/)
vm.phone = companion
assert.match(phoneDetail(), /^Active · Android companion · 12\.6 MB.*Waiting for hotspot/)
vm.pan = null
vm.busy = false
globalThis.fetch = async url => String(url).includes('companion') || String(url).includes('bluetooth/pan')
  ? { ok: false, status: 500, json: async () => ({ error: 'down' }) } : { ok: true, json: async () => value }
await vm.refresh()
assert.equal(vm.phone, null)
assert.equal(vm.pan, null)
assert.equal(vm.error, '')
assert.ok(NetworksPage.template.includes('Internet from Android app'))
assert.ok(NetworksPage.template.includes('Internet from iPhone hotspot'))
assert.ok(NetworksPage.template.includes("panAction(isPanPeer(phone) ? 'disable' : 'enable'"))
vm.stop()
assert.equal(vm.phone, null)
assert.equal(vm.pan, null)

assert.equal(NetworksPage.components.ConnectionLogs, ConnectionLogs)
assert.ok(NetworksPage.template.includes("<ConnectionLogs v-if=\"mode === 'local'\" panel"))

// Bluetooth hotspot: one toggle per paired iPhone, and a plain answer when the comma can't do it.
{
  const page = instance()
  Object.defineProperties(page, Object.fromEntries(['panPhones', 'panUnsupported'].map(key => [key, { get: () => NetworksPage.computed[key].call(page) }])))
  page.active = true
  const iphone = { address: 'AA:BB:CC:00:00:02', name: 'iPhone (204)' }
  page.pan = { version: 1, enabled: false, address: '', state: 'disabled', parked: true, supported: false, phones: [iphone] }
  assert.ok(NetworksPage.template.includes('aria-label="Bluetooth hotspot"'))
  assert.deepEqual(page.panPhones, [iphone])
  assert.equal(page.panStatusText(iphone), 'Not supported on this comma.')
  page.pan = { ...page.pan, enabled: true, address: iphone.address, state: 'error', errorCode: 'unsupported' }
  assert.match(page.panStatusText(iphone), /AGNOS update/)
  assert.equal(NetworksPage.computed.panWaitingText.call(page), 'Bluetooth hotspot is not supported on this comma.')
  const calls = []
  globalThis.fetch = async (url, options) => {
    calls.push([url, JSON.parse(options.body)])
    return { ok: true, json: async () => ({ version: 1, enabled: false, address: '', state: 'disabled', parked: true, supported: true,
      connected: false, internetOk: false, carryingDefault: false, interface: '', errorCode: null }) }
  }
  assert.equal(await page.panAction('disable'), true)
  assert.deepEqual(calls, [['./api/bluetooth/pan', { operation: 'disable' }]])
  // The hotspot reply carries no phone list; the page keeps the one it had.
  assert.deepEqual(page.pan.phones, [iphone])
  assert.equal(page.panStatusText(iphone).startsWith('Uses iPhone data'), true)
  globalThis.fetch = async () => ({ ok: false, status: 409, json: async () => ({ error: 'refused', code: 'park_required' }) })
  assert.equal(await page.panAction('enable', { address: iphone.address }), false)
  assert.equal(page.panError, 'Park before turning on the Bluetooth hotspot.')
  page.stop()
}

{
  const page = instance()
  page.active = true
  let reply
  globalThis.fetch = () => new Promise(resolve => { reply = resolve })
  const request = page.panAction('disable')
  page.stop()
  page.active = true
  reply({ ok: true, json: async () => ({ version: 1, enabled: false }) })
  assert.equal(await request, false)
  assert.equal(page.pan, null)
  page.stop()
}
