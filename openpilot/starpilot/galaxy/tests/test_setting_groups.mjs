import assert from 'node:assert/strict'
import { groupSettings, settingBrief, settingParent } from '../web/js/setting-groups.js'

const row = (id, value = 'Off', extra = {}) => ({ id, label: id || 'Status', value, available: true, ...extra })
const hidden = (page, rows) => rows.filter((_, index) => settingParent(page, rows, index)?.hidden).map(({ id, label }) => id || label)
const cards = (page, rows) => groupSettings(page, rows, rows.map((item, index) => ({ row: item, index, visible: true })))
  .map(({ title, entries }) => [title, entries.map(entry => entry.row.id || entry.row.label)])

// A switch hides only its own settings, and only at its exact off value.
const display = value => [row('StarPilotDisplayPreferencesEnabled', value), row('ScreenBrightness', 'Auto'), row('CameraView', 'Standard')]
assert.deepEqual(hidden('display', display('Off')), ['ScreenBrightness'])
assert.deepEqual(hidden('display', display('On')), [])
assert.deepEqual(hidden('display', display('Invalid saved choice')), [])
assert.deepEqual(hidden('power', [row('power:enabled', 'Stock'), row('power:hours', '30')]), ['power:hours'])
assert.deepEqual(hidden('display', [row('DisableBorderAnimations', 'On'), row('ReduceBorderAnimations')]), ['ReduceBorderAnimations'])
assert.deepEqual(hidden('unknown', display('Off')), [])
assert.deepEqual(hidden(undefined, [{ label: 'SLC', value: 'Off' }]), [])

// Speed limit sources stay, and unnamed offset rows follow the offsets.
const offsets = [row('', 'Fixed speed ranges', { label: 'Offset policy', available: false }), row('slc:offset:1', '0', { reason: 'Adds.' }),
  row('', 'Zero offset', { label: '99 mph and above', available: false })]
assert.deepEqual(hidden('slc', [row('SpeedLimitController'), row('SLCPriority1', 'Vision'), ...offsets]), ['Offset policy', 'slc:offset:1', '99 mph and above'])
// Invalid offsets block the switch, so the reset that repairs them must stay reachable while it is Off.
assert.deepEqual(hidden('slc', [row('SpeedLimitController', 'Off', { available: false }), row('slc:offset:1', 'Invalid', { available: false }), row('slc_reset', '')]), ['slc:offset:1'])
assert.deepEqual(hidden('slc', [row('SpeedLimitController'), row('SLCConfirmation', 'Invalid', { repairValue: 'Both' })]), [])

assert.deepEqual(cards('slc', [row('SpeedLimitController'), row('ShowSpeedLimits'), row('SLCPriority1'), ...offsets]), [
  ['Speed Limit Signs', ['ShowSpeedLimits']], ['Speed Limit Control', ['SpeedLimitController']], ['Sources', ['SLCPriority1']],
  ['Offsets', ['Offset policy', 'slc:offset:1', '99 mph and above']]])
// Every row keeps its device index, and one Galaxy doesn't know yet stays beside its neighbor.
const unknown = [row('TurnOffCommaScreen'), row('BrandNewSetting'), row('OnroadScreenOffMinutes', '0'), row('CameraView')]
assert.deepEqual(cards('display', unknown), [['Screen Sleep', ['TurnOffCommaScreen', 'BrandNewSetting', 'OnroadScreenOffMinutes']],
  ['Driving Screen & Indicators', ['CameraView']]])
const placed = groupSettings('display', unknown, unknown.map((item, index) => ({ row: item, index, visible: true }))).flatMap(card => card.entries)
assert.ok(placed.every(({ row: item, index }) => unknown[index] === item))
// The device's own headings win.
assert.equal(groupSettings('display', [row('heading:x', '', { heading: true })], []), null)

assert.equal(settingBrief(row('SLCOnEngage')), true)
assert.equal(settingBrief(row('SLCOnEngage', 'Off', { available: false })), false, 'a blocked row shows its whole reason')
assert.equal(settingBrief(row('WarningImmediateVolume')), false, 'safety text is never folded away')
