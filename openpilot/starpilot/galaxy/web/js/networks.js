import { ConnectionLogs } from "./local-access.js"
import { WikiHelp } from './wiki-help.js'
import { requestJson } from "./startup.js"
import { validBluetoothPan } from "./bluetooth.js"
import { GxNotice } from "./notice.js"
import { GxState } from "./state.js"
import { GalaxySettingRow, switchRow } from "./galaxy-setting-row.js"
import { GalaxyHotspot } from "./hotspot.js"
import { GxDialog } from "./dialog.js"

const METERED = ['Auto', 'Metered', 'Unmetered']
const SECURITY = ['open', 'wpa', 'unsupported']
const JOIN_STATES = ['joining', 'joined', 'failed']
const SLOW_ACTIONS = ['scan', 'join', 'connect', 'prefer', 'order', 'uplinks']
const LINKS = { wifi: 'Wi-Fi', cellular: 'Cellular', none: 'Offline', other: 'Other', unknown: 'Unknown' }
const UPLINKS = { wifi: 'Wi-Fi', cellular: 'Cellular', bluetooth: 'iPhone Bluetooth hotspot' }

export const validOrder = order => Array.isArray(order) && order.length === 3 && Object.keys(UPLINKS).every(uplink => order.includes(uplink))

export function validNetworks(value) {
  return value?.version === 1 && typeof value.editable === 'boolean' && ['wifi', 'cellular'].includes(value.prefer) && validOrder(value.order) &&
    typeof value.pauseHotspot === 'boolean' && typeof value.cellular?.enabled === 'boolean' &&
    typeof value.link?.link === 'string' && Array.isArray(value.networks) && value.networks.every(network =>
      /^[0-9a-f-]{36}$/.test(network.uuid) && typeof network.name === 'string' && typeof network.autoJoin === 'boolean' &&
      typeof network.whileDriving === 'boolean' && typeof network.connected === 'boolean' && METERED.includes(network.metered)) &&
    (value.available === undefined || (Array.isArray(value.available) && value.available.every(item =>
      typeof item?.ssid === 'string' && Number.isInteger(item.signal) && SECURITY.includes(item.security)))) &&
    (value.lastJoin == null || (typeof value.lastJoin.ssid === 'string' && JOIN_STATES.includes(value.lastJoin.state) &&
      typeof value.lastJoin.error === 'string'))
}

export const choiceRow = (label, value, choices, reason = '') => ({ label, value, reason, choices, available: true, action: true })

