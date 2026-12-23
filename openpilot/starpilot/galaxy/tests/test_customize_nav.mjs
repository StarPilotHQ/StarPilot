import assert from 'node:assert/strict'
globalThis.localStorage = { getItem: () => null, setItem() {} }
const { compile } = await import('../web/vendor/vue/vue.esm-browser.js')
const { CustomizeNav } = await import('../web/js/customize-nav.js')
compile(CustomizeNav.template, { decodeEntities: value => value })
const choices = [{ path: '/a', group: 'Main' }, { path: '/b', group: 'Cameras' }, { path: '/c', group: 'Main' }]
assert.deepEqual(CustomizeNav.computed.groups.call({ choices }).map(group => [group.name, group.items.map(item => item.path)]),
  [['Main', ['/a', '/c']], ['Cameras', ['/b']]], 'each section has one header')
console.log('Customize shortcuts: pages grouped by section')
