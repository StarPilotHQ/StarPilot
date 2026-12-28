import { switchRow } from "./galaxy-setting-row.js"
import { GxNotice } from "./notice.js"
import { GxDialog } from "./dialog.js"

export const ZeroGPage = {
  components: { GxNotice, GxDialog },
  props: { unauthorized: Function, settingsOnly: Boolean },
  data: () => ({ expandedKey: null, tab: "Browse", host: "github", refText: "", search: "", filter: "All", selected: "", pending: null,
    showBeta: false, shareLink: "", state: { sources: [], installed: [] }, busy: "", error: "", message: "" }),
  computed: {
    configurable() {
      return this.state.installed.filter(p => p.kind !== "Source").map(p => {
        const source = this.state.sources.find(s => s.id === p.source)
        return { ...p, owner: source?.project ? source.project + "@" + source.branch : "Retired source" }
      })
    },
    packages() {
      return this.state.sources.flatMap(s => s.packages.map(p => ({ ...p, source: s.id, commit: p.commit || s.commit, repo: s.name })))
    },
    visible() {
      return this.packages.filter(p => p.channel !== "beta" || this.showBeta)
    },
    updates() {
      return this.packages.filter(p => {
        const installed = this.installed(p)
        return installed && installed.version !== p.version && (p.channel !== "beta" || this.showBeta || installed.channel === "beta")
      })
    },
    rows() {
      const items = this.tab === "Installed" ? this.state.installed : this.tab === "Updates" ? this.updates : this.visible
      return items.filter(p => (this.filter === "All" || p.kind === this.filter) &&
        [p.name, p.author, p.description, ...p.vehicles].join(" ").toLowerCase().includes(this.search.trim().toLowerCase()))
    },
    current() { return this.rows.find(p => this.key(p) === this.selected) },
    locked() { return !!this.busy || !!this.state.safeMode || !this.state.parked },
  },
  mounted() { this.run() },
  methods: {
    settingRows(pkg) {
      return (pkg.settings || []).map(s => {
        const value = pkg.settingValues[s.id]
        const row = s.type === "toggle" ? switchRow(s.label, value, s.description) : {
          label: s.label, value, reason: s.description, available: true, action: true, choices: s.choices,
          minimum: s.min, maximum: s.max, step: s.step,
        }
        return { ...row, id: s.id, defaultValue: s.type === "toggle" ? (s.default ? "On" : "Off") : s.default }
      })
    },
    async saveSetting(pkg, index, value) {
      if (this.locked) return false
      const s = pkg.settings[index]
      const next = s.type === "toggle" ? value === "On" : s.type === "slider" ? Number(value) : value
      await this.run("setting", { source: pkg.source, id: pkg.id, key: s.id, value: next })
      return !this.error && this.installed(pkg)?.settingValues?.[s.id] === next
    },
    expanded(pkg) { return this.expandedKey === null ? this.key(pkg) === this.key(this.configurable[0]) : this.expandedKey === this.key(pkg) },
    key(p) { return p.source + "/" + p.id },
    installed(p) { return this.state.installed.find(i => this.key(i) === this.key(p)) },
    available(p) { return !p.vehicles.length || p.vehicles.includes(this.state.vehicle) },
    open(tab) { this.shareLink = this.message = ""; this.tab = tab; this.search = this.selected = ""; this.filter = "All" },
    owner(source, commit, id = "") {
      const repo = source.host + ".com/" + source.project
      return { repo, owner: source.project.split("/").slice(0,-1).join("/"), commit, branch: source.branch,
        trust: repo + "@" + commit + "#" + id }
    },
    async share(p) {
      const source = this.state.sources.find(s => s.id === p.source)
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
      if (pkg.channel === "beta") this.showBeta = true
      this.selected = this.key(pkg)
      return true
    },
    find() {
      const ref = this.refText.trim()
      if (!ref.includes("#zerog=")) return this.run("inspect", {host: this.host, ref})
      if (this.review(ref)) return
      const m = ref.match(/^https:\/\/(github|gitlab)\.com\/([A-Za-z0-9_.\/-]+?)\/(-\/)?tree\/([a-f0-9]{40})\/modules\/([A-Za-z0-9_.-]+)#zerog=([A-Za-z0-9_.%-]+)$/)
      if (!m || !!m[3] !== (m[1] === "gitlab")) { this.error = "Invalid ZeroG package link."; return }
      try {
        this.run("inspect", {host: m[1], ref: m[2] + "@" + decodeURIComponent(m[6]), shared: ref, commit: m[4], id: m[5]})
      } catch { this.error = "Invalid ZeroG branch." }
    },
    request(action, p) {
      const args = { source: p.source, id: p.id }
      if (action === "disable") return this.run(action, args)
      if (action === "disableBlocked") args.target = this.state.blocked.target
      const pkg = action === "enable" ? this.installed(p) : p
      const source = this.state.sources.find(s => s.id === pkg.source)
      const access = ["install", "enable", "track", "rebuild"].includes(action) ? this.owner(source, pkg.commit, pkg.id) : null
      const question = { install: this.installed(p) ? "Update" : "Install", enable: "Enable", rebuild: "Rebuild Panda and check", track: "Track compatibility for",
        uninstall: "Uninstall", remove: "Remove source", reset: "Disable all modules", disableBlocked: "Disable incompatible modules and continue" }[action]
      const beta = access && pkg.channel === "beta"
      const experimental = access && pkg.experimental
      const unlisted = action === "install" && pkg.testedOn?.length && this.state.starpilotVersion &&
        !pkg.testedOn.includes(this.state.starpilotVersion)
      this.pending = { action, args, access, beta, experimental, testedOn: unlisted ? pkg.testedOn : null,
        port: access && pkg.port ? pkg.manifest : null,
        firmware: !!Object.keys(pkg.port?.firmware || {}).length, approved: false, risk: false, url: pkg.url, trusted: false, title: question + (pkg.name ? " " + pkg.name : "") + "?",
        message: action === "rebuild" && !pkg.port ? "Rebuild the Panda application from this StarPilot release and check the port again. This won’t flash the board." :
          access ? "v" + pkg.version + " · " + pkg.changes.join(", ") :
          action === "disableBlocked" ? this.state.blocked.conflicts.map(c => c.name).join(", ") + " must be disabled before you can update to StarPilot " +
            this.state.blocked.version + ". Your files will stay installed. You can retry the update in Software." :
          action === "reset" ? "Restore the original experience. Your packages stay installed." : "This removes the local copy from ZeroG." }
    },
    confirm() {
      const { action, args, access, trusted } = this.pending
      if (access && !trusted) return
      if (this.pending.port) {
        if (!this.pending.approved) return
        args.port = this.pending.port
      }
      if (this.pending.beta || this.pending.experimental) {
        if (!this.pending.risk) return
        args.beta = !!this.pending.beta
        args.experimental = !!this.pending.experimental
      }
      this.run(action, access ? { ...args, trust: access.trust } : args)
    },
    async run(action = "", args = {}) {
      if (this.busy) return
      this.pending = null
      this.busy = action || "loading"
      this.error = this.message = ""
      try {
        const result = await fetch("./api/zerog", { credentials: "same-origin", cache: "no-store", ...(action ? {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, revision: this.state.revision, ...args }) } : {}) })
        if (result.status === 401) return this.unauthorized?.()
        const data = await result.json()
        if (!result.ok) throw new Error(data.error || "ZeroG is unavailable.")
        if (action === "inspect") {
          if (args.shared && args.commit !== data.source.commit) throw new Error("This branch has changed. Ask for a new package link.")
          this.pending = { action: "add", args, title: "Add this source?", message: "Adding a source lists its packages. Nothing is installed.",
            access: this.owner(data.source, data.source.commit), trusted: false }
          return
        }
        this.state = data
        if (action === "disableBlocked") location.hash = "#/system"
        if (action === "add") {
          this.refText = ""
          this.open("Browse")
          if (args.shared && !this.review(args.shared)) this.error = "That exact version is unavailable. Nothing was installed."
        }
        if (action === "install" || action === "track") this.open("Installed")
        if (action === "uninstall") this.selected = ""
        this.message = data.message || ""
      } catch (e) { this.error = e.message || "Connection lost. Refresh to check the result." }
      finally { this.busy = "" }
    },
  },
  template: `
    <section class="zg">
      <header v-if="!settingsOnly" class="zg-head">
        <div class="zg-brand"><i aria-hidden="true" class="bi bi-layers"></i><h1>ZeroG</h1></div>
        <button class="gx-btn gx-btn--tonal" @click="open('Sources')"><i aria-hidden="true" class="bi bi-plus-lg"></i> Add source</button>
      </header>
      <nav v-if="!settingsOnly" class="zg-tabs" aria-label="ZeroG">
        <button v-for="t in ['Browse','Installed','Updates','Sources']" :key="t" :aria-pressed="t === tab" @click="open(t)">{{t}}<small v-if="t === 'Updates' && updates.length">{{updates.length}}</small></button>
      </nav>
      <GxNotice v-if="error" tone="danger">{{error}} <button class="gx-btn gx-btn--text" @click="run()">Reload</button></GxNotice>
      <p role="status" v-if="busy || message" class="gx-note">{{busy==='rebuild' ? 'Building Panda and checking the port… Stay parked.' : busy ? 'Working…' : message}}</p>
      <GxNotice v-if="state.parked === false">Park to make changes. <button class="gx-btn gx-btn--text" @click="run()">Check again</button></GxNotice>
      <GxNotice v-if="state.safeMode" title="ZeroG Safe Mode" tone="warn">
        All modules are disabled. Leaving Safe Mode keeps them off until you enable them individually.
        <template #actions><button class="gx-btn gx-btn--tonal" :disabled="!!busy || !state.parked" @click="run('leaveSafeMode')">Exit Safe Mode</button></template>
      </GxNotice>
      <GxNotice v-if="state.native?.pending || state.native?.message" :tone="state.native.pending?'warn':'info'">
        {{state.native.trial ? 'Checking the new port. Reload after startup.' : state.native.pending ? 'Restart while parked to apply the vehicle change.' : state.native.message}}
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
          <a href="#/zerog" class="gx-btn gx-btn--tonal"><i class="bi bi-layers" aria-hidden="true"></i> Open ZeroG Store</a>
        </div>
        <div class="gx-controls-hub">
          <template v-for="pkg in configurable" :key="key(pkg)">
            <slot :pkg="pkg" :expanded="expanded(pkg)" :toggle="() => expandedKey = expanded(pkg) ? '' : key(pkg)"
              :change="() => request(pkg.enabled ? 'disable' : 'enable', pkg)" :rows="settingRows(pkg)"
              :save="(i, value) => saveSetting(pkg, i, value)" :locked="locked" />
          </template>
        </div>
      </template>
      <template v-else-if="tab === 'Sources'">
        <form class="zg-panel" @submit.prevent="find">
          <h2>Add a source</h2>
          <div class="zg-row"><button v-for="item in ['github','gitlab']" :key="item" type="button" class="gx-btn" :class="{'gx-btn--tonal':host!==item}" :aria-pressed="host===item" @click="host=item"><i aria-hidden="true" class="bi" :class="'bi-'+item"></i>{{item==='github'?'GitHub':'GitLab'}}</button></div>
          <label>Username, username/branch, repo URL or package link<input required maxlength="680" v-model="refText" class="gx-field" placeholder="firestar5683/main" autocomplete="off" autocapitalize="none" spellcheck="false"></label>
          <div class="zg-row"><button class="gx-btn" :disabled="locked || !refText.trim()">Find packages</button>
          <button type="button" class="gx-btn gx-btn--text" @click="host='github';refText='firestar5683/main'">Use Firestar’s repo</button></div>
          <p>Only add public repos from people you trust. For a beta branch, enter username/beta and turn on Show betas in Browse.</p>
          <a class="gx-link" href="https://wiki.firestar.link/testing/usage/zerog/#make-your-own-module" rel="noopener noreferrer" target="_blank">Make your own module <i class="bi bi-box-arrow-up-right" aria-hidden="true"></i></a>
        </form>
        <h2>Your sources</h2>
        <div v-for="s in state.sources" :key="s.id" class="zg-panel">
          <h3><i aria-hidden="true" class="bi" :class="'bi-'+s.host"></i> {{s.name}}</h3><p>{{s.host}}.com/{{s.project}} · {{s.branch}} · {{s.commit.slice(0,8)}} · {{s.packages.length}} packages</p>
          <div class="zg-row"><button class="gx-btn gx-btn--tonal" :disabled="locked" @click="run('refresh',{source:s.id})">Check for updates</button>
          <button class="gx-btn gx-btn--text" :disabled="locked" @click="request('remove',{source:s.id,name:s.name})">Remove</button></div>
        </div>
      </template>
      <template v-else-if="current">
        <button class="gx-btn gx-btn--text" @click="selected=shareLink=''"><i aria-hidden="true" class="bi bi-arrow-left"></i> {{tab}}</button>
        <article class="zg-panel zg-detail">
          <div v-if="current.pictures.length" class="zg-gallery"><img v-for="pic in current.pictures" :key="pic" :src="pic" referrerpolicy="no-referrer" alt="Package preview"></div>
          <div class="zg-row"><h2>{{current.name}}</h2><span class="zg-chip">v{{current.version}}</span></div>
          <p>{{current.author}} · {{current.repo}} · {{current.commit.slice(0,8)}}</p>
          <p>{{current.description}}</p>
          <span v-if="current.testedOn?.length">Author tested on StarPilot {{current.testedOn.join(', ')}}</span>
          <GxNotice v-if="current.requiredProvider && current.kind !== 'Source'" tone="warn" title="Requires Konik">
            New recordings use Konik. Switching back to comma connect disables this module on reboot.
            <a class="gx-link" href="#/controls/page/data">Data &amp; Connections</a>
          </GxNotice>
          <GxNotice v-if="current.channel==='beta' || current.experimental" tone="warn">
            <strong v-if="current.channel==='beta'">Beta release. </strong><strong v-if="current.experimental">Experimental. </strong>
            This version may break features or prevent startup. Check the release notes first.
          </GxNotice>
          <span v-if="current.trusted" class="zg-good"><i class="bi bi-patch-check" aria-hidden="true"></i> Trusted package · This version is on StarPilot’s list.</span>
          <GxNotice v-if="current.port" tone="danger" title="External vehicle software">
            The owner’s code runs on your comma during installation and at startup. Check the owner and all source changes first.
            <p v-if="Object.keys(current.port.firmware).length">Rebuilds Panda from source and updates the board on restart. Turn the vehicle off and keep power connected.</p>
            <p>StarPilot revision {{current.base.slice(0,10)}} · {{current.port.platforms.join(', ')}}</p>
          </GxNotice>
          <GxNotice v-if="current.kind==='Port'">This installs native vehicle software on the next restart. If startup checks fail, restart again to roll back. Switch to Auto before disabling the port.</GxNotice>
          <p v-if="current.kind==='Source'">Tracking checks the port against StarPilot updates. No source or firmware is installed.</p>
          <GxNotice v-if="current.kind==='Vehicle'">Dashcam Mode only. Select the vehicle in Vehicle Settings after installing. Return to Auto before uninstalling.</GxNotice>
          <strong class="zg-good" v-else-if="available(current) && current.kind !== 'Source' && current.kind !== 'Port'"><i aria-hidden="true" class="bi bi-check-circle"></i> {{current.vehicles.length?'Matches this vehicle':'All vehicles'}}</strong>
          <GxNotice v-else-if="current.kind!=='Port'">{{current.kind === 'Source' ? 'Source package. Review and build separately before deployment.' : 'Vehicle match required.'}}</GxNotice>
          <div class="zg-row">
            <button v-if="current.kind !== 'Source' && (!installed(current) || installed(current).version !== current.version)" class="gx-btn" :disabled="locked || !available(current)" @click="request('install',current)">{{installed(current)?'Update':'Install'}}</button>
            <button v-if="current.kind==='Source' && installed(current)?.version !== current.version" class="gx-btn" :disabled="locked || !available(current)" @click="request('track',current)">Track compatibility</button>
            <template v-if="installed(current)">
              <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="request(installed(current).enabled?'disable':'enable', current)">{{installed(current).enabled?'Disable':'Enable'}}</button>
              <button v-if="current.kind==='Port' && (current.trusted || current.port) && installed(current).version===current.version" class="gx-btn gx-btn--tonal" :disabled="locked || state.native?.trial" @click="request('rebuild',current)">Rebuild Panda</button>
              <button class="gx-btn gx-btn--text" :disabled="locked" @click="request('uninstall',current)">Uninstall</button>
            </template>
            <button class="gx-btn gx-btn--tonal" @click="share(current)"><i class="bi bi-share" aria-hidden="true"></i> Share package</button>
            <a class="gx-btn gx-btn--tonal" :href="current.url" rel="noopener noreferrer" target="_blank">View source <i aria-hidden="true" class="bi bi-box-arrow-up-right"></i></a>
          </div>
          <label v-if="shareLink">Package link<input readonly class="gx-field" :value="shareLink" @focus="$event.target.select()"></label>
          <code v-if="current.kind==='Port' && state.native?.panda">Last Panda build · {{state.native.panda}}</code>
          <a v-if="['Vehicle','Port'].includes(current.kind) && installed(current)?.enabled" class="gx-btn gx-btn--tonal" href="#/settings/vehicle">Open Vehicle Settings</a>
          <dl><dt>Vehicles</dt><dd>{{['Vehicle','Port'].includes(current.kind)?'See release notes':current.vehicles.join(', ') || 'All'}}</dd><dt>Access</dt><dd>{{current.changes.join(', ')}}</dd><dt>Download</dt><dd>{{Math.ceil(current.size/1024)}} KB</dd></dl>
          <details><summary>Source changes · {{current.files.length + (current.deleted?.length || 0)}}</summary><code v-for="f in current.files" :key="f.path">{{f.path}} · {{f.sha256.slice(0,10)}}</code><code v-for="path in current.deleted" :key="path">Delete {{path}}</code><code v-for="(sha,path) in current.requires" :key="path">Requires {{path}} · {{sha.slice(0,10)}}</code></details>
          <details v-if="current.notes"><summary>Release notes</summary><p>{{current.notes}}</p></details>
        </article>
      </template>
      <template v-else>
        <div v-if="tab==='Updates'" class="zg-panel"><h2>Module updates</h2><p>Installed versions stay pinned until you choose to update.</p>
          <button v-for="s in state.sources" :key="s.id" :disabled="locked" class="gx-btn gx-btn--tonal" @click="run('refresh',{source:s.id})"><i aria-hidden="true" class="bi bi-arrow-repeat"></i> Check {{s.name}}</button></div>
        <div v-if="tab==='Installed' && state.installed.length" class="zg-row">
          <a href="#/controls/category/zerog" class="gx-btn gx-btn--tonal"><i class="bi bi-sliders" aria-hidden="true"></i> Module settings</a>
          <button class="gx-btn gx-btn--tonal" :disabled="locked" @click="request('reset',{})"><i aria-hidden="true" class="bi bi-shield"></i> Disable all modules</button></div>
        <div class="zg-search" v-if="tab==='Browse' && packages.length">
          <label><i aria-hidden="true" class="bi bi-search"></i><input type="search" v-model="search" placeholder="Search packages" aria-label="Search packages, authors or vehicles"></label>
          <select v-model="filter" aria-label="Package type"><option v-for="t in ['All','Theme','Sound','Bundle','Vehicle','Port','Source']" :key="t" :value="t">{{t==='All'?'All types':t}}</option></select>
        </div>
        <label v-if="tab==='Browse' && packages.some(p=>p.channel==='beta')" class="zg-row"><input type="checkbox" v-model="showBeta"> Show betas</label>
        <div class="zg-grid" v-if="rows.length">
          <button v-for="p in rows" :key="key(p)" class="zg-panel zg-tile" @click="selected=key(p)">
            <span class="zg-art"><img v-if="p.pictures.length" :src="p.pictures[0]" loading="lazy" referrerpolicy="no-referrer" alt=""><i v-else class="bi" :class="p.kind==='Sound'?'bi-soundwave':'bi-box-seam'"></i></span>
            <span class="zg-row"><small>{{p.kind}} · v{{p.version}}{{p.channel==='beta'?' · Beta':''}}{{p.experimental?' · Experimental':''}}</small><small v-if="installed(p)" class="zg-good">{{installed(p).enabled?(p.kind==='Source'?'Tracking':'Enabled'):'Disabled'}}</small></span>
            <strong>{{p.name}} <i v-if="p.trusted" class="bi bi-patch-check zg-good" aria-label="Trusted package" title="Trusted package"></i></strong><span>{{p.description}}</span>
            <small v-if="p.testedOn?.length">Author tested on StarPilot {{p.testedOn.join(', ')}}</small>
            <span class="zg-bottom"><span>{{p.author}}</span><i aria-hidden="true" class="bi bi-arrow-right"></i></span>
          </button>
        </div>
        <div v-else-if="!busy" class="zg-panel zg-empty">
          <i aria-hidden="true" class="bi bi-layers"></i><h2>{{!state.sources.length?'Your first source':tab==='Installed'?'No installed modules':tab==='Updates'?'No updates in saved catalogs':'No matching packages'}}</h2>
          <p v-if="!state.sources.length">Add a GitHub or GitLab repository to browse its modules.</p>
          <button v-if="!state.sources.length" class="gx-btn" @click="open('Sources')">Add source</button>
          <button v-else class="gx-btn gx-btn--tonal" @click="open('Browse')">Browse all packages</button>
        </div>
      </template>
      <GxDialog v-if="pending" labelledby="zg-confirm" alert class="zg-confirm" @close="pending=null">
        <h3 id="zg-confirm">{{pending.title}}</h3>
        <p>{{pending.message}}</p>
        <GxNotice v-if="pending.testedOn" tone="warn" title="Heads up">
          You’re on StarPilot {{state.starpilotVersion}}. The author only listed {{pending.testedOn.join(', ')}} as tested.
          You can still try it.
        </GxNotice>
        <template v-if="pending.access">
          <a class="gx-link" target="_blank" rel="noopener noreferrer" :href="'https://'+pending.access.repo">{{pending.access.repo}}</a>
          <code>{{pending.access.branch}} · {{pending.access.commit}}</code>
          <a v-if="pending.url" class="gx-link" target="_blank" rel="noopener noreferrer" :href="pending.url">Review these files</a>
          <GxNotice tone="warn" title="Do you trust this owner?">Anyone can publish a module or copy an author’s name. Check the repo and the changes. A malicious module could contain malware or put your vehicle at risk. StarPilot isn’t responsible for what you install.</GxNotice>
          <label v-if="pending.port"><input type="checkbox" v-model="pending.approved"> I authorize this exact version to run vehicle code on my device{{pending.firmware ? ' and install its Panda firmware on restart' : ''}}.</label>
          <label v-if="pending.beta || pending.experimental"><input type="checkbox" v-model="pending.risk"> I want this {{pending.experimental?'experimental ':''}}{{pending.beta?'beta ':''}}release and understand it could break startup.</label>
          <label><input type="checkbox" v-model="pending.trusted"> I trust {{pending.access.owner}} and have reviewed this {{pending.action==='add'?'source':'version'}}.</label>
        </template>
        <template #actions>
          <button class="gx-btn gx-btn--text" @click="pending=null">Cancel</button>
          <button class="gx-btn" :class="{'gx-btn--danger':!pending.access}" :disabled="locked || (pending.access && !pending.trusted) || (pending.port && !pending.approved) || ((pending.beta || pending.experimental) && !pending.risk)" @click="confirm">{{pending.action==='disableBlocked'?'Disable and continue':'Confirm'}}</button>
        </template>
      </GxDialog>
    </section>`
}
