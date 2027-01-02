import assert from "node:assert/strict"
import { test } from "node:test"
import { ZeroGPage } from "../web/js/zerog.js"
import * as appearance from "../web/js/starboard.js"

function page() {
  const vm = ZeroGPage.data()
  for (const [k, fn] of Object.entries(ZeroGPage.methods)) vm[k] = fn.bind(vm)
  for (const [k, get] of Object.entries(ZeroGPage.computed)) Object.defineProperty(vm, k, { get })
  vm.state = { parked: true, sources: [{ id: "one", host: "github", project: "owner/ZeroG", branch: "main", packages: [] }], installed: [], revision: "1" }
  return vm
}

test("Framework requirements gate installation independently of vehicle matching", () => {
  const vm = page()
  const pkg = { vehicles: [], minZeroG: "1.10.0", needsZeroGUpdate: true }
  assert.equal(vm.available(pkg), true)
  assert.equal(vm.installable(pkg), false)
  assert.equal(vm.installable({ ...pkg, needsZeroGUpdate: false }), true)
  assert.equal(vm.installable({ vehicles: ["another car"] }), false)
  assert.equal(vm.installable({ vehicles: [] }), true)
})

test("Module support uses the source host and repo, never an author-supplied URL", () => {
  const vm = page()
  const source = vm.state.sources[0]
  const pkg = { source: source.id, id: "demo", author: "unknown", url: "https://invalid/" }
  assert.equal(vm.projectLink(pkg), "https://github.com/owner/ZeroG")
  assert.equal(vm.issueTracker(pkg), "")
  source.issuesEnabled = true
  assert.equal(vm.issueTracker(pkg), "https://github.com/owner/ZeroG/issues")
  Object.assign(source, { host: "gitlab", project: "group/team/modules" })
  assert.equal(vm.issueTracker(pkg), "https://gitlab.com/group/team/modules/-/issues")
  pkg.issues = true
  source.issuesEnabled = false
  assert.equal(vm.issueTracker(pkg), "")
  delete source.issuesEnabled
  assert.equal(vm.issueTracker(pkg), "https://gitlab.com/group/team/modules/-/issues")
  source.host = "local"
  assert.equal(vm.issueTracker(pkg), "")
  assert.equal(vm.issueTracker({source: "retired"}), "")
})

test("Confirm adds the exact repository and branch shown during review", async () => {
  const vm = page()
  const source = { host: "github", project: "owner/custom-repo", branch: "release/one", commit: "a".repeat(40) }
  vm.refText = " owner/custom-repo "
  vm.requestState = async (action, args) => {
    assert.equal(action, "inspect")
    assert.equal(args.ref, source.project)
    return { source }
  }
  await vm.find()
  assert.equal(vm.pending.access.repo, "github.com/" + source.project)
  assert.equal(vm.pending.trusted, false)
  vm.pending.trusted = true
  vm.run = (action, args) => {
    assert.equal(action, "add")
    assert.equal(args.ref, "owner/custom-repo@release/one")
    assert.equal(args.trust, "github.com/owner/custom-repo@" + source.commit + "#")
  }
  vm.confirm()
})

test("Leaving the page stops a batch before the next source", async t => {
  const vm = page()
  let release
  const sent = []
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    sent.push(JSON.parse(opts.body).action)
    if (sent.length === 1) await new Promise(resolve => { release = resolve })
    return Response.json({ ...vm.state, revision: "2" })
  })
  const pending = vm.run("refreshAll")
  ZeroGPage.beforeUnmount?.call(vm)
  release()
  await pending
  assert.deepEqual(sent, ["refreshStore"])
  assert.equal(vm.state.revision, "1")
})

test("A dropped connection releases the page without replaying a write", async t => {
  const vm = page()
  const requests = []
  t.mock.method(globalThis, "fetch", async (url, options) => {
    requests.push(options.method)
    if (options.method === "POST") throw new TypeError("Failed to fetch")
    return Response.json(vm.state)
  })
  await vm.run("checkpoint")
  assert.equal(vm.busy, "")
  assert.match(vm.error, /reload/i)
  assert.equal(vm.locked, true)
  await vm.run()
  assert.equal(vm.locked, false)
  assert.deepEqual(requests, ["POST", undefined])
})

test("A slow reply cannot strand an update check or trigger more requests", async t => {
  const vm = page()
  const timers = []
  let sent = 0
  t.mock.method(globalThis, "setTimeout", (fn, ms) => { timers.push({fn, ms}) })
  t.mock.method(globalThis, "fetch", () => { sent++; return new Promise(() => {}) })
  const pending = vm.run("refreshAll")
  assert.equal(timers.length, 1)
  assert.ok(timers[0].ms >= 8000)
  timers[0].fn()
  await pending
  assert.equal(sent, 1)
  assert.equal(vm.busy, "")
  assert.match(vm.error, /reload/i)
})

