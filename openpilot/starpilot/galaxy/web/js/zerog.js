import { ModulePanels } from "./zerog-panels.js"
import { route } from "./route-state.js"
import { applyStarBoard, loadStarBoard, moduleSurfaces } from "./starboard.js"
import { requestJson } from "./startup.js"
import { switchRow } from "./galaxy-setting-row.js"
import { GxNotice } from "./notice.js"
import { GxDialog } from "./dialog.js"

export const StarBoardPreview = {
  props: { pkg: Object, tile: Boolean, save: Function, locked: Boolean },
  computed: {
    styles() { return this.pkg.starboard.styles },
    uid() { return "sb-" + this.pkg.source + "-" + this.pkg.id },
    selected() {
      const name = this.pkg.settingValues?.sbStyle
      return this.styles.find(s => s.name === name) || this.styles[0]
    },
    colors() {
      const pick = key => {
        const v = this.pkg.settingValues?.[key]
        return v === "Leave unchanged" ? {} : this.styles.find(s => s.name === v) || this.selected
      }
      const palette = pick("sbPanels").palette || {}
      const road = pick("sbRoad").roadColors?.large || {}
      const widgets = pick("sbWidgets").widgetColors?.large || {}
      return { fill: palette.cardFill || "#11141A", text: palette.text || "#FFFFFF", edge: palette.cardBorder || "#CFD7E3",
        number: widgets.current_speed?.text || palette.text || "#FFFFFF", path: road.path || "#30FF9C",
        stripe: road.pathEdge || "#85FFAD", line: road.laneLines || "#FFFFFF" }
    },
  },
  methods: {
    select(style) {
      const index = this.pkg.settings.findIndex(s => s.id === "sbStyle")
      if (index >= 0 && !this.locked) this.save(index, style.name)
    },
  },
  template: `
    <div class="zg-board" :class="{ 'zg-board--tile': tile }">
      <svg viewBox="0 0 640 248" role="img" :aria-label="selected.name + ' color preview'" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient :id="uid+'-sky'" x2="0" y2="1">
            <stop stop-color="#0D1026"/><stop offset=".66" :stop-color="colors.fill"/><stop offset="1" :stop-color="colors.number"/>
          </linearGradient>
          <radialGradient :id="uid+'-mist'">
            <stop :stop-color="colors.number" stop-opacity=".55"/><stop offset="1" :stop-color="colors.path" stop-opacity="0"/>
          </radialGradient>
          <linearGradient :id="uid+'-track'" x2="0" y2="1">
            <stop :stop-color="colors.path"/><stop offset="1" :stop-color="colors.path" stop-opacity=".45"/>
          </linearGradient>
        </defs>
        <rect width="640" height="248" fill="#0B1021"/>
        <rect width="640" height="161" :fill="'url(#'+uid+'-sky)'"/>
        <ellipse cx="342" cy="151" rx="335" ry="154" :fill="'url(#'+uid+'-mist)'"/>
        <circle v-for="i in 85" :key="i" :cx="i*139%641" :cy="i*i*73%134" :r="i%7===0 ? 1.45 : .75"
          :opacity=".28+(i%5)*.14" fill="#FAFAFF"/>
        <circle cx="490" cy="86" r="44" :fill="colors.number" opacity=".22"/>
        <path d="M458 56a44 44 0 0 1 63 61c19-33-25-74-63-61" :fill="colors.text"/>
        <ellipse cx="490" cy="86" rx="73" ry="8.5" fill="none" :stroke="colors.edge" stroke-width="2" transform="rotate(-19 490 86)"/>
        <path d="M0 146L97 79 163 137 229 105 314 149 368 130 391 140 454 111 499 141 562 96 640 120V187H0Z" :fill="colors.path" opacity=".32"/>
        <path d="M0 119L92 96 166 143 216 128 311 160 415 154 475 126 501 139 596 83 640 101V248H0Z" fill="#121627"/>
        <path d="M0 141L94 124 211 168 346 162 485 159 586 136 640 155V248H0Z" fill="#080B16"/>
        <path d="M26 248Q136 186 360 158L395 158Q486 185 640 248" fill="#20263A"/>
        <path d="M103 248Q201 186 367 158M574 248Q442 178 391 158" stroke-width="3" :stroke="colors.line" fill="none" opacity=".8"/>
        <path d="M231 250Q254 184 373 158H383Q369 190 409 250" :fill="'url(#'+uid+'-track)'" :stroke="colors.stripe" stroke-width="3"/>
        <g text-anchor="middle" font-weight="600">
          <rect x="24" y="24" width="82" height="98" rx="20" :fill="colors.fill" :stroke="colors.edge" stroke-width="2"/>
          <text x="65" y="53" font-size="16" :fill="colors.text">MAX</text>
          <text x="65" y="99" font-size="39" :fill="colors.text">65</text>
          <text x="320" y="96" font-size="90" font-weight="700" letter-spacing="-4" :fill="colors.number">62</text>
          <text x="320" y="122" font-size="20" :fill="colors.text">mph</text>
        </g>
      </svg>
      <div v-if="save && styles.length > 1" class="zg-styles" aria-label="Choose style" role="group">
        <button type="button" v-for="s in styles" :key="s.name" :aria-pressed="selected===s" :disabled="locked"
          :style="{'--swatch': s.palette.cardBorder, '--base': s.palette.cardFill}" @click="select(s)">
          <span aria-hidden="true"><i v-if="selected===s" class="bi bi-check-lg"></i></span>{{s.name}}
        </button>
      </div>
    </div>`,
}

const PAGE_SIZE = 24
const BUILD_ACTIONS = new Set(["apply", "isolate", "install", "enable", "disable", "uninstall", "rebuild", "restore", "reset", "disableBlocked", "setting"])