export const NetworksPage = {
  name: "NetworksPage",
  components: { WikiHelp, GxNotice, GxState, GalaxySettingRow, GalaxyHotspot, GxDialog, ConnectionLogs },
  props: { go: { type: Function, required: true }, mode: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  data: () => ({ snapshot: null, busy: false, error: '', openUuid: null, adding: false, joiningSsid: '', joinPassword: '',
    hiddenOpen: false, hiddenSsid: '', showJoinPassword: false, forgetUuid: null, timer: null, controller: null, generation: 0, active: false, phone: null, pan: null, panBusy: false, panError: '' }),
  computed: {
    linkName() { return LINKS[this.snapshot?.link.link] || 'Unknown' },
    wifiName() { return this.snapshot?.networks.find(network => network.connected)?.name || '' },
    panActive() { return !!(this.pan?.enabled && this.pan.carryingDefault && this.pan.internetOk) },
    panReady() { return !!(this.pan?.enabled && (this.pan.state === 'standby' || (this.pan.connected && this.pan.internetOk && !this.pan.carryingDefault))) },
    panRole() {
      const order = this.snapshot?.order || ['wifi', 'cellular', 'bluetooth'], above = order.slice(0, order.indexOf('bluetooth'))
      if (!above.length) return 'The comma uses it first whenever the iPhone is nearby.'
      return `The comma uses it only when ${above.map(uplink => UPLINKS[uplink]).join(' and ')} ${above.length > 1 ? 'have' : 'has'} no internet.`
    },
    panWaiting() { return !!(this.pan?.enabled && !this.panActive && !this.panReady) },
    panPhones() { return Array.isArray(this.pan?.phones) ? this.pan.phones : [] },
    panUnsupported() { return this.pan?.supported === false },
    panWaitingText() {
      const pan = this.pan
      if (!pan?.enabled) return ''
      if (pan.errorCode === 'unsupported') return 'Bluetooth hotspot is not supported on this comma.'
      if (pan.state === 'connecting') return 'Connecting to iPhone Bluetooth hotspot…'
      if (pan.state === 'radio_off') return 'Waiting for hotspot · Turn Bluetooth on.'
      if (pan.errorCode === 'hotspot_unavailable') return 'Waiting for hotspot · Turn on Allow Others to Join on your iPhone.'
      if (pan.errorCode === 'address_failed') return 'Waiting for hotspot · Address assignment failed.'
      if (pan.errorCode === 'internet_unavailable') return 'Waiting for hotspot · iPhone has no cellular internet or DNS.'
      return 'Waiting for hotspot'
    },
    phoneDetail() {
      if (this.panActive) {
        return 'Active · iPhone Bluetooth hotspot' + (this.phone?.connected ? ' (Android companion on standby)' : '')
      }
      if (this.phone?.connected) {
        const base = this.phone.active
          ? `Active · Android companion · ${(this.phone.bytes / 1048576).toFixed(1)} MB of the phone's mobile data today`
          : 'Ready · Android companion. The comma uses it only when it has no Wi-Fi or cellular internet of its own.'
        return this.panWaiting ? `${base} · ${this.panWaitingText}` : base
      }
      if (this.panReady) {
        return (this.pan.state === 'standby' ? 'Standing by' : 'Ready') + ' · iPhone Bluetooth hotspot. ' + this.panRole
      }
      if (this.panWaiting) return this.panWaitingText
      return ''
    },
    availableNetworks() { return this.snapshot?.available || [] },
    joining() { return this.snapshot?.lastJoin?.state === 'joining' },
    joinOpen() { return this.hiddenOpen || !!this.joiningSsid },
    canSubmitJoin() {
      const ssid = this.hiddenOpen ? this.hiddenSsid.trim() : this.joiningSsid
      if (!ssid || ssid.length > 64) return false
      return this.hiddenOpen
        ? (this.joinPassword === '' || (this.joinPassword.length >= 8 && this.joinPassword.length <= 64))
        : (this.joinPassword.length >= 8 && this.joinPassword.length <= 64)
    },
    changed() {
      const at = this.snapshot?.link.changedAt
      return at ? new Date(at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''
    },
    cellularDetail() {
      const cellular = this.snapshot.cellular
      if (!cellular.enabled) return 'Off · comma goes online over Wi-Fi only.'
      return cellular.connected ? `Connected${cellular.operator ? ' to ' + cellular.operator : ''}${cellular.type ? ' (' + cellular.type.toUpperCase() + ')' : ''}.` : 'Not connected right now.'
    },
  },
  mounted() { this.start() },
  beforeUnmount() { this.stop() },
  watch: { mode() { this.stop(); this.start() } },
  methods: {
    switchRow, choiceRow,
    start() { if (this.mode === 'local') { this.active = true; this.refresh() } },
    stop() {
      this.active = false; this.generation++; clearTimeout(this.timer); this.controller?.abort()
      this.snapshot = null; this.phone = null; this.pan = null; this.openUuid = null; this.forgetUuid = null; this.adding = false; this.cancelJoin()
      this.busy = false; this.panBusy = false; this.panError = ''
    },
    adopt(value) {
      if (!validNetworks(value)) throw new Error('Invalid network status')
      this.snapshot = value
      if (this.openUuid && !value.networks.some(n => n.uuid === this.openUuid)) this.openUuid = null
    },
    isOpen(network) { return this.openUuid === network.uuid || this.snapshot?.networks.length === 1 },
    toggleNetwork(uuid) { this.openUuid = this.openUuid === uuid ? null : uuid; this.forgetUuid = null },
    networkSummary(network) {
      const parts = [this.signalText(network), network.autoJoin ? (network.whileDriving ? 'Auto-join' : 'Parked only') : 'Manual']
      if (network.metered !== 'Auto') parts.push(network.metered)
      return parts.join(' · ')
    },
    openScan() {
      this.adding = true
      this.cancelJoin()
      return this.scanNetworks()
    },
    closeScan() {
      this.adding = false
      this.cancelJoin()
    },
    scanNetworks() { return this.send({ action: 'scan' }) },
    cancelJoin() {
      this.joiningSsid = ''
      this.joinPassword = ''
      this.hiddenOpen = false
      this.hiddenSsid = ''
      this.showJoinPassword = false
    },
    selectAvailable(item) {
      if (item.security === 'unsupported') return
      if (item.security === 'open') {
        this.cancelJoin()
        return this.send({ action: 'join', ssid: item.ssid, password: '' })
      }
      this.hiddenOpen = false
      this.joiningSsid = item.ssid
      this.joinPassword = ''
      this.showJoinPassword = false
    },
    openHidden() {
      this.joiningSsid = ''
      this.joinPassword = ''
      this.hiddenSsid = ''
      this.showJoinPassword = false
      this.hiddenOpen = true
    },
    closeJoin() { if (!this.busy) this.cancelJoin() },
    async submitJoin() {
      const ssid = this.hiddenOpen ? this.hiddenSsid.trim() : this.joiningSsid
      if (!ssid) return false
      const joined = await this.send({ action: 'join', ssid, password: this.joinPassword, hidden: this.hiddenOpen })
      if (joined) this.cancelJoin()
      return joined
    },
    connectSaved(network) { return this.send({ action: 'connect', uuid: network.uuid }) },
    forgetSaved(network) {
      if (this.forgetUuid !== network.uuid) { this.forgetUuid = network.uuid; return false }
      this.forgetUuid = null
      return this.send({ action: 'forget', uuid: network.uuid })
    },
    async refresh() {
      if (!this.active || this.busy || this.panBusy) return
      clearTimeout(this.timer); this.controller?.abort()
      const generation = ++this.generation
      this.controller = new AbortController()
      try {
        const signal = this.controller.signal
        const [value, phone, pan] = await Promise.all([requestJson('./api/galaxy/networks', { request: { signal } }),
          requestJson('./api/companion/status', { request: { signal } }).catch(() => null),
          requestJson('./api/bluetooth/pan', { request: { signal } }).catch(() => null)])
        if (!this.active || generation !== this.generation) return
        this.adopt(value); this.error = ''
        this.phone = phone?.protocol === 1 && Number.isSafeInteger(phone.bytes) ? phone : null
        this.pan = validBluetoothPan(pan) ? pan : null
      } catch (error) {
        if (!this.active || generation !== this.generation) return
        if (error.status === 401) { this.stop(); this.unauthorized(); return }
        this.phone = null; this.pan = null
        this.error = this.joining ? '' : error.message
      } finally {
        if (this.active && generation === this.generation) this.timer = setTimeout(() => this.refresh(), this.joining ? 3000 : 5000)
      }
    },
    async send(body) {
      if (!this.active || this.busy || this.panBusy || this.joining || !this.snapshot?.editable) return false
      clearTimeout(this.timer); this.controller?.abort()
      const generation = ++this.generation
      this.controller = new AbortController(); this.busy = true; this.error = ''
      try {
        const value = await requestJson('./api/galaxy/networks', { timeout: SLOW_ACTIONS.includes(body.action) ? 60000 : 8000, request: { signal: this.controller.signal,
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } })
        if (!this.active || generation !== this.generation) return false
        this.adopt(value)
        return true
      } catch (error) {
        if (!this.active || generation !== this.generation) return false
        if (error.status === 401) { this.stop(); this.unauthorized(); return false }
        this.error = error.message
        return false
      } finally {
        if (this.active && generation === this.generation) { this.busy = false; this.timer = setTimeout(() => this.refresh(), 2000) }
      }
    },
    move(index, step) {
      const uuids = this.snapshot.networks.map(network => network.uuid), target = index + step
      if (target < 0 || target >= uuids.length) return
      uuids.splice(target, 0, ...uuids.splice(index, 1))
      return this.send({ action: 'order', uuids })
    },
    uplinkName(uplink) { return UPLINKS[uplink] },
    uplinkDetail(uplink) {
      if (uplink === 'cellular') return this.cellularDetail
      if (uplink === 'wifi') {
        const joined = this.snapshot.networks.find(network => network.connected)
        return joined ? `Connected to ${joined.name}.` : 'Not connected right now.'
      }
      if (!this.pan?.enabled) return 'Off · turn it on for an iPhone under Bluetooth hotspot.'
      return this.panActive ? 'Carrying internet now.' : this.panReady ? 'Standing by.' : this.panWaitingText
    },
    moveUplink(index, step) {
      const order = [...this.snapshot.order], target = index + step
      if (target < 0 || target >= order.length) return
      order.splice(target, 0, ...order.splice(index, 1))
      return this.send({ action: 'uplinks', order })
    },
    setNetwork(network, setting, value) { return this.send({ action: 'network', uuid: network.uuid, setting, value }) },
    isPanPeer(phone) { return !!(this.pan?.enabled && this.pan.address === phone?.address) },
    panStatusText(phone) {
      const pan = this.pan
      if (!this.isPanPeer(phone)) return this.panUnsupported ? 'Not supported on this comma.' : 'Uses iPhone data in the order set under Connection. Turn on Allow Others to Join on the iPhone.'
      if (pan.state === 'standby') return `Standing by · ${pan.detail || 'A higher-ranked connection is in use.'}`
      if (pan.state === 'active') return 'Connected · Using this iPhone for comma internet'
      if (pan.state === 'connected') return pan.internetOk ? 'Connected · Ready (Wi-Fi or cellular is currently primary)' : 'Connected · Checking internet'
      if (pan.state === 'connecting') return 'Connecting to Personal Hotspot…'
      if (pan.state === 'radio_off') return 'Waiting · Turn Bluetooth on to use hotspot'
      if (pan.state === 'waiting_phone') return 'Waiting for phone…'
      if (pan.errorCode === 'unsupported') return 'Not supported on this comma. It needs an AGNOS update with Bluetooth networking.'
      if (pan.errorCode === 'hotspot_unavailable') return 'Hotspot unavailable · Turn on Allow Others to Join on your iPhone'
      if (pan.errorCode === 'address_failed') return 'Address assignment failed · Toggle Personal Hotspot and retry'
      if (pan.errorCode === 'internet_unavailable') return 'Internet unavailable · Check cellular data on your iPhone'
      if (pan.errorCode === 'service_unavailable') return pan.detail || 'Waiting for Bluetooth networking.'
      return pan.detail || 'Hotspot connection failed'
    },
    async panAction(operation, fields = {}) {
      if (!this.active || this.busy || this.panBusy) return false
      clearTimeout(this.timer); this.controller?.abort()
      const generation = ++this.generation
      this.controller = new AbortController()
      this.panBusy = true; this.panError = ''
      try {
        const pan = await requestJson('./api/bluetooth/pan', { timeout: operation === 'enable' ? 20000 : 12000, request: {
          signal: this.controller.signal,
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ operation, ...fields }) } })
        if (!this.active || generation !== this.generation) return false
        if (!pan || !validBluetoothPan(pan)) throw new Error('Invalid Bluetooth hotspot status')
        this.pan = { ...pan, phones: this.panPhones }
        return true
      } catch (error) {
        if (!this.active || generation !== this.generation) return false
        if (error.status === 401) { this.stop(); this.unauthorized(); return false }
        this.panError = error.code === 'park_required' ? 'Park before turning on the Bluetooth hotspot.' : error.message
        return false
      } finally {
        if (this.active && generation === this.generation) {
          this.panBusy = false; this.timer = setTimeout(() => this.refresh(), 2000)
        }
      }
    },
    signalText(network) {
      if (network.connected) return 'Connected'
      return network.signal == null ? 'Not in range' : `In range, signal ${network.signal}%`
    },
  },
  template: `<section class="gx-driving gx-networks" aria-label="Networks">
    <header class="gx-settings__header gx-page-header"><div><h1>Networks</h1><p>Wi-Fi priority, cellular data, and local hotspot access.</p></div><WikiHelp /></header>

    <GxState v-if="mode !== 'local'">Connect to your comma to manage its networks.</GxState>
    <GxState v-else-if="!snapshot && !error" loading>Loading network settings…</GxState>
    <template v-if="snapshot">
      <GxNotice v-if="!snapshot.editable" tone="warn">Park before changing network settings.</GxNotice>
      <GxNotice v-if="snapshot.lastJoin?.state === 'joining'" tone="info" busy>Joining {{ snapshot.lastJoin.ssid }}. The Galaxy hotspot pauses for up to 30 seconds; your phone should reconnect on its own and this page will update.</GxNotice>
      <GxNotice v-else-if="snapshot.lastJoin?.state === 'joined'" tone="success">Joined {{ snapshot.lastJoin.ssid }}.</GxNotice>
      <GxNotice v-else-if="snapshot.lastJoin?.state === 'failed'" tone="danger">Couldn't join {{ snapshot.lastJoin.ssid }}. {{ snapshot.lastJoin.error }}</GxNotice>
      <section class="gx-card gx-settings__section"><div class="gx-section__header"><i class="bi bi-arrow-left-right" aria-hidden="true"></i><span class="gx-section__title">Connection</span><span v-if="panActive" class="gx-starport-pill gx-starport-pill--ready gx-pill gx-pill--dot" role="status"><i class="bi bi-bluetooth" aria-hidden="true"></i> Internet from iPhone hotspot</span><span v-else-if="phone?.active" class="gx-starport-pill gx-starport-pill--ready gx-pill gx-pill--dot" role="status"><i class="bi bi-phone" aria-hidden="true"></i> Internet from Android app</span><span v-else class="gx-pill">{{ linkName }}<template v-if="changed"> · {{ changed }}</template></span><span v-if="wifiName" class="gx-starport-pill gx-starport-pill--ready gx-pill gx-pill--dot" role="status">{{ wifiName }}</span></div>
        <div v-if="phoneDetail" class="gx-row gx-networks__phone"><div class="gx-row__info"><span class="gx-row__label">Phone internet</span><span class="gx-row__desc">{{ phoneDetail }}</span></div></div>
        <p class="gx-note gx-networks__caption">Priority · the comma goes online over the first one that works; apps reconnect automatically.</p>
        <div v-for="(uplink, index) in snapshot.order" :key="uplink" class="gx-row gx-networks__row">
          <div class="gx-row__info"><span class="gx-row__label">{{ index + 1 }}. {{ uplinkName(uplink) }}</span><span class="gx-row__desc">{{ uplinkDetail(uplink) }}</span></div>
          <div class="gx-actions">
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + uplinkName(uplink) + ' up'" :disabled="busy || !snapshot.editable || index === 0" @click="moveUplink(index, -1)"><i class="bi bi-arrow-up" aria-hidden="true"></i></button>
            <button type="button" class="gx-icon-btn" :aria-label="'Move ' + uplinkName(uplink) + ' down'" :disabled="busy || !snapshot.editable || index === snapshot.order.length - 1" @click="moveUplink(index, 1)"><i class="bi bi-arrow-down" aria-hidden="true"></i></button>
          </div>
        </div>
        <GalaxySettingRow :row="switchRow('Cellular data', snapshot.cellular.enabled, cellularDetail)" :index="1"
          :busy="busy" :disabled="!snapshot.editable" :save-value="(index, value) => send({ action: 'cellular', value: value === 'On' })" />
      </section>
    </template>
    <section v-if="pan && (panPhones.length || pan.enabled)" class="gx-card gx-settings__section" aria-label="Bluetooth hotspot"><div class="gx-section__header"><i class="bi bi-bluetooth" aria-hidden="true"></i><span class="gx-section__title">Bluetooth hotspot</span></div>
      <GxNotice v-if="panUnsupported" tone="warn">This comma's software can't connect to a hotspot over Bluetooth yet. It needs an AGNOS update with Bluetooth networking.</GxNotice>
      <GxNotice v-if="panError" tone="danger">{{ panError }}</GxNotice>
      <div v-for="phone in panPhones" :key="phone.address" class="gx-row">
        <div class="gx-row__info"><span class="gx-row__label">{{ phone.name }}</span><span class="gx-row__desc">{{ panStatusText(phone) }}</span></div>
        <div class="gx-actions">
          <button v-if="isPanPeer(phone) && !panUnsupported && ['waiting_phone', 'error'].includes(pan.state)" type="button" class="gx-btn gx-btn--tonal" :disabled="panBusy" @click="panAction('retry')">Retry</button>
          <label class="gx-switch"><input type="checkbox" role="switch" :aria-label="'Use Bluetooth hotspot from ' + phone.name" :checked="isPanPeer(phone)"
            :disabled="panBusy || (!isPanPeer(phone) && (panUnsupported || !pan.parked))" @change="$event.target.checked = isPanPeer(phone); panAction(isPanPeer(phone) ? 'disable' : 'enable', isPanPeer(phone) ? {} : { address: phone.address })"><span class="gx-switch__track"></span><span class="gx-switch__thumb"></span></label>
        </div>
      </div>
      <div v-if="pan.enabled && !panPhones.some(isPanPeer)" class="gx-row"><div class="gx-row__info"><span class="gx-row__label">Saved iPhone</span><span class="gx-row__desc">No longer paired. Turn the hotspot off or pair the iPhone again in Bluetooth.</span></div>
        <button type="button" class="gx-btn gx-btn--tonal" :disabled="panBusy" @click="panAction('disable')">Turn off</button></div>
    </section>
    <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>
    <GalaxyHotspot v-if="mode === 'local'" :mode="mode" :unauthorized="unauthorized" />
    <template v-if="snapshot">
      <section class="gx-card gx-settings__section"><div class="gx-section__header"><i class="bi bi-wifi" aria-hidden="true"></i><span class="gx-section__title">Saved Wi-Fi networks</span><span v-if="snapshot.networks.length" class="gx-section__count">{{ snapshot.networks.length }}</span></div>
        <p v-if="!snapshot.networks.length" class="gx-empty">No saved Wi-Fi networks yet. Scan for nearby networks below to join one.</p>
        <p v-else class="gx-note gx-networks__caption">Joined in priority order when in range.</p>
        <div v-for="(network, index) in snapshot.networks" :key="network.uuid" class="gx-networks__item">
          <div class="gx-row gx-networks__row">
            <button type="button" class="gx-row__info gx-networks__toggle" :aria-expanded="isOpen(network)" @click="toggleNetwork(network.uuid)">
              <span class="gx-row__label">{{ index + 1 }}. {{ network.name }}</span>
              <span class="gx-row__desc">{{ networkSummary(network) }}</span>
            </button>
            <div class="gx-actions">
              <button type="button" class="gx-icon-btn" :aria-label="'Move ' + network.name + ' up'" :disabled="busy || !snapshot.editable || index === 0" @click="move(index, -1)"><i class="bi bi-arrow-up" aria-hidden="true"></i></button>
              <button type="button" class="gx-icon-btn" :aria-label="'Move ' + network.name + ' down'" :disabled="busy || !snapshot.editable || index === snapshot.networks.length - 1" @click="move(index, 1)"><i class="bi bi-arrow-down" aria-hidden="true"></i></button>
              <button v-if="snapshot.networks.length > 1" type="button" class="gx-icon-btn" :aria-label="(isOpen(network) ? 'Collapse ' : 'Configure ') + network.name" :aria-expanded="isOpen(network)" @click="toggleNetwork(network.uuid)"><i class="bi" :class="isOpen(network) ? 'bi-chevron-up' : 'bi-chevron-down'" aria-hidden="true"></i></button>
            </div>
          </div>
          <div v-show="isOpen(network)" class="gx-networks__details">
            <GalaxySettingRow :row="switchRow('Join automatically', network.autoJoin)" :index="index"
              :busy="busy" :disabled="!snapshot.editable" :save-value="(i, value) => setNetwork(network, 'autoJoin', value === 'On')" />
            <GalaxySettingRow :row="switchRow('Join while StarPort is on', network.whileDriving, 'When off, stays on the current connection until the drive ends.')" :index="index"
              :busy="busy" :disabled="!snapshot.editable || !network.autoJoin" :save-value="(i, value) => setNetwork(network, 'whileDriving', value === 'On')" />
            <GalaxySettingRow :row="choiceRow('Data limit', network.metered, ['Auto', 'Metered', 'Unmetered'], 'Metered networks skip large uploads.')" :index="index"
              :busy="busy" :disabled="!snapshot.editable" :save-value="(i, value) => setNetwork(network, 'metered', value)" />
            <div class="gx-row gx-networks__saved-actions">
              <div class="gx-row__info"><span class="gx-row__label">Connection</span><span class="gx-row__desc">{{ forgetUuid === network.uuid ? (network.connected ? 'The comma will leave this network now.' : 'Tap again to forget this network.') : network.connected ? 'Currently active' : network.signal != null ? 'Available in range' : 'Out of range' }}</span></div>
              <div class="gx-actions">
                <button v-if="!network.connected && network.signal != null" type="button" class="gx-btn gx-btn--tonal" :disabled="busy || !snapshot.editable" @click="connectSaved(network)">Connect</button>
                <button type="button" class="gx-btn" :class="forgetUuid === network.uuid ? 'gx-btn--danger' : 'gx-btn--tonal'" :disabled="busy || !snapshot.editable" @click="forgetSaved(network)">{{ forgetUuid === network.uuid ? 'Confirm forget' : 'Forget' }}</button>
                <button v-if="forgetUuid === network.uuid" type="button" class="gx-btn gx-btn--tonal" :disabled="busy" @click="forgetUuid = null">Keep</button>
              </div>
            </div>
          </div>
        </div>
        <GalaxySettingRow :row="switchRow('Pause Galaxy hotspot while joining Wi-Fi', snapshot.pauseHotspot, 'Briefly pauses the hotspot whenever the comma joins Wi-Fi. Only needed if joins disturb StarPort.')" :index="0"
          :busy="busy" :disabled="!snapshot.editable" :save-value="(index, value) => send({ action: 'pauseHotspot', value: value === 'On' })" />
      </section>
      <section class="gx-card gx-settings__section"><div class="gx-section__header"><i class="bi bi-broadcast" aria-hidden="true"></i><span class="gx-section__title">Nearby networks</span><span v-if="adding && availableNetworks.length" class="gx-section__count">{{ availableNetworks.length }}</span>
          <div class="gx-actions gx-networks__header-actions">
            <button type="button" class="gx-btn gx-btn--tonal gx-networks__header-btn" :disabled="busy || !snapshot.editable" @click="adding ? scanNetworks() : openScan()"><i class="bi bi-arrow-clockwise" aria-hidden="true"></i> {{ busy && adding ? 'Scanning…' : adding ? 'Rescan' : 'Scan' }}</button>
            <button v-if="adding" type="button" class="gx-btn gx-btn--tonal gx-networks__header-btn" :disabled="busy" @click="closeScan">Done</button>
          </div></div>
        <p v-if="!adding" class="gx-empty">Scan to find Wi-Fi networks to join.</p>
        <p v-else-if="!availableNetworks.length" class="gx-empty" role="status">{{ busy ? 'Scanning for nearby Wi-Fi networks…' : 'No new Wi-Fi networks found nearby.' }}</p>
        <template v-else><div v-for="item in availableNetworks" :key="item.ssid" class="gx-row gx-networks__row">
          <div class="gx-row__info">
            <span class="gx-row__label"><i class="bi" :class="item.security === 'open' ? 'bi-wifi' : 'bi-lock-fill'" aria-hidden="true"></i> {{ item.ssid }}</span>
            <span class="gx-row__desc">Signal {{ item.signal }}% · {{ item.security === 'open' ? 'Open' : item.security === 'unsupported' ? 'Enterprise Wi-Fi (unsupported)' : 'Password required' }}</span>
          </div>
          <button type="button" class="gx-btn gx-btn--tonal" :disabled="busy || !snapshot.editable || item.security === 'unsupported'" @click="selectAvailable(item)">Join</button>
        </div></template>
        <div class="gx-networks__subhead"><span class="gx-row__desc">Network not listed?</span><button type="button" class="gx-link gx-networks__link-btn" :disabled="busy || !snapshot.editable" @click="openHidden">Join hidden network</button></div>
      </section>
      <GxDialog v-if="joinOpen" :inert="busy" labelledby="gx-networks-join-title" describedby="gx-networks-join-note" @close="closeJoin">
        <form class="gx-networks__dialog" @submit.prevent="canSubmitJoin && submitJoin()">
          <h3 id="gx-networks-join-title">{{ hiddenOpen ? 'Join hidden network' : 'Join ' + joiningSsid }}</h3>
          <p id="gx-networks-join-note" class="gx-row__desc">Joining pauses the Galaxy hotspot for up to 30 seconds. If your phone is on it, it reconnects afterwards.</p>
          <label v-if="hiddenOpen" class="gx-networks__label">Network name (SSID)
            <input class="gx-field" type="text" v-model="hiddenSsid" maxlength="64" autocomplete="off" autofocus />
          </label>
          <label class="gx-networks__label">{{ hiddenOpen ? 'Password (blank if open)' : 'Password · 8–64 characters' }}
            <span class="gx-networks__password">
              <input class="gx-field" :type="showJoinPassword ? 'text' : 'password'" v-model="joinPassword" maxlength="64" autocomplete="new-password" :autofocus="!hiddenOpen" />
              <button type="button" class="gx-icon-btn" :aria-label="showJoinPassword ? 'Hide password' : 'Show password'" :aria-pressed="showJoinPassword" @click="showJoinPassword = !showJoinPassword"><i class="bi" :class="showJoinPassword ? 'bi-eye-slash' : 'bi-eye'" aria-hidden="true"></i></button>
            </span>
          </label>
          <GxNotice v-if="error" tone="danger">{{ error }}</GxNotice>
          <div class="gx-actions gx-settings__controls"><button type="button" class="gx-btn gx-btn--text" :disabled="busy" @click="cancelJoin">Cancel</button>
            <button type="submit" class="gx-btn" :disabled="busy || !snapshot.editable || !canSubmitJoin">{{ busy ? 'Joining…' : 'Join' }}</button></div>
        </form>
      </GxDialog>
    </template>
    <ConnectionLogs v-if="mode === 'local'" panel :on-unauthorized="unauthorized" @help="go('/logs/help/connection')" />
  </section>`,
}