test("A Prime download limit stops the batch and preserves the warning", async t => {
  const vm = page()
  const error = "ZeroG reached today’s 8 MiB Prime download limit."
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ error, code: "zerog_network" }, { status: 409 }))
  await vm.run("refreshAll")
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(vm.error, error)
  assert.equal(vm.state.revision, "1")
  assert.equal(vm.busy, "")
})

test("A source error preserves the last revision and does not hide later updates", async t => {
  const vm = page()
  vm.state.sources.push({ id: "two", host: "gitlab", project: "other/ZeroG", branch: "main", packages: [] })
  const sent = []
  t.mock.method(globalThis, "fetch", async (_, options) => {
    const body = JSON.parse(options.body)
    sent.push([body.action, body.source, body.revision])
    if (body.source === "one") return Response.json({ error: "Unavailable" }, { status: 409 })
    return Response.json({ ...vm.state, revision: body.source ? "3" : "2" })
  })
  await vm.run("refreshAll")
  assert.deepEqual(sent, [["refreshStore", undefined, "1"], ["refresh", "one", "2"], ["refresh", "two", "2"]])
  assert.equal(vm.state.revision, "3")
  assert.match(vm.message, /Checked 2 of 3/)
  assert.match(vm.error, /owner\/ZeroG/)
})

test("Repeated package names stay distinct, searchable and in natural order", () => {
  const vm = page()
  const item = { id: "tile", name: "Tile 2", author: "Author", version: "1", vehicles: [], kind: "Theme" }
  vm.state.sources[0].packages = [item, { ...item, name: "Tile 10", id: "tile-ten" }]
  vm.state.sources.push({ id: "two", host: "gitlab", project: "other/ZeroG", branch: "beta", packages: [item] })
  vm.state.installed = [{ ...item, version: "0", source: "two" }]
  assert.deepEqual(vm.rows.map(p => vm.key(p)), ["one/tile", "two/tile", "one/tile-ten"])
  assert.ok(vm.duplicates.has(item.name))
  assert.deepEqual(vm.updates.map(p => vm.key(p)), ["two/tile"])
  vm.search = "tile-ten"
  assert.deepEqual(vm.rows.map(p => vm.key(p)), ["one/tile-ten"])
  vm.search = "gitlab.com/other/ZeroG@beta"
  assert.deepEqual(vm.rows.map(p => vm.key(p)), ["two/tile"])
})

test("Browse defaults to unique devices, with weekly growth and natural name sorting", () => {
  const vm = page()
  const pkg = { author: "Author", vehicles: [], kind: "Theme", categories: ["Themes"] }
  vm.state.sources[0].packages = [
    { ...pkg, id: "b", name: "Tile 10", activeDevices: 12, weeklyChange: -1 },
    { ...pkg, id: "a", name: "Tile 2", activeDevices: 12, weeklyChange: 3 },
    { ...pkg, id: "d", name: "Zoom", activeDevices: 5, weeklyChange: 4 },
    { ...pkg, id: "c", name: "New" },
  ]
  const ids = () => vm.rows.map(p => p.id).join("")
  assert.equal(ids(), "abdc")
  assert.equal(vm.usageLabel(vm.rows[0]), "12 devices · 30 days")
  vm.order = "trending"
  assert.equal(ids(), "dacb")
  assert.equal(vm.usageLabel(vm.rows[0]), "+4 devices vs last week")
  assert.equal(vm.usageLabel(vm.rows[3]), "-1 device vs last week")
  assert.equal(vm.usageLabel({ weeklyChange: 0 }), "No change vs last week")
  vm.search = "tile"
  assert.equal(ids(), "ab")
  vm.search = ""
  vm.order = "name"
  assert.equal(ids(), "cabd")
  vm.state.installed = vm.packages
  vm.order = "popular"
  vm.tab = "Installed"
  assert.equal(ids(), "cabd")
  vm.tab = "Updates"
  vm.state.installed = vm.packages.map(p => ({ ...p, version: "older" }))
  assert.equal(ids(), "cabd")
})