export const ZeroGPage = {
  components: { GxNotice, GxDialog, StarBoardPreview, ModulePanels },
  props: { unauthorized: Function, settingsOnly: Boolean },
  data: () => ({ controller: new AbortController(), stale: false, expandedKey: null, tab: "Browse", order: "popular", host: "github", privateRepo: false, refText: "", search: "", filter: "All", category: "", showCategories: false, selected: "", pending: null,
    setupName: "", collection: "", queue: [], buildingSystem: false, progress: "", sourceFilter: "", limit: PAGE_SIZE, shareLink: "", state: { sources: [], installed: [] }, busy: "", error: "", message: "" }),
  computed: {
    sources() { return this.state.sources.filter(s => s.project) },
    installedByKey() { return new Map(this.state.installed.map(item => [this.key(item), item])) },
    sourceById() { return new Map(this.state.sources.map(s => [s.id, s])) },
    types() { return [...new Set(this.packages.map(p => this.typeName(p)))].sort() },
    pageSize() { return PAGE_SIZE },
    configurable() {
      const modules = this.state.installed.filter(p => p.kind !== "Source").map(p => ({ ...p, owner: this.sourceLabel(p) }))
      const index = modules.findIndex(p => this.settingsPath(p) === route.path)
      if (index > 0) modules.unshift(...modules.splice(index, 1))
      return modules
    },
    packages() {
      return this.state.sources.flatMap(s => s.packages.map(p => ({ ...p, source: s.id, commit: p.commit || s.commit, repo: s.name, project: s.project })))
    },
    updates() {
      return this.packages.filter(p => this.updated(p))
    },
    sorted() {
      const items = this.tab === "Installed" ? this.state.installed : this.tab === "Updates" ? this.updates : this.packages
      const { compare } = new Intl.Collator(undefined, { numeric: true })
      const order = this.tab === "Browse" ? this.order : "name"
      return [...items].sort((a, b) => {
        if (order === "trending") {
          const growth = (b.weeklyChange ?? 0) - (a.weeklyChange ?? 0)
          if (growth) return growth
        }
        const popularity = order === "name" ? 0 : (b.activeDevices ?? 0) - (a.activeDevices ?? 0)
        return popularity || compare(a.name, b.name)
      })
    },
    matches() {
      const query = this.search.trim().toLowerCase()
      return this.sorted.filter(p => (!this.sourceFilter || p.source === this.sourceFilter) && (this.filter === "All" || this.typeName(p) === this.filter) &&
        (!query || [p.name, p.id, p.author, this.sourceLabel(p), p.description, ...p.vehicles, ...(p.categories || [])].join(" ").toLowerCase().includes(query)))
    },
    categories() {
      const counts = new Map()
      if (this.category) counts.set(this.category, 0)
      for (const p of this.matches) {
        for (const name of p.categories || []) counts.set(name, (counts.get(name) || 0) + 1)
      }
      return Array.from(counts).sort(([a, n], [b, m]) => m - n || a.localeCompare(b))
    },
    rows() {
      return this.category ? this.matches.filter(p => p.categories?.includes(this.category)) : this.matches
    },
    duplicates() {
      const seen = new Set()
      const repeated = new Set()
      for (const pkg of this.rows) {
        if (seen.has(pkg.name)) repeated.add(pkg.name)
        seen.add(pkg.name)
      }
      return repeated
    },
    hookOrder() {
      const pkg = this.current && this.installed(this.current)
      if (!pkg?.port?.hooks || pkg.manifest !== this.current.manifest) return []
      return Object.keys(pkg.port.targets).map(target => {
        const chain = this.state.installed.filter(item => {
          const rule = item.port?.targets?.[target]
          return item.enabled && rule && !item.skippedHooks?.includes(target) && (!rule.when || item.settingValues?.[rule.when])
        }).reverse().sort((a, b) => (b.port.targets[target].priority || 0) - (a.port.targets[target].priority || 0))
        const status = pkg.skippedHooks?.includes(target) ? "Unavailable on this release" : !chain.includes(pkg) ? "Off" : ""
        return { target, status, order: chain.map(item => item.name) }
      })
    },
    currentSource() { return this.sourceById.get(this.current?.source) },
    queuedKeys() { return new Set(this.queue.map(item => this.key(item))) },
    eligibleUpdates() {
      return this.updates.filter(p => this.installed(p)?.enabled && p.kind !== "Source" && this.installable(p) && !p.providerRevision)
    },
    isolated() {
      const ids = new Set((this.state.isolate || []).map(pair => pair.join("/")))
      return this.state.installed.filter(p => ids.has(this.key(p)))
    },
    approved() {
      return (this.pending?.review || [this.pending]).every(p => p && (!p.access || p.trusted) &&
        (!(p.port || p.restore) || p.approved) && (!p.warning || p.risk))
    },
    radarReport() {
      const pkg = this.current && this.installed(this.current)
      return pkg?.enabled && pkg.manifest === this.current.manifest ? pkg.radarReport : null
    },
    current() {
      const items = this.tab === "Browse" ? this.packages : this.rows
      return items.find(p => this.key(p) === this.selected)
    },
    branches() {
      const source = this.currentSource
      if (this.tab !== "Browse" || !source?.project || source.host === "local") return []
      return this.packages.filter(p => p.id === this.current.id && p.project === source.project &&
        this.sourceById.get(p.source).host === source.host)
    },
    locked() { return this.stale || !!this.busy || !!this.state.safeMode || !!this.state.damaged || !this.state.parked },
  },
  mounted() { this.run() },
  beforeUnmount() { this.controller.abort() },
  methods: {
    usageLabel(pkg) {
      const trending = this.order === "trending"
      const n = trending ? pkg.weeklyChange : pkg.activeDevices
      if (!n) return "No change vs last week"
      const count = (trending && n > 0 ? "+" : "") + n.toLocaleString()
      return count + (Math.abs(n) === 1 ? " device" : " devices") + (trending ? " vs last week" : " · 30 days")
    },
    accessLabel(extension) {
      return extension.access.map(key => key === "head_pose" ? "Head position and rotation (read-only)" : key).join(", ") || "No optional APIs"
    },
    settingRows(pkg) {
      return (pkg.settings || []).map(s => {
        const value = pkg.settingValues[s.id]
        const row = s.type === "toggle" ? switchRow(s.label, value, s.description) : {
          label: s.label, value, reason: s.description, available: true, action: true, choices: s.choices,
          minimum: s.min, maximum: s.max, step: s.step,
        }
        return { ...row, id: s.id, type: s.type, description: s.description, defaultValue: s.type === "toggle" ? (s.default ? "On" : "Off") : s.default }
      })
    },
    async saveSetting(pkg, index, value) {
      if (this.locked) return false
      const s = pkg.settings[index]
      const next = s.type === "toggle" ? value === "On" : s.type === "slider" ? Number(value) : value
      await this.run(s.type === "secret" ? "secret" : "setting", { source: pkg.source, id: pkg.id, key: s.id, value: next })
      return !this.error && (s.type === "secret" || this.installed(pkg)?.settingValues?.[s.id] === next)
    },
    relations(pkg) {
      const installed = this.state.installed.filter(p => p.source === pkg.source && p.enabled && p.kind !== "Source")
      return [...Object.entries(pkg.depends || {}).map(([id, version]) => ({
        id, label: id + " " + version, ok: pkg.matched?.includes(id), type: "Requires",
      })), ...Object.entries(pkg.optionalDepends || {}).map(([id, version]) => ({
        id, label: id + " " + version, ok: pkg.matched?.includes(id), type: "Optional",
      })), ...(pkg.conflicts || []).map(id => ({
        id, label: id, ok: !installed.some(p => p.id === id), type: "Conflicts with",
      }))]
    },
    expanded(pkg) { return this.expandedKey === null ? this.key(pkg) === this.key(this.configurable[0]) : this.expandedKey === this.key(pkg) },
    key(p) { return p.source + "/" + p.id },
    settingsPath(p) { return "/controls/category/zerog/" + this.key(p) },
    preview(p) {
      const installed = this.installed(p)
      return installed?.starboard && installed.version === p.version ? installed : p
    },
    projectLink(p) {
      const { host, project } = this.sourceById.get(p.source) || {}
      if (!project || !["github", "gitlab"].includes(host)) return ""
      return "https://" + host + ".com/" + project.split("/").map(encodeURIComponent).join("/")
    },
    issueTracker(p) {
      const source = this.sourceById.get(p.source)
      const repo = this.projectLink(p)
      if (!repo || !(source.issuesEnabled ?? p.issues)) return ""
      return repo + (source.host === "github" ? "/issues" : "/-/issues")
    },
    sourceLabel(p) {
      const source = this.sourceById.get(p.source)
      if (source?.host === "local") return "Development upload"
      return source?.project ? source.host + ".com/" + source.project + "@" + source.branch : "Retired source"
    },
    installed(p) { return this.installedByKey.get(this.key(p)) },
    updated(p, item = this.installed(p)) {
      return item && (item.version !== p.version || (this.sourceById.get(p.source)?.host === "local" && item.manifest !== p.manifest))
    },
    available(p) { return !p.vehicles.length || p.vehicles.includes(this.state.vehicle) },
    installable(p) { return !p.needsZeroGUpdate && this.available(p) },
    reconnect(source) {
      this.open("Sources")
      this.host = source.host
      this.refText = source.project + "@" + source.branch
      this.privateRepo = true
      if (this.$refs.pat) this.$refs.pat.value = ""
      this.$nextTick(() => this.$refs.pat?.focus())
    },
    open(tab) {
      this.privateRepo = false
      this.shareLink = this.message = this.sourceFilter = this.search = this.selected = ""
      this.tab = tab
      this.filter = "All"
      this.chooseCategory("")
    },
    chooseCategory(name) {
      this.category = name
      this.showCategories = false
      this.limit = PAGE_SIZE
    },
    details(p) {
      this.shareLink = ""
      this.selected = this.key(p)
      this.$nextTick(() => this.$refs.back?.focus())
    },
    backToList() {
      const key = this.selected
      this.selected = this.shareLink = ""
      this.$nextTick(() => this.$refs.tiles?.find(el => el.dataset.key === key)?.focus())
    },
    typeName(p) {
      const ext = p.port?.extension
      if (p.port?.system) return "System"
      if (p.port?.radar) return "Radar"
      if (p.port?.hooks || ext?.bindings) return "Hooks"
      if (ext?.views?.length) return ext.views.some(v => ["home", "road"].includes(v.surface)) ? "Widget" : "Dashboard"
      if (ext?.service) return "Service"
      if (ext?.exports) return "Library"
      return ext ? "Extension" : p.kind
    },
    icon(p) {
      const glyph = { System: "cpu", Radar: "broadcast", Hooks: "braces", Widget: "grid", Service: "activity", Library: "bookshelf", Dashboard: "columns-gap" }
      if (glyph[this.typeName(p)]) return "bi-" + glyph[this.typeName(p)]
      return { Sound: "bi-soundwave", Port: "bi-car-front", Vehicle: "bi-car-front", Theme: "bi-palette",
        Source: "bi-code-slash", Bundle: "bi-boxes" }[p.kind] || "bi-box-seam"
    },
    owner(source, commit, id = "") {
      const repo = (source.host === "local" ? "local" : source.host + ".com") + "/" + source.project
      return { repo, local: source.host === "local", owner: source.host === "local" ? "the author of this upload" : source.project.split("/").slice(0,-1).join("/"), commit, branch: source.branch,
        trust: repo + "@" + commit + "#" + id }
    },
    async share(p) {
      const source = this.sourceById.get(p.source)
      const url = p.url + "#zerog=" + encodeURIComponent(source.branch)
      this.shareLink = ""
      if (navigator.share) {
        try { await navigator.share({title: p.name, url}); return }
        catch (err) { if (err.name === "AbortError") return }
      }
      this.shareLink = url
      try { await navigator.clipboard.writeText(url); this.message = "Package link copied. Paste it into Add source." }
      catch { this.message = "Copy the link below and paste it into Add source." }
    },
    review(link) {
      const pkg = this.packages.find(p => p.url === link.split("#")[0] &&
        this.state.sources.some(s => s.id === p.source && link === p.url + "#zerog=" + encodeURIComponent(s.branch)))
      if (!pkg) return false
      this.open("Browse")
      this.selected = this.key(pkg)
      return true
    },
    reviewChanges(packages) {
      return this.run("plan", { requests: packages.map(({ source, id }) => ({ source, id })) })
    },
    toggleQueue(pkg) {
      const key = this.key(pkg)
      if (this.queuedKeys.has(key)) this.queue = this.queue.filter(p => this.key(p) !== key)
      else if (this.queue.length >= 64) this.error = "Review up to 64 packages at a time."
      else this.queue.push({ source: pkg.source, id: pkg.id, manifest: pkg.manifest, name: pkg.name, version: pkg.version })
    },
    reviewQueue() {
      const available = new Map(this.packages.map(p => [this.key(p), p]))
      const changed = this.queue.find(p => available.get(this.key(p))?.manifest !== p.manifest)
      if (changed) {
        this.error = changed.name + " changed or was removed. Remove it from the queue and check the source again."
        return
      }
      return this.reviewChanges(this.queue)
    },
    shareSetup() {
      const packages = []
      for (const item of this.state.installed) {
        if (!item.enabled || item.kind === "Source") continue
        const source = this.sourceById.get(item.source)
        if (!source?.project || source.private || source.host === "local") continue
        packages.push([this.sourceLabel(item), item.id, item.manifest])
      }
      if (!packages.length) { this.error = "No enabled public packages to share."; return }
      this.collection = JSON.stringify({ zerog: 1, packages })
    },
    openCollection(ref) {
      try {
        const data = JSON.parse(ref)
        if (data.zerog !== 1 || !data.packages.length || data.packages.length > 64) throw new Error()
        const selected = data.packages.map(([source, id, manifest]) => this.packages.find(p =>
          this.sourceLabel(p) === source && p.id === id && p.manifest === manifest))
        if (selected.some(p => !p)) {
          this.error = "Add the listed sources first and check the exact versions. Nothing was installed."
          return
        }
        return this.reviewChanges(selected)
      } catch { this.error = "Invalid ZeroG collection." }
    },
    find() {
      const ref = this.refText.trim()
      if (!this.privateRepo && ref.startsWith("{")) return this.openCollection(ref)
      if (this.privateRepo) {
        if (!this.state.local || !this.$refs.pat) return
        const token = this.$refs.pat.value.trim()
        this.$refs.pat.value = ""
        if (ref.includes("#zerog=")) { this.error = "Enter the private repo as owner/repo or owner/repo@branch."; return }
        return this.run("inspect", {host: this.host, ref, token})
      }
      if (!ref.includes("#zerog=")) return this.run("inspect", {host: this.host, ref})
      if (this.review(ref)) return
      const m = ref.match(/^https:\/\/(github|gitlab)\.com\/([A-Za-z0-9_.\/-]+?)\/(-\/)?tree\/([a-f0-9]{40})\/modules\/([A-Za-z0-9_.-]+)#zerog=([A-Za-z0-9_.%-]+)$/)
      if (!m || !!m[3] !== (m[1] === "gitlab")) { this.error = "Invalid ZeroG package link."; return }
      try {
        this.run("inspect", {host: m[1], ref: m[2] + "@" + decodeURIComponent(m[6]), shared: ref, commit: m[4], id: m[5]})
      } catch { this.error = "Invalid ZeroG branch." }
    },
    request(action, p) {
      if (action === "install" && !(p.providerRevision && p.port)) return this.reviewChanges([p])
      if (action === "disable") return this.run(action, { source: p.source, id: p.id })
      this.pending = this.proposal(action, p)
    },
    releaseWarning(pkg) {
      if (pkg.experimental) return "Experimental."
      if (pkg.channel === "beta") return "Test version."
      return pkg.port || pkg.kind === "Models" ? "Runs code on your device." : ""
    },
    proposal(action, p) {
      const args = { source: p.source, id: p.id }
      if (action === "disableBlocked") args.target = this.state.blocked.target
      const pkg = action === "enable" ? this.installed(p) : p
      const source = this.sourceById.get(pkg.source)
      const access = ["install", "enable", "track", "rebuild"].includes(action) ? this.owner(source, pkg.commit, pkg.id) : null
      const configure = access && pkg.providerRevision && pkg.port
      if (configure) Object.assign(args, {provider: "konik", providerRevision: pkg.providerRevision, manifest: pkg.manifest, installed: action === "enable"})
      const question = { install: this.installed(p) ? "Update" : "Install", enable: "Enable", rebuild: pkg.port?.extension ? "Recheck extension" : pkg.port?.hooks ? "Recheck hooks for" : pkg.port?.radar ? "Recheck radar for" : pkg.port?.system ? "Rebuild system for" : "Rebuild Panda and check",
        track: "Track compatibility for",
        uninstall: "Uninstall", remove: "Remove source", reset: "Disable all modules", disableBlocked: "Disable incompatible modules and continue" }[action]
      const beta = access && pkg.channel === "beta"
      const experimental = access && pkg.experimental
      const warning = access && this.releaseWarning(pkg)
      const unlisted = action === "install" && pkg.testedOn?.length && this.state.starpilotVersion &&
        !pkg.testedOn.includes(this.state.starpilotVersion)
      const peers = pkg.kind === "Port" && (action === "enable" || this.installed(pkg)?.enabled !== false)
        ? this.state.installed.filter(i => i.kind === "Port" && i.enabled && this.key(i) !== this.key(pkg)).map(i => i.name) : []
      return { action: configure ? "configure" : action, args, access, beta, experimental, warning, peers, testedOn: unlisted ? pkg.testedOn : null,
        extension: access && pkg.port?.extension, port: access && pkg.port ? pkg.manifest : null, system: !!access && !!pkg.port?.system, hooks: !!access && !!pkg.port?.hooks,
        firmware: !!Object.keys(pkg.port?.firmware || {}).length, approved: false, risk: false, url: pkg.url, trusted: false, title: configure ? "Switch to Konik?" : question + (pkg.name ? " " + pkg.name : "") + "?",
        message: configure ? "New recordings will go to Konik after reboot. Previous recordings stay with their original provider. Reboot while parked, then return to finish installing " + pkg.name + "." :
          action === "rebuild" && !pkg.port ? "Rebuild the Panda application from this StarPilot release and check the port again. This won’t flash the board." :
          access ? "v" + pkg.version + " · " + pkg.changes.join(", ") :
          action === "disableBlocked" ? this.state.blocked.conflicts.map(c => c.name).join(", ") + " must be disabled before you can update to StarPilot " +
            this.state.blocked.version + ". Your files will stay installed. You can retry the update in Software." :
          action === "reset" ? "Restore the original experience. Your packages stay installed." : "This removes the local copy from ZeroG." }
    },
    restore(point) {
      const versions = point.packages.map(p => p.name + " " + p.version + (p.enabled ? "" : " (off)"))
      this.pending = { action: "restore", args: { key: point.key, authorize: point.key }, title: "Restore this combination?",
        message: (versions.join(", ") || "No modules") + ". Replaces your current modules and settings. " +
          (point.firmware ? "This includes Panda firmware. Keep the vehicle off and power connected." : ""),
        restore: point, approved: false }
    },
    approvalFor(p) {
      const args = { ...p.args }
      if (p.access) args.trust = p.access.trust
      if (p.port) {
        args.port = p.port
        if (p.extension) args.extension = p.port
        if (p.hooks) args.hooks = p.port
        if (p.system) args.system = p.port
      }
      if (p.beta) args.beta = true
      if (p.experimental) args.experimental = true
      else if (p.risk) args.risk = true
      return args
    },
    confirm() {
      if (!this.approved) return
      const { action, args, review } = this.pending
      this.run(action, review ? { ...args, approvals: review.map(p => this.approvalFor(p)) } : this.approvalFor(this.pending))
    },
    async requestState(action, args) {
      // Source downloads have a 35 s budget. A native build can take 15 minutes after downloading.
      const timeout = !action ? 15000 : BUILD_ACTIONS.has(action) ? 1200000 : 45000
      const request = { signal: this.controller.signal }
      if (action) Object.assign(request, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, revision: this.state.revision, ...args }) })
      try {
        const data = await requestJson("./api/zerog", { request, timeout })
        return request.signal.aborted ? null : data
      } catch (err) {
        if (request.signal.aborted) return null
        if (err.status === 401) { this.unauthorized?.(); return null }
        if (!err.status) {
          this.stale = true
          throw new Error("Connection lost. Reload to check the result before trying again.")
        }
        throw err
      }
    },
    async run(action = "", args = {}) {
      if (this.busy || this.controller.signal.aborted || (this.stale && action)) return
      const portChange = this.pending?.peers?.length || action === "disableBlocked" ||
        (action === "disable" && this.installed(args)?.kind === "Port")
      this.pending = null
      this.busy = action || "loading"
      this.buildingSystem = !!args.system || !!args.approvals?.some(p => p.system) || (portChange && this.state.installed.some(i => i.enabled && i.port?.system))
      this.error = this.message = ""
      try {
        if (action === "refreshAll") {
          const sources = [{ default: true, name: "ZeroG catalog" }, ...this.sources.filter(s => !s.default && s.host !== "local")]
          const failed = []
          for (const [index, source] of sources.entries()) {
            if (source.private && !source.connected) { failed.push(source.project + " (reconnect)"); continue }
            this.progress = "Checking " + (index + 1) + " of " + sources.length + " · " + source.name
            try {
              const data = source.default ? await this.requestState("refreshStore") : await this.requestState("refresh", { source: source.id })
              if (!data) return
              this.state = data
              if (source.default && data.featuredFailures?.length) failed.push(data.featuredFailures.join(", "))
              if (!data.parked || data.safeMode || data.damaged) return
            } catch (e) {
              if (this.stale || e.status === 403 || e.code === "zerog_network") throw e
              failed.push(source.default ? source.name : source.project + "@" + source.branch)
            }
          }
          this.message = "Checked " + (sources.length - failed.length) + " of " + sources.length + " sources. " +
            (this.updates.length ? this.updates.length + (this.updates.length === 1 ? " update available." : " updates available.") :
              failed.length ? "Some sources couldn’t be checked." : "No updates available.")
          if (failed.length) this.error = "Couldn’t refresh " + failed.join(", ") + ". Try again under Sources."
          return
        }
        let data = await this.requestState(action, args)
        if (!data) return
        if (action === "plan") {
          const review = data.packages.map(row => {
            const pkg = this.packages.find(p => this.key(p) === this.key(row))
            if (!pkg || pkg.manifest !== row.manifest || pkg.commit !== row.commit) throw new Error("Catalog changed. Reload ZeroG.")
            return { ...this.proposal("install", pkg), title: row.operation + " " + pkg.name, previous: row.previous }
          })
          this.pending = { action: "apply", args: { ...args, signature: data.signature }, review, title: "Review changes",
            message: review.length + (review.length === 1 ? " package" : " packages") +
              (data.restart ? " · Combined build and restart" : " · No restart") + " · Restore point saved automatically",
            merge: data.merge }
          return
        }
        if (!action) this.stale = false
        if (!action && !this.settingsOnly && data.storeDue && data.parked && !data.safeMode && !data.damaged) {
          this.state = data
          this.progress = "Checking for new packages…"
          const updated = await this.requestState("refreshStore")
          if (!updated) return
          data = { ...updated, message: updated.featuredFailures?.length ? updated.message : data.message }
        }
        if (action === "inspect") {
          if (args.shared && args.commit !== data.source.commit) throw new Error("This branch has changed. Ask for a new package link.")
          const ref = data.source.project + "@" + data.source.branch
          this.pending = { action: "add", args: { ...args, host: data.source.host, ref }, title: "Add this source?", message: "Adding a source lists its packages. Nothing is installed.",
            access: this.owner(data.source, data.source.commit), trusted: false }
          return
        }
        this.state = data
        applyStarBoard(data.accent)
        if (data.local && BUILD_ACTIONS.has(action) && (moduleSurfaces.value.length || data.installed.some(i => i.port?.extension?.views))) {
          loadStarBoard()
        }
        if (action === "disableBlocked") location.hash = "#/system"
        if (action === "add" || action === "import") {
          this.refText = ""
          this.open("Browse")
          if (args.shared && !this.review(args.shared)) this.error = "That exact version is unavailable. Nothing was installed."
        }
        if (action === "install" || action === "apply" || action === "track") {
          const applied = new Set((args.approvals || [args]).map(p => this.key(p)))
          this.queue = this.queue.filter(p => !applied.has(this.key(p)))
          this.refText = ""
          this.open("Installed")
        }
        if (action === "checkpoint") this.setupName = ""
        if (action === "uninstall") this.selected = ""
        this.message = data.message || ""
      } catch (e) { this.error = e.message || "Connection lost. Refresh to check the result." }
      finally { this.busy = this.progress = "" }
    },
  },
  template: `
    <section class="zg">
      <header v-if="!settingsOnly" class="zg-head">
        <div class="zg-brand"><i aria-hidden="true" class="bi bi-layers"></i><h1>ZeroG</h1><small v-if="state.zeroGVersion" class="gx-note">v{{state.zeroGVersion}}</small></div>
        <button class="gx-btn gx-btn--tonal" @click="open('Sources')"><i aria-hidden="true" class="bi bi-plus-lg"></i> Add source</button>
      </header>
      <nav v-if="!settingsOnly" class="zg-tabs" aria-label="ZeroG">
        <button v-for="t in ['Browse','Installed','Updates','Sources']" :key="t" :aria-pressed="t === tab" @click="open(t)">{{t}}<small v-if="t === 'Updates' && updates.length">{{updates.length}}</small></button>
      </nav>
      <div v-if="queue.length" class="zg-queue zg-head zg-wrap">
        <details>
          <summary><i class="bi bi-stack"></i> {{queue.length}} queued</summary>
          <div v-for="pkg in queue" :key="key(pkg)" class="zg-head zg-wrap">
            <div><strong>{{pkg.name}} · {{pkg.version}}</strong><p class="gx-note">{{sourceLabel(pkg)}}</p></div>
            <button class="gx-btn gx-btn--text" :disabled="locked" @click="toggleQueue(pkg)">Remove</button>
          </div>
        </details>
        <div class="zg-row"><button class="gx-btn gx-btn--text" :disabled="locked" @click="queue=[]">Clear</button>
          <button class="gx-btn" :disabled="locked" @click="reviewQueue">Review changes</button></div>
      </div>
      <GxNotice v-if="error" tone="danger">{{error}} <button class="gx-btn gx-btn--text" @click="run()">Reload</button></GxNotice>
      <p role="status" v-if="busy || message" class="gx-note">{{progress || (busy && buildingSystem ? 'Building and checking the full system. Stay parked and keep power connected. This can take a while.' : busy==='rebuild' ? 'Building Panda and checking the port… Stay parked.' : busy ? 'Working…' : message)}}</p>
      <GxNotice v-if="state.parked === false">Park to make changes. <button class="gx-btn gx-btn--text" @click="run()">Check again</button></GxNotice>
      <GxNotice v-if="state.damaged" title="ZeroG can’t read your package list" tone="danger">
        <span v-if="!state.safeMode">Restart while parked to enter ZeroG Safe Mode.</span>
        <span v-else-if="!state.local">Connect directly to the device to recover ZeroG.</span>
        <span v-else>Safe Mode is on. You can start with an empty list and add your packages again.</span>
        <template v-if="state.local && state.safeMode" #actions>
          <button class="gx-btn gx-btn--tonal" :disabled="!!busy || !state.parked"
            @click="pending={action:'repair',args:{},title:'Start over in ZeroG?',message:'This saves the damaged list on the device and clears your ZeroG packages and sources. Your StarPilot settings stay as they are.'}">Recover ZeroG…</button>
        </template>
      </GxNotice>
      <GxNotice v-else-if="state.safeMode" title="ZeroG Safe Mode" tone="warn">
        All modules are disabled. Leaving Safe Mode keeps them off until you enable them individually.
        <template #actions><button class="gx-btn gx-btn--tonal" :disabled="!!busy || !state.parked" @click="run('leaveSafeMode')">Exit Safe Mode</button></template>
      </GxNotice>
      <GxNotice v-if="state.native?.pending || state.native?.message" :tone="state.native.pending?'warn':'info'">
        {{state.native.trial ? 'Checking the new ZeroG build. Reload after startup.' : state.native.pending ? 'Restart while parked to apply the ZeroG build.' : state.native.message}}
        <template #actions><a v-if="state.native.pending && !state.native.trial" class="gx-btn gx-btn--tonal" href="#/system">Software &amp; Updates</a>
        <button v-else class="gx-btn gx-btn--text" @click="run()">Reload</button></template>
      </GxNotice>
      <GxNotice v-if="state.blocked" tone="danger" :title="'Incompatible with StarPilot ' + state.blocked.version">
        <div v-for="c in state.blocked.conflicts" :key="key(c)"><strong>{{c.name}}</strong> · {{c.reason}}<code v-for="path in c.paths" :key="path">{{path.replaceAll('/', '/\\u200b')}}</code></div>
        <p>Update paused at {{state.blocked.target.slice(0,10)}}. Your current install is unchanged.</p>
        <template #actions><button class="gx-btn gx-btn--tonal" :disabled="locked" @click="request('disableBlocked',{})">Disable incompatible modules…</button></template>
      </GxNotice>
      <template v-if="settingsOnly">
        <div class="zg-row">
          <p v-if="!busy && !configurable.length">No installed modules yet.</p>
          <a href="#/zerog" class="gx-btn gx-btn--tonal"><i class="bi bi-layers" aria-hidden="true"></i> Browse packages</a>
        </div>
        <div class="gx-controls-hub">
          <template v-for="pkg in configurable" :key="key(pkg)">
            <slot :pkg="pkg" :expanded="expanded(pkg)" :toggle="() => expandedKey = expanded(pkg) ? '' : key(pkg)"
              :change="() => request(pkg.enabled ? 'disable' : 'enable', pkg)" :rows="settingRows(pkg)"
              :save="(i, value) => saveSetting(pkg, i, value)" :locked="locked" :local="state.local" />
          </template>
        </div>
      </template>
      <template v-else-if="tab === 'Sources'">
        <div v-if="state.development" class="zg-panel">
          <h2>Development upload</h2><p>List the latest files sent over SSH. Verify the digest against the uploader before installing.</p>
          <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="run('import')">Review upload</button>
        </div>
        <form class="zg-panel" @submit.prevent="find">
          <h2>Add a source</h2>
          <p v-if="state.zeroGVersion" class="gx-note">ZeroG v{{state.zeroGVersion}} · StarPilot {{state.starpilotVersion}}</p>
          <div class="zg-row"><button v-for="item in ['github','gitlab']" :key="item" type="button" class="gx-btn" :class="{'gx-btn--tonal':host!==item}" :aria-pressed="host===item" @click="if(host!==item) privateRepo=false;host=item"><i aria-hidden="true" class="bi" :class="'bi-'+item"></i>{{item==='github'?'GitHub':'GitLab'}}</button></div>
          <label>Username, repo, package link or collection<input required maxlength="32768" v-model="refText" class="gx-field" placeholder="firestar5683/ZeroG" autocomplete="off" autocapitalize="none" spellcheck="false"></label>
          <label v-if="state.local"><input type="checkbox" v-model="privateRepo"> Private repository</label>
          <p v-else>Connect directly to Galaxy to add a private repo.</p>
          <template v-if="privateRepo && state.local">
            <GxNotice tone="warn" title="Use a network you trust">Local Galaxy uses HTTP. Use your own hotspot or a secure tunnel. Only use a short-lived, read-only token. Installed modules can access device data.</GxNotice>
            <label>{{host==='github'?'GitHub':'GitLab'}} personal access token<input ref="pat" type="password" required maxlength="512" class="gx-field" autocomplete="off" autocapitalize="none" spellcheck="false"></label>
            <p>{{host==='github'?'Select just this repo and grant Contents read access.':'Use read_api. Prefer a project token for just this repo.'}} Galaxy remembers the token for this session only. The catalog and installed files stay on the device.</p>
          </template>
          <div class="zg-row"><button class="gx-btn" :disabled="locked || !refText.trim()">Find packages</button>
          <button type="button" class="gx-btn gx-btn--text" @click="privateRepo=false;host='github';refText='firestar5683/ZeroG@main'">Use Firestar’s repo</button></div>
          <p>Only add repos from people you trust. To try a different branch, enter owner/repo@branch.</p>
          <a class="gx-link" href="https://wiki.firestar.link/testing/usage/zerog/#make-your-own-module" rel="noopener noreferrer" target="_blank">Make your own module <i class="bi bi-box-arrow-up-right" aria-hidden="true"></i></a>
        </form>
        <div class="zg-head zg-wrap"><h2>Your sources</h2>
          <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="run('refreshAll')"><i class="bi bi-arrow-repeat" aria-hidden="true"></i> Check all sources</button>
        </div>
        <div v-for="s in state.sources" :key="s.id" class="zg-panel">
          <h3 v-if="s.host==='local'">Development upload</h3>
          <h3 v-else><i aria-hidden="true" class="bi" :class="'bi-'+s.host"></i> {{s.name}}</h3><p>{{s.host==='local'?'On this device':s.host+'.com/'+s.project}} · {{s.branch}} · {{s.commit.slice(0,8)}} · {{s.packages.length}} packages</p>
          <p v-if="s.unsupported">{{s.unsupported}} {{s.unsupported === 1 ? 'package needs' : 'packages need'}} a newer ZeroG. Update StarPilot, then check this source again.</p>
          <p v-if="s.private"><i class="bi bi-lock" aria-hidden="true"></i> Private · {{s.connected ? 'Connected for this session' : 'Reconnect to download updates'}}</p>
          <div class="zg-row">
          <button v-if="s.private && state.local" class="gx-btn gx-btn--tonal" :disabled="locked" @click="reconnect(s)">{{s.connected?'Replace token':'Reconnect'}}</button>
          <button v-if="s.connected" class="gx-btn gx-btn--text" :disabled="locked" @click="run('disconnect',{source:s.id})">Forget token</button>
          <button v-if="s.project && s.host!=='local' && (!s.private || s.connected)" class="gx-btn gx-btn--tonal" :disabled="locked" @click="s.default ? run('refreshStore') : run('refresh',{source:s.id})">Check for updates</button>
          <button class="gx-btn gx-btn--text" :disabled="locked" @click="request('remove',{source:s.id,name:s.name})">Remove</button></div>
        </div>
      </template>
      <template v-else-if="current">
        <div class="zg-head zg-wrap">
          <button ref="back" class="gx-btn gx-btn--text" @click="backToList"><i aria-hidden="true" class="bi bi-arrow-left"></i> {{tab}}</button>
          <a v-if="installed(current)?.settings?.length" :href="'#' + settingsPath(current)" class="gx-btn">
            <i class="bi bi-sliders" aria-hidden="true"></i> Settings
          </a>
        </div>
        <article class="zg-panel zg-detail">
          <div class="zg-head zg-wrap">
            <h2>{{current.name}}</h2>
            <button v-if="!current.needsZeroGUpdate && currentSource?.private && !currentSource.connected && state.local && (!installed(current) || updated(current))" class="gx-btn" :disabled="locked" @click="reconnect(currentSource)">Reconnect to install</button>
            <button v-else-if="current.kind !== 'Source' && (!installed(current) || updated(current))" class="gx-btn" :disabled="locked || !installable(current)" @click="request('install',current)">{{installed(current)?'Update':'Install'}}</button>
            <button v-if="current.kind==='Source' && installed(current)?.version !== current.version" class="gx-btn" :disabled="locked || !installable(current)" @click="request('track',current)">Track compatibility</button>
          </div>
          <p>v{{current.version}} · {{current.author}} · {{current.repo}} · {{current.commit.slice(0,8)}}</p>
          <p class="gx-note">{{sourceLabel(current)}} · {{current.id}}</p>
          <div v-if="branches.length > 1" class="zg-categories" role="group" aria-label="Choose package branch">
            <button v-for="p in branches" :key="p.source" :aria-pressed="p.source === current.source" @click="details(p)">
              {{sourceById.get(p.source).branch}} <span>v{{p.version}}</span>
            </button>
          </div>
          <StarBoardPreview v-if="current.starboard" :key="key(current)" :pkg="preview(current)" />
          <div v-else-if="current.pictures.length" class="zg-gallery"><img v-for="pic in current.pictures" :key="pic" :src="pic" referrerpolicy="no-referrer" alt="Package preview"></div>
          <p>{{current.description}}</p>
          <div v-if="projectLink(current) || current.discord" class="zg-row zg-wrap">
            <a v-if="issueTracker(current)" class="gx-btn gx-btn--tonal" :href="issueTracker(current)" target="_blank" rel="noopener noreferrer">
              <i class="bi bi-bug" aria-hidden="true"></i> Report a problem
            </a>
            <a v-else-if="projectLink(current)" class="gx-link" :href="projectLink(current)" target="_blank" rel="noopener noreferrer">Project page ↗</a>
            <span v-if="current.discord">Developer’s Discord · @{{current.discord}}</span>
          </div>
          <p v-if="installed(current)" class="gx-note">If the issue goes away with this module disabled, tell the developer what happened. Include the installed version (v{{installed(current).version}}) and StarPilot {{state.starpilotVersion}}. Keep private logs out of public issues.</p>
          <div v-if="current.categories?.length" class="zg-categories" aria-label="Package categories" role="group">
            <button v-for="name in current.categories" :key="name" @click="open('Browse'); chooseCategory(name)">Browse {{name}}</button>
          </div>
          <div class="zg-facts">
            <div><small>Vehicle</small><strong>{{current.vehicles.length ? available(current) ? 'Matches this vehicle' : 'Different vehicle' : current.port?.platforms?.length ? 'Listed platforms' : 'All vehicles'}}</strong></div>
            <div><small>Activation</small><strong>{{current.kind==='Port' ? 'Restart required' : current.kind==='Source' ? 'Tracking only' : 'No restart'}}</strong></div>
            <div><small>Package</small><strong>{{typeName(current)}} · {{Math.max(1,Math.ceil(current.size/1024))}} KiB</strong></div>
          </div>
          <GxNotice v-if="current.needsZeroGUpdate" tone="warn" :title="'Requires ZeroG v' + current.minZeroG + ' or later'">
            You have ZeroG v{{state.zeroGVersion}}. Update StarPilot, then check this source again.
          </GxNotice>
          <span v-else-if="typeof current.minZeroG === 'string'">Requires ZeroG v{{current.minZeroG}} or later</span>
          <span v-if="current.testedOn?.length">Author tested on StarPilot {{current.testedOn.join(', ')}}</span>
          <GxNotice v-if="current.requiredProvider && current.kind !== 'Source'" tone="warn" title="Requires Konik">
            New recordings use Konik. Switching back to comma connect disables this module on reboot.
            <a class="gx-link" href="#/controls/page/data">Data &amp; Connections</a>
          </GxNotice>
          <GxNotice v-if="releaseWarning(current)" tone="warn">
            <strong>{{releaseWarning(current)}}</strong>
            This version may break features or prevent startup. Check the release notes first.
          </GxNotice>
          <span v-if="current.trusted" class="zg-good"><i class="bi bi-patch-check" aria-hidden="true"></i> Trusted package · This version is on StarPilot’s list.</span>
          <div v-if="current.depends || current.conflicts || current.optionalDepends" class="zg-row">
            <span v-for="r in relations(current)" :key="r.id" class="zg-chip">
              <i :class="r.ok ? 'bi bi-check-circle zg-good' : 'bi bi-exclamation-triangle'" aria-hidden="true"></i>
              {{r.type}} {{r.label}} · {{r.ok ? 'OK' : r.type==='Optional' ? 'Inactive' : 'Check during review'}}
            </span>
          </div>
          <div v-if="radarReport" class="zg-panel">
            <div class="zg-row">
              <strong>Last radar report · {{radarReport.status}}</strong>
              <button class="gx-btn gx-btn--text" :disabled="!!busy" @click="run()">Refresh</button>
            </div>
            <p v-if="radarReport.reason">{{radarReport.reason}}</p>
          </div>
          <GxNotice v-if="current.port" tone="danger" :title="current.port.extension ? 'ZeroG extension' : current.port.hooks ? 'Runtime hooks' : current.port.system ? 'Full system access' : 'External vehicle software'">
            The owner’s code runs on your comma during installation and at startup. Check the owner and all source changes first.
            <p v-if="current.port.system">Builds a separate copy of StarPilot. Leave over 6 GiB free. This code can access your data and affect every vehicle.</p>
            <p v-if="Object.keys(current.port.firmware).length">Rebuilds Panda from source and updates the board on restart. Turn the vehicle off and keep power connected.</p>
            <p v-if="current.port.extension">Requested access · {{accessLabel(current.port.extension)}}. Trusted code can access more than it declares.</p>
            <p v-else-if="current.port.hooks">Hooks API {{current.port.hooks}} · Runs inside StarPilot. This code can read your data and affect every vehicle.</p>
            <p v-else-if="current.port.radar">Radar API {{current.port.radar}} · {{current.port.platforms.join(', ')}}. Only runs without active factory radar.</p>
            <p v-else>Built from StarPilot {{current.base.slice(0,10)}} · {{current.port.platforms.join(', ') || 'All vehicles'}}</p>
          </GxNotice>
          <ModulePanels v-if="state.local && installed(current)?.enabled && current.port?.extension" :key="current.manifest" :manifest="current.manifest" surface="galaxy" />
          <GxNotice v-if="current.kind==='Port' && !current.port?.extension">ZeroG builds enabled ports and system modules together. If changes can’t merge, your current build stays in place. If startup checks fail, restart again to roll back. Switch to Auto before disabling the port.</GxNotice>
          <p v-if="current.kind==='Source'">Tracking checks the port against StarPilot updates. No source or firmware is installed.</p>
          <GxNotice v-if="current.kind==='Vehicle'">Dashcam Mode only. Select the vehicle in Vehicle Settings after installing. Return to Auto before uninstalling.</GxNotice>
          <GxNotice v-else-if="current.kind!=='Port' && !available(current)">Vehicle match required.</GxNotice>
          <div class="zg-row zg-wrap">
            <button v-if="current.kind!=='Source' && !current.providerRevision && (!installed(current) || updated(current)) && installable(current)"
              class="gx-btn gx-btn--tonal" :disabled="locked" @click="toggleQueue(current)">
              {{queuedKeys.has(key(current)) ? 'Remove from queue' : 'Add to queue'}}
            </button>
            <template v-if="installed(current)">
              <button class="gx-btn gx-btn--tonal" :disabled="locked || (!installed(current).enabled && installed(current).needsZeroGUpdate)" @click="request(installed(current).enabled?'disable':'enable', current)">{{installed(current).enabled?'Disable':'Enable'}}</button>
              <button v-if="current.kind==='Port' && (current.trusted || current.port) && installed(current).version===current.version" class="gx-btn gx-btn--tonal" :disabled="locked || state.native?.trial" @click="request('rebuild',current)">{{current.port?.extension ? 'Recheck extension' : current.port?.hooks ? 'Recheck hooks' : current.port?.radar ? 'Recheck radar' : current.port?.system ? 'Rebuild system' : 'Rebuild Panda'}}</button>
              <button class="gx-btn gx-btn--text" :disabled="locked" @click="request('uninstall',current)">Uninstall</button>
            </template>
            <button v-if="current.url && !currentSource?.private" class="gx-btn gx-btn--tonal" @click="share(current)"><i class="bi bi-share" aria-hidden="true"></i> Share package</button>
            <a v-if="current.url" class="gx-btn gx-btn--tonal" :href="current.url" rel="noopener noreferrer" target="_blank">View source <i aria-hidden="true" class="bi bi-box-arrow-up-right"></i></a>
          </div>
          <label v-if="shareLink">Package link<input readonly class="gx-field" :value="shareLink" @focus="$event.target.select()"></label>
          <code v-if="current.kind==='Port' && state.native?.panda">Last Panda build · {{state.native.panda}}</code>
          <a v-if="['Vehicle','Port'].includes(current.kind) && current.port?.platforms.length !== 0 && installed(current)?.enabled" class="gx-btn gx-btn--tonal" href="#/settings/vehicle">Open Vehicle Settings</a>
          <dl><dt>Vehicles</dt><dd>{{['Vehicle','Port'].includes(current.kind)?'See release notes':current.vehicles.join(', ') || 'All'}}</dd><dt>Access</dt><dd>{{current.changes.join(', ')}}</dd><dt>Download</dt><dd>{{Math.ceil(current.size/1024)}} KB</dd></dl>
          <details v-if="hookOrder.length" :open="hookOrder.some(row => row.status || row.order.length > 1)">
            <summary>Hook order on next start</summary>
            <p>First in line runs first. Each module decides whether to call the next one.</p>
            <div v-for="row in hookOrder" :key="row.target">
              <code>{{row.target}}</code>
              <strong v-if="row.status">{{current.name}} · {{row.status}}</strong>
              <p v-if="row.order.length">{{row.order.join(' → ')}}</p>
            </div>
          </details>
          <details><summary>Source changes · {{current.files.length + (current.deleted?.length || 0)}}</summary><code v-for="f in current.files" :key="f.path">{{f.path}} · {{f.sha256.slice(0,10)}}</code><code v-for="path in current.deleted" :key="path">Delete {{path}}</code><code v-for="(sha,path) in current.requires" :key="path">Requires {{path}} · {{sha.slice(0,10)}}</code></details>
          <details v-if="current.notes"><summary>Release notes</summary><p>{{current.notes}}</p></details>
        </article>
      </template>
      <template v-else>
        <details v-if="tab==='Installed' && state.local" class="zg-history">
          <summary><i aria-hidden="true" class="bi bi-clock-history"></i> Saved setups &amp; recovery · {{state.history?.length || 0}}</summary>
          <form class="zg-row zg-wrap" @submit.prevent="run('checkpoint',{name:setupName.trim()})">
            <input class="gx-field" placeholder="Name this setup" aria-label="Setup name" required maxlength="40" pattern="[a-zA-Z0-9 _\-]+" v-model="setupName">
            <button class="gx-btn" :disabled="locked || state.native?.trial || !setupName.trim()">Save setup</button>
          </form>
          <div class="zg-row zg-wrap">
            <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="shareSetup">Share public packages</button>
            <button v-if="isolated.length" class="gx-btn gx-btn--tonal" :disabled="locked || state.native?.trial"
              @click="pending={action:'isolate',args:{disable:state.isolate},title:'Narrow down a problem?',message:'Disable ' + isolated.map(p=>p.name).join(', ') +
              ' together. Save a named setup first. Restart if prompted. If the problem remains, repeat with the remaining modules. Otherwise restore and check the disabled group individually.'}">Troubleshoot</button>
          </div>
          <label v-if="collection">Copy this collection and paste it into Add source. Private packages and settings are excluded.
            <textarea class="gx-field" readonly :value="collection" @focus="$event.target.select()"></textarea></label>
          <p>ZeroG keeps five recent restore points and up to eight named setups. Private fields stay on this device. Reconnect removed sources before restoring.</p>
          <div v-for="point in state.history" :key="point.key" class="zg-head">
            <div><strong>{{point.name || new Date(point.time).toLocaleString()}}</strong>
              <p>{{point.packages.map(p=>p.name+' '+p.version).join(', ') || 'No modules'}}</p></div>
            <button v-if="point.name" class="gx-btn gx-btn--text" :disabled="locked" @click="pending={action:'forgetProfile',args:{key:point.key},title:'Remove saved setup?',message:point.name}">Remove</button>
            <button class="gx-btn gx-btn--tonal" :disabled="locked || state.native?.trial" @click="restore(point)">Restore</button>
          </div>
          <div class="zg-row">
            <button class="gx-btn gx-btn--tonal" :disabled="locked || state.native?.trial" @click="run('checkpoint')">Save current setup</button>
            <button v-if="state.history?.some(point=>!point.name)" class="gx-btn gx-btn--text" :disabled="locked" @click="pending={action:'clearHistory',args:{},title:'Clear restore points?',message:'Recent restore points and unused files will be removed. Your named setups will stay.'}">Clear history</button>
          </div>
        </details>
        <div v-if="tab==='Updates'" class="zg-head zg-wrap">
          <button v-if="eligibleUpdates.length" class="gx-btn" :disabled="locked" @click="reviewChanges(eligibleUpdates)">Review {{eligibleUpdates.length}} {{eligibleUpdates.length===1?"update":"updates"}}</button>
          <div><h2>Module updates</h2><p class="gx-note">Choose which versions to install after checking.</p></div>
          <button :disabled="locked" class="gx-btn" @click="run('refreshAll')"><i aria-hidden="true" class="bi bi-arrow-repeat"></i> Check all sources</button>
        </div>
        <p v-if="tab === 'Browse' && state.sources.some(s => s.unsupported)" class="gx-note">
          Some packages need a newer ZeroG. Update StarPilot, then <button class="gx-btn gx-btn--text" @click="open('Sources')">check your sources</button>.
        </p>
        <template v-if="tab==='Browse' && packages.length">
          <p class="gx-note">We check featured packages for signs of malicious code before listing them. Updates can change what they do. Only install what you trust. StarPilot isn’t responsible for third-party modules.</p>
          <div class="zg-search" @input="limit=pageSize">
            <label><i aria-hidden="true" class="bi bi-search"></i><input type="search" v-model="search" placeholder="Search packages" aria-label="Search packages, authors or vehicles"></label>
            <select v-model="filter" aria-label="Package type"><option value="All">All types</option><option v-for="t in types" :key="t">{{t}}</option></select>
            <select v-if="sources.length>1" v-model="sourceFilter" aria-label="Package source"><option value="">All sources</option>
              <option v-for="s in sources" :key="s.id" :value="s.id">{{s.project}} · {{s.branch}}</option>
            </select>
          </div>
          <div v-if="categories.length" class="zg-categories" role="group" aria-label="Browse by category"
            :class="{'zg-categories--compact': categories.length>3 && !showCategories}">
            <button :aria-pressed="!category" @click="chooseCategory('')">All <span>{{matches.length}}</span></button>
            <button v-for="[name, count] in categories" :key="name" :aria-pressed="category===name" @click="chooseCategory(name)">
              {{name}} <span>{{count}}</span>
            </button>
            <button v-if="categories.length>3" class="zg-categories-toggle" :aria-expanded="showCategories" @click="showCategories=!showCategories">
              {{showCategories?'Less':'More'}} <i aria-hidden="true" class="bi" :class="showCategories?'bi-chevron-up':'bi-chevron-down'"></i>
            </button>
          </div>
          <div class="zg-head zg-results">
            <span role="status">{{rows.length}} {{rows.length===1?'package':'packages'}}</span>
            <button v-if="category || sourceFilter || search || filter!=='All'" class="gx-btn gx-btn--text" @click="open('Browse')">Clear filters</button>
            <label><i class="bi bi-sort-down" aria-hidden="true"></i>
              <select v-model="order" aria-label="Sort packages" @change="limit=pageSize">
                <option value="popular">Popular</option>
                <option value="trending">Trending</option>
                <option value="name">A–Z</option>
              </select>
            </label>
          </div>
        </template>
        <div class="zg-grid" v-if="rows.length">
          <div v-for="p in rows.slice(0,limit)" :key="key(p)" class="zg-package">
            <button ref="tiles" :data-key="key(p)" class="zg-tile" @click="details(p)">
              <span class="zg-art" :data-kind="p.kind">
                <StarBoardPreview v-if="p.starboard" :pkg="preview(p)" tile />
                <img v-else-if="p.pictures.length" :src="p.pictures[0]" loading="lazy" referrerpolicy="no-referrer" alt="">
                <i v-else aria-hidden="true" class="bi" :class="icon(p)"></i>
              </span>
              <span class="zg-copy">
                <span class="zg-name"><strong>{{p.name}}</strong><i v-if="p.trusted" class="bi bi-patch-check zg-good" aria-label="Trusted package" title="Trusted package"></i></span>
                <small>{{typeName(p)}} · {{p.author}} · v{{p.version}}</small>
                <small v-if="p.needsZeroGUpdate">Requires ZeroG v{{p.minZeroG}} or later</small>
                <small v-if="duplicates.has(p.name)" :title="sourceLabel(p) + ' · ' + p.id">{{sourceLabel(p)}}</small>
                <span class="zg-description">{{p.description}}</span>
                <small class="zg-usage" v-if="tab==='Browse' && p.activeDevices">{{usageLabel(p)}}</small>
                <span class="zg-flags" v-if="p.categories?.length || p.experimental || installed(p)">
                  <span class="zg-labels" v-if="p.categories?.length">{{p.categories.join(' · ')}}</span>
                  <span v-if="p.experimental">Experimental</span>
                  <span v-if="installed(p)" class="zg-good">{{updated(p)?'Update':installed(p).enabled?(p.kind==='Source'?'Tracking':'Installed'):'Disabled'}}</span>
                </span>
              </span>
              <i aria-hidden="true" class="bi bi-chevron-right"></i>
            </button>
            <a v-if="tab === 'Installed' && issueTracker(p)" class="gx-btn gx-btn--text" :href="issueTracker(p)"
               target="_blank" rel="noopener noreferrer" :aria-label="'Report a problem with ' + p.name">
              <i class="bi bi-bug" aria-hidden="true"></i> Report a problem
            </a>
            <button v-else-if="tab === 'Installed' && p.discord" class="gx-btn gx-btn--text" @click="details(p)" :aria-label="'Report a problem with ' + p.name + ' on Discord'">
              <i class="bi bi-discord" aria-hidden="true"></i> Report a problem
            </button>
            <a v-if="tab === 'Installed' && p.settings?.length" class="gx-btn gx-btn--tonal" :href="'#' + settingsPath(p)" :aria-label="p.name + ' settings'">
              <i class="bi bi-sliders" aria-hidden="true"></i> Settings
            </a>
          </div>
          <button v-if="rows.length>limit" class="gx-btn gx-btn--tonal zg-more" @click="limit+=pageSize">Show more · {{rows.length-limit}} remaining</button>
        </div>
        <div v-else-if="!busy" class="zg-panel zg-empty">
          <i aria-hidden="true" class="bi bi-layers"></i><h2>{{!state.sources.length?'Your first source':tab==='Installed'?'No installed modules':tab==='Updates'?'No updates in saved catalogs':'No matching packages'}}</h2>
          <p v-if="!state.sources.length">Add a GitHub or GitLab repository to browse its modules.</p>
          <button v-if="!state.sources.length" class="gx-btn" @click="open('Sources')">Add source</button>
          <button v-else class="gx-btn gx-btn--tonal" @click="open('Browse')">Browse all packages</button>
        </div>
        <button v-if="tab==='Installed' && state.installed.length" class="gx-btn gx-btn--tonal" :disabled="locked" @click="request('reset',{})">
          <i aria-hidden="true" class="bi bi-shield"></i> Disable all modules
        </button>
      </template>
      <GxDialog v-if="pending" labelledby="zg-confirm" alert class="zg-confirm" @close="pending=null">
        <h3 id="zg-confirm">{{pending.title}}</h3>
        <p>{{pending.message}}</p>
        <p v-if="pending.peers?.length">{{pending.action === 'uninstall' ? 'Rebuilds the remaining modules' : 'Builds together with'}}
          {{pending.peers.slice(0, 3).join(', ')}}{{pending.peers.length > 3 ? ' and ' + (pending.peers.length - 3) + ' more' : ''}}.
          If the build fails, your current setup stays in place.</p>
        <GxNotice v-if="pending.testedOn" tone="warn" title="Heads up">
          You’re on StarPilot {{state.starpilotVersion}}. The author only listed {{pending.testedOn.join(', ')}} as tested.
          You can still try it.
        </GxNotice>
        <template v-if="pending.restore">
          <GxNotice tone="danger">Restoring previously approved code can change vehicle behavior. Stay parked until startup checks finish.</GxNotice>
          <label><input type="checkbox" v-model="pending.approved"> I trust these versions and authorize the restore.</label>
        </template>
        <p v-if="pending.merge?.length">ZeroG will check shared files before applying anything. {{pending.merge.join(", ")}}</p>
        <template v-for="part in pending.review || [pending]" :key="part.access?.trust || part.title">
          <div v-if="pending.review" class="zg-review-title"><strong>{{part.title}}</strong>
            <p v-if="part.previous">Installed version {{part.previous}}</p><p>{{part.message}}</p>
            <GxNotice v-if="part.testedOn" tone="warn">The author tested {{part.testedOn.join(', ')}}. You’re on {{state.starpilotVersion}}. You can still try it.</GxNotice>
          </div>
          <template v-if="part.access">
          <strong v-if="part.access.local">Development upload · Compare the SHA-256 digest with the one on your computer.</strong>
          <a v-else class="gx-link" target="_blank" rel="noopener noreferrer" :href="'https://'+part.access.repo">{{part.access.repo}}</a>
          <code>{{part.access.branch}} · {{part.access.commit}}</code>
          <a v-if="part.url" class="gx-link" target="_blank" rel="noopener noreferrer" :href="part.url">Review these files</a>
          <GxNotice tone="warn" title="Do you trust this owner?">Anyone can publish a module or copy an author’s name. Check the repo and the changes. A malicious module could contain malware or put your vehicle at risk. StarPilot isn’t responsible for what you install.</GxNotice>
          <GxNotice v-if="part.extension" tone="danger" title="Extension access">
            {{accessLabel(part.extension)}}. Code can read device data and affect your vehicle. These declarations are not a sandbox.
            <strong v-if="part.extension.bindings?.['navigation.speed']">This module can lower your speed unexpectedly, even for a turn you don’t take. Check its settings before driving.</strong>
          </GxNotice>
          <GxNotice v-if="part.hooks" tone="danger" title="Runtime hooks">This code runs inside StarPilot with access to your device and vehicle functions. Only install it if you trust the owner and have reviewed the code.</GxNotice>
          <GxNotice v-if="part.system" tone="danger" title="Full system access">This owner’s code can read local data and change startup, cloud services and vehicle behavior. It runs during the build. Recovery cannot undo changes to your data. Keep power connected and stay parked.</GxNotice>
          <p v-if="part.system && !part.firmware">ZeroG will rebuild this same module when StarPilot updates. If the changes conflict, the update stops.</p>
          <label v-if="part.port"><input type="checkbox" v-model="part.approved"> I authorize this exact version to {{part.hooks ? 'run these hooks inside StarPilot' : part.system ? 'build and run a complete StarPilot system' : part.extension ? 'run this extension' : 'run vehicle code'}} on my device{{part.firmware ? ' and install its Panda firmware on restart' : ''}}.</label>
          <label v-if="part.warning"><input type="checkbox" v-model="part.risk"> {{part.warning}} I understand this version could prevent StarPilot from starting.</label>
          <label><input type="checkbox" v-model="part.trusted"> I trust {{part.access.owner}} and have reviewed this {{part.action==='add'?'source':'version'}}.</label>
        </template>
        </template>
        <template #actions>
          <button class="gx-btn gx-btn--text" @click="pending=null">Cancel</button>
          <button class="gx-btn" :class="{'gx-btn--danger':!pending.access && !pending.review}" :disabled="(pending.action==='repair' ? busy || !state.parked : locked) || !approved" @click="confirm">{{pending.action==='apply'?'Apply changes':pending.action==='disableBlocked'?'Disable and continue':'Confirm'}}</button>
        </template>
      </GxDialog>
    </section>`
}
