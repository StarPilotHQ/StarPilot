import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { compile } from "../web/vendor/vue/vue.esm-browser.js"
globalThis.window = {}
const { CloudProviderPage } = await import("../web/js/cloud-provider.js")
const { ReverseProxySettings } = await import("../web/js/reverse-proxy.js")

compile(CloudProviderPage.template, { decodeEntities: v => v })
compile(ReverseProxySettings.template, { decodeEntities: v => v })

const status = { canSelect: true, revision: 3, selected: "comma", providers: [{ id: "comma", label: "comma" }, { id: "konik", label: "Konik" }] }
const calls = []
const vm = { ...CloudProviderPage.data(), status, mode: "local", unauthorized() {}, call: async body => { calls.push(body) } }
for (const [key, fn] of Object.entries(CloudProviderPage.methods)) if (key !== "call") vm[key] = fn.bind(vm)

vm.select("konik")
assert.equal(vm.pending.id, "konik", "choosing a provider asks first")
assert.equal(vm.selection, "konik")
assert.deepEqual(calls, [], "nothing is sent before confirming")
vm.cancelSelect()
assert.equal(vm.pending, null)
assert.equal(vm.selection, null, "cancel puts the select back")
vm.select("missing")
assert.equal(vm.pending, null, "unknown providers are ignored")

vm.select("konik")
await vm.apply(vm.pending.id)
assert.deepEqual(calls, [{ provider: "konik", revision: 3, confirmed: true }])
assert.equal(vm.pending, null)
assert.equal(vm.busy, false)

assert.match(ReverseProxySettings.template, /<form @submit\.prevent="confirmOpen = true">/, "saving the proxy asks first")
assert.match(ReverseProxySettings.template, /<GxConfirmDialog v-if="confirmOpen"[\s\S]*@confirm="save"/)
for (const name of ["cloud-provider.js", "reverse-proxy.js", "remote-access.js"])
  assert.doesNotMatch(readFileSync(new URL("../web/js/" + name, import.meta.url), "utf8"), /window\.confirm/, name)
console.log("Cloud provider and reverse proxy confirmations passed")
