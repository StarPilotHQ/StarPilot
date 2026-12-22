import assert from 'node:assert/strict'
import { ToyotaToolsPage } from '../web/js/toyota-tools.js'

const page = { alive: true, generation: 0, controller: null, timer: null, unauthorized: null, state: { data: null, error: '', busy: false } }
let resolve
globalThis.fetch = () => new Promise(done => { resolve = done })
const reply = { ok: true, status: 200, json: async () => ({ version: 1, visible: true, keys: [] }) }

const poll = ToyotaToolsPage.methods.request.call(page)
assert.equal(page.state.busy, false, 'a background refresh leaves the controls enabled')
resolve(reply); await poll

const action = ToyotaToolsPage.methods.request.call(page, { action: 'lock', value: true })
assert.equal(page.state.busy, true, 'an action disables the controls until it finishes')
resolve(reply); await action
assert.equal(page.state.busy, false)
console.log('Toyota Tools: background refresh does not disable controls; actions do')