test("Category counts follow the visible catalog, without duplicating packages or hiding an empty selection", () => {
  const vm = page()
  const base = { author: "Author", vehicles: [], kind: "Port", name: "Panel", categories: ["Widgets", "Vehicle Specific"] }
  vm.state.sources[0].packages = [
    { ...base, id: "a" }, { ...base, id: "b", name: "Map", categories: ["Widgets"] },
    { ...base, id: "c", categories: ["Navigation"], channel: "beta" },
  ]
  vm.state.sources.push({ id: "two", packages: [{ ...base, id: "a", kind: "Theme", categories: ["Themes"] }] })
  assert.deepEqual(vm.categories, [["Widgets", 2], ["Navigation", 1], ["Themes", 1], ["Vehicle Specific", 1]])
  assert.equal(vm.rows.length, 4)
  vm.limit = 96
  vm.chooseCategory("Vehicle Specific")
  assert.equal(vm.limit, vm.pageSize)
  assert.deepEqual(vm.rows.map(p => vm.key(p)), ["one/a"])
  vm.search = "map"
  assert.deepEqual(vm.categories, [["Widgets", 1], ["Vehicle Specific", 0]])
  assert.equal(vm.rows.length, 0)
  vm.chooseCategory("")
  assert.equal(vm.rows.length, 1)
  vm.search = "vehicle specific"
  assert.equal(vm.rows.length, 1)
  vm.search = ""
  vm.sourceFilter = "one"
  assert.deepEqual(vm.categories, [["Widgets", 2], ["Navigation", 1], ["Vehicle Specific", 1]])
  vm.filter = "Theme"
  assert.equal(vm.rows.length, 0)
  vm.chooseCategory("Widgets")
  vm.open("Installed")
  assert.equal(vm.category, "")
  vm.open("Browse")
  assert.equal(vm.rows.length, 4)
})

test("Browse shows every channel and a branch choice stays within the same repo and package", () => {
  const vm = page()
  const main = vm.state.sources[0]
  const item = { id: "tile", name: "Tile", version: "1.0.0", vehicles: [], changes: [], url: "https://example.com/main" }
  const next = { ...item, version: "1.1.0", channel: "beta", url: "https://example.com/next" }
  main.packages = [item]
  vm.state.sources.push(
    { ...main, id: "two", branch: "testing", packages: [next, { ...next, id: "other" }] },
    { ...main, id: "three", host: "gitlab" },
    { ...main, id: "four", project: "other/ZeroG" },
  )
  vm.state.installed = [{ ...item, source: "one" }, { ...item, source: "two", enabled: true }]
  assert.equal(vm.rows.length, 5)
  assert.deepEqual(vm.updates.map(p => vm.key(p)), ["two/tile"])
  vm.sourceFilter = "one"
  vm.selected = "one/tile"
  assert.deepEqual(vm.branches.map(p => p.source), ["one", "two"])
  vm.shareLink = item.url
  vm.$nextTick = () => {}
  vm.details(vm.branches[1])
  assert.equal(vm.shareLink, "")
  assert.equal(vm.current.version, next.version)
  vm.pending = vm.proposal("install", vm.current)
  assert.equal(vm.pending.args.source, "two")
  assert.equal(vm.pending.access.branch, "testing")
  vm.pending.trusted = true
  assert.equal(vm.approved, false)
  vm.pending.risk = true
  assert.equal(vm.approved, true)
  assert.ok(vm.review(next.url + "#zerog=testing"))
  assert.equal(vm.selected, "two/tile")
})

const style = { setProperty(key, value) { this[key] = value }, removeProperty(key) { delete this[key] } }
globalThis.document = { documentElement: { style, dataset: {} } }

test("Catalog colors and Galaxy panels can arrive in either order", async t => {
  let resolve
  t.mock.method(globalThis, "fetch", () => new Promise(done => { resolve = done }))
  const loading = appearance.loadStarBoard()
  appearance.applyStarBoard("#112233")
  resolve(Response.json({ accent: "#445566", surfaces: ["galaxy.home"] }))
  await loading
  assert.equal(style["--starboard-accent"], "#112233")
  assert.deepEqual(appearance.moduleSurfaces.value, ["galaxy.home"])
  const failed = appearance.loadStarBoard()
  resolve(Response.json({ error: "Busy" }, { status: 503 }))
  await failed
  assert.equal(style["--starboard-accent"], "#112233")
  const late = appearance.loadStarBoard()
  appearance.clearStarBoard()
  resolve(Response.json({ accent: "#445566", surfaces: ["galaxy.home"] }))
  await late
  assert.equal(style["--starboard-accent"], undefined)
  assert.deepEqual(appearance.moduleSurfaces.value, [])
})

test("Last radar report belongs to the running version only", () => {
  const vm = page()
  const radarReport = { status: "blocked", reason: "CAN ID conflict" }
  const pkg = { id: "receiver", source: "one", name: "Receiver", manifest: "v1", enabled: true, radarReport }
  vm.state.installed.push(pkg)
  vm.selected = vm.key(pkg)
  vm.tab = "Installed"
  assert.equal(vm.radarReport, radarReport)
  vm.state.sources[0].packages.push({ ...pkg, manifest: "v2" })
  vm.tab = "Browse"
  assert.equal(vm.radarReport, null)
  vm.tab = "Installed"
  pkg.enabled = false
  assert.equal(vm.radarReport, null)
  vm.selected = null
  assert.equal(vm.radarReport, null)
})

test("An extension without the Experimental badge still needs code and risk approval", () => {
  const vm = page()
  const pkg = { id: "panel", source: "one", manifest: "1".repeat(64), changes: [], experimental: false, port: { extension: {} } }
  vm.pending = vm.proposal("install", pkg)
  assert.equal(vm.pending.warning, "Runs code on your device.")
  vm.pending.trusted = vm.pending.approved = true
  assert.equal(vm.approved, false)
  vm.pending.risk = true
  assert.equal(vm.approved, true)
  const args = vm.approvalFor(vm.pending)
  assert.equal(args.risk, true)
  assert.equal(args.extension, pkg.manifest)
  assert.equal(args.experimental, undefined)
  assert.equal(vm.releaseWarning({ ...pkg, experimental: true }), "Experimental.")
  assert.equal(vm.releaseWarning({ kind: "Theme", experimental: false }), "")
})

test("One review binds all owners and extra approvals to the exact plan", async () => {
  const vm = page()
  const source = vm.state.sources[0]
  source.commit = "1".repeat(40)
  source.packages = ["first", "second"].map((id, i) => ({ id, name: id, version: "1.0.0", changes: [], experimental: !!i,
    manifest: String(i).repeat(64), port: i ? { extension: {} } : null }))
  const packages = vm.packages
  vm.toggleQueue(packages[1])
  assert.equal(vm.queue.length, 1)
  vm.requestState = async (action, { requests }) => {
    assert.equal(action, "plan")
    assert.deepEqual(requests, [{ source: "one", id: "second" }])
    return { packages, signature: "reviewed", merge: [] }
  }
  await vm.reviewQueue()
  assert.equal(vm.error, "")
  const [first, second] = vm.pending.review
  first.trusted = second.trusted = second.approved = true
  let sent
  vm.run = (action, args) => { sent = { action, args } }
  vm.confirm()
  assert.equal(sent, undefined)
  second.risk = true
  vm.confirm()
  assert.equal(sent.action, "apply")
  assert.equal(sent.args.signature, "reviewed")
  assert.match(sent.args.approvals[0].trust, /#first$/)
  assert.equal(sent.args.approvals[1].extension, packages[1].manifest)
})

test("Collections exclude private modules, uploads and settings and reject a changed package", () => {
  const vm = page()
  vm.state.sources.push({ id: "two", host: "github", project: "private/repo", private: true, packages: [] },
    { id: "three", host: "local", project: "local/upload", packages: [] })
  vm.state.installed = vm.state.sources.map(({ id }) => ({ id, source: id, enabled: true, manifest: "a".repeat(64), settingValues: { test: true } }))
  vm.shareSetup()
  assert.deepEqual(JSON.parse(vm.collection).packages, [["github.com/owner/ZeroG@main", "one", "a".repeat(64)]])
  vm.state.sources[0].packages.push({ id: "one", manifest: "b".repeat(64) })
  vm.openCollection(vm.collection)
  assert.match(vm.error, /exact versions/)
})

test("Catalog refresh cannot silently drop or replace part of the queue", () => {
  const vm = page()
  vm.state.sources[0].packages = ["first", "second"].map(id => ({ id, name: id, manifest: id }))
  for (const pkg of vm.packages) vm.toggleQueue(pkg)
  vm.reviewChanges = () => assert.fail("A changed selection cannot be submitted")
  vm.state.sources[0].packages[0].manifest = "other"
  vm.reviewQueue()
  assert.match(vm.error, /first changed/)
  vm.toggleQueue(vm.queue[0])
  vm.state.sources[0].packages.pop()
  vm.reviewQueue()
  assert.match(vm.error, /second changed/)
})

test("A partial catalog refresh identifies the unavailable repo on open and during Check all", async () => {
  const vm = page()
  vm.requestState = async action => action === "refreshStore"
    ? { ...vm.state, featuredFailures: ["owner/other"], message: "Couldn’t check owner/other." }
    : { ...vm.state, storeDue: true, featuredFailures: [], message: "" }
  await vm.run()
  assert.match(vm.message, /owner\/other/)
  await vm.run("refreshAll")
  assert.match(vm.message, /Checked 1 of 2/)
  assert.match(vm.error, /owner\/other/)
})

test("Review spells out read-only head tracking access", () => {
  const vm = page()
  assert.equal(vm.accessLabel({ access: ["display", "head_pose"] }), "display, Head position and rotation (read-only)")
  assert.equal(vm.accessLabel({ access: [] }), "No optional APIs")
})
