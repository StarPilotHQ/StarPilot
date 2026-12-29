import { installDisclosureMotion } from './disclosure.js'
import { startLocalization } from "./localization.js"
import { rememberInstallPrompt } from "./install-app.js"
import { toggleHaptic } from "./haptics.js"
import { GxState } from "./state.js"
import { NAV } from "./bottom-nav.js"
import { ControlsCategorySelector, categoryBar } from "./controls-category-selector.js"
import { BarShortcuts, CustomizeNav } from "./customize-nav.js"
import { buildDestinations, trackVisit } from "./shortcuts.js"
import { breadcrumbsFor, categoryFor } from "./breadcrumbs.js"
import { UpdateRestart } from "./update-restart.js"
import { DeviceRestartWatch } from "./device-restart.js"
import { AppDownloadReminder, appDownloadPlatform } from "./app-reminder.js"
import { bootScreenMode, dismissBootScreen, showBootScreen, showRestartScreen } from "./boot-screen.js"
import { GxNotice } from "./notice.js"
import { createApp, reactive, defineAsyncComponent } from "../vendor/vue/vue.esm-browser.js"
import { route, navigate, navigateBack, ensureBackEntry, setRouteLeaveGuard, startRouter } from "./router.js"
import { loadStarBoard, applyStarBoard } from "./starboard.js"
import { loadCatalog } from "./startup.js"
window.addEventListener("beforeinstallprompt", rememberInstallPrompt)
installDisclosureMotion()

const Logs = page(() => import("./logs.js").then((module) => module.Logs))
import { SoftwarePage } from "./software-status.js"
const NavigationPage = page(() => import("./navigation.js").then((module) => module.NavigationPage))
const ModelsPage = page(() => import("./models.js").then((module) => module.ModelsPage))
import { SettingsPage, CONTROL_CATEGORIES, SETTINGS_SECTIONS, advancedSettingsShown, categoryDestinations, clearSettingsPages, prefetchSettingsPages, showAdvancedSettings, showSetting } from "./settings.js"
import { FavoritesPage } from "./favorites.js"
import { SettingsRecoveryPage } from "./settings-recovery.js"
import { ToggleSearch } from "./toggle-search.js"
import { SaveFeedback, reportSave } from "./save-feedback.js"
import { goToSetting } from "./alpha-why.js"
import { RestartNeeds } from "./restart-needs.js"
const FlmPage = page(() => import("./flm.js").then((module) => module.FlmPage))
import { LocalAuth } from "./auth-client.js"
import { Home } from "./home.js"
const LocalRecordingsPage = page(() => import("./record-history.js").then((module) => module.LocalRecordingsPage))
const SentryEventsPage = page(() => import("./sentry.js").then((module) => module.SentryEventsPage))
const VasmPage = page(() => import("./vasm.js").then((module) => module.VasmPage))
const PipPage = page(() => import("./pip.js").then((module) => module.PipPage))
const LiveCameraPage = page(() => import("./live-camera.js").then((module) => module.LiveCameraPage))
import { DrivingPage, drivingPage } from "./driving.js"
const LongitudinalCurvesPage = page(() => import("./longitudinal-curves.js").then((module) => module.LongitudinalCurvesPage))
import { DevicePreferencesPage, devicePage } from "./device-preferences.js"
const ControllersPage = page(() => import("./controllers.js").then((module) => module.ControllersPage))
const BluetoothPage = page(() => import("./bluetooth.js").then((module) => module.BluetoothPage))
const StarPortPage = page(() => import("./starport.js").then((module) => module.StarPortPage))
const SpotifyPage = page(() => import("./spotify.js").then((module) => module.SpotifyPage))
const OnroadLayoutPage = page(() => import("./onroad-layout.js").then((module) => module.OnroadLayoutPage))
const ModulePanels = page(() => import("./zerog-panels.js").then(module => module.ModulePanels))
const ZeroGPage = page(() => import("./zerog.js").then(module => module.ZeroGPage))
const GalaxyPage = page(() => import("./galaxy.js").then((module) => module.GalaxyPage))
const NetworksPage = page(() => import("./networks.js").then((module) => module.NetworksPage))
import { DevicePicker } from "./device-picker.js"
import { DeviceState } from "./device-state.js"
import { spawnAmbientStars, pauseStarsOnSlowFirefoxScroll } from "./ambient-stars.js"
import { createScrollBars, scrollBarsBlocked } from "./scroll-bars.js"

function page(loader) {
  return defineAsyncComponent({
    loader, delay: 150, timeout: 10000,
    loadingComponent: { components: { GxState }, template: '<GxState loading>Opening page…</GxState>' },
    errorComponent: { components: { GxState }, template: '<GxState tone="danger">This page could not open.<template #actions><button class="gx-btn" @click="reload">Reload page</button></template></GxState>',
      methods: { reload() { location.reload() } } },
    onError(_error, retry, fail, attempts) { if (attempts < 2) setTimeout(retry, 500); else fail() },
  })
}

const THEME_KEY = "galaxy-preview-theme"
const PIN_KEY = "galaxy-preview-nav-pinned"
const stored = (key) => { try { return localStorage.getItem(key) } catch { return null } }
const save = (key, value) => { try { localStorage.setItem(key, value) } catch {} }
const MOBILE_DESTINATIONS = ["/system", "/navigation", "/recordings", "/zerog"].map(path => NAV.find(item => item.path === path))
  .map(item => ({ id: "destination:" + item.path, label: item.name, icon: item.icon, path: item.path }))
const MOBILE_CATEGORIES = [...MOBILE_DESTINATIONS, ...CONTROL_CATEGORIES.filter(category => category.id !== "navigation")]
const mobileCategoryId = id => id === "navigation" || id === "zerog" ? "destination:/" + id : id

const state = reactive({
  tools: [],
  loading: true,
  updateRestarting: false,
  error: "",
  pageError: "",
  monitorMode: "sample",
  drawerOpen: false,
  barsHidden: false,
  navPinned: stored(PIN_KEY) === "true",
  theme: stored(THEME_KEY) === "light" ? "light" : "dark",
  searchPage: "",
  customize: "",
})
const updateRestart = new UpdateRestart({ publish: (waiting, error) => {
  state.updateRestarting = waiting
  if (waiting) showRestartScreen()
  else if (error) showBootScreen("failed", error, true)
  else if (bootScreenMode() === "restart" && !state.loading) dismissBootScreen()
} })
const deviceRestart = new DeviceRestartWatch({ paused: () => state.updateRestarting })
const authState = reactive({ status: "checking", error: "", localAccess: false, gatewayAccess: false })
const authForm = reactive({ password: "" })
const auth = new LocalAuth({ publish: (update) => {
  Object.assign(authState, update)
  if (update.status === "authenticated") {
    prefetchSettingsPages(() => auth.expired())
    loadStarBoard().then(surfaces => { authState.surfaces = surfaces || [] })
  } else if (["login", "gateway_login", "setup_required", "unavailable", "checking"].includes(update.status)) {
    clearSettingsPages()
    authState.surfaces = []
    applyStarBoard(null)
  }
  if (update.status === "unavailable") scheduleReconnect()
} })



createApp({
  components: { ModulePanels, FavoritesPage, AppDownloadReminder, ControlsCategorySelector, CustomizeNav, BarShortcuts, Home, Logs, SoftwarePage, NavigationPage, ModelsPage, SettingsPage, SettingsRecoveryPage, ToggleSearch, SaveFeedback, RestartNeeds, FlmPage, LocalRecordingsPage, SentryEventsPage, VasmPage, PipPage, LiveCameraPage, DrivingPage, DevicePreferencesPage, BluetoothPage, ControllersPage, StarPortPage, SpotifyPage, LongitudinalCurvesPage, OnroadLayoutPage, ZeroGPage, GalaxyPage, NetworksPage, DevicePicker, DeviceState },
  data: () => ({ state, authState, authForm, route, NAV, CONTROL_CATEGORIES, MOBILE_CATEGORIES, restingCategory: "", routeDirection: 1, updateRestart, deviceRestart, nextLayoutLeavePresentation: "inline" }),
  computed: {
    moduleSurface() {
      if (!this.authState.surfaces?.length || this.authState.status !== "authenticated") return ""
      const target = route.path === "/model_laboratory" ? "galaxy.models" : "galaxy." + (route.path.split("/")[1] || "home")
      return this.authState.surfaces.includes(target) ? target : ""
    },
    visibleTools() { return state.tools.filter(tool => tool.visibility !== "authenticated" ||
      (state.monitorMode === "local" && authState.status === "authenticated")).sort((a, b) =>
        Number(a.path === "/galaxy") - Number(b.path === "/galaxy")) },
    destinations() {
      const tools = this.visibleTools
      return buildDestinations({ nav: NAV, categories: CONTROL_CATEGORIES, tools, categoryTools: category => categoryDestinations(category, tools) })
    },
    activeCategoryPath() {
      if (this.barPage) return "/controls/category/" + this.barPage.selected
      // The menu already highlights Navigation as its own page.
      return this.barCategory && !this.isActive("/navigation") ? "/controls/category/" + this.barCategory : ""
    },
    breadcrumbs() {
      return breadcrumbsFor(route.path, { nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations: this.destinations,
        title: categoryBar.title?.path === route.path ? categoryBar.title.name : "" })
    },
    menuItems() { return NAV.filter(item => item.path !== "/settings") },
    // The bottom bar's category: the open Controls page's own choice, else the category that holds this page.
    barPage() { return categoryBar.page },
    barPath() { return this.barPage ? "/controls/category/" + this.barPage.selected : route.path },
    barCategory() { return this.barPage ? this.barPage.selected : MOBILE_DESTINATIONS.find(item => this.isActive(item.path))?.id || categoryFor(route.path, { nav: NAV, categories: CONTROL_CATEGORIES, sections: SETTINGS_SECTIONS, destinations: this.destinations }) },
    currentTool() { return state.tools.find((tool) => this.isActive(tool.path)) },
    controlsPage() { return route.path.startsWith("/controls/page/") ? route.path.slice("/controls/page/".length) : "" },
    controlsCategory() {
      if (route.path.startsWith("/controls/category/zerog/")) return "zerog"
      return route.path.startsWith("/controls/category/") ? route.path.slice("/controls/category/".length) : ""
    },
    drivingSettingsPage() { return drivingPage(route.path) },
    deviceSettingsPage() { return devicePage(route.path) },
    pageName() {
      if (route.path === "/bluetooth/controllers") return "Controllers"
      if (route.path === "/bluetooth/uniden") return "Uniden"
      if (this.currentTool) return this.currentTool.name
      if (route.path === "/device-preferences") return "Force Drive State"
      return NAV.find((item) => item.path === route.path)?.name || "This page"
    },
    isLight() { return state.theme === "light" },
    connectionLabel() {
      if (state.monitorMode !== "local") return "Preview"
      if (authState.status === "authenticated") return authState.localAccess ? "Local connection" : "Remote connection"
      return authState.status === "checking" ? "Connecting…" : "Not connected"
    },
  },
  errorCaptured(error, _instance, info) {
    console.error("Galaxy page error", info, error)
    if (updateRestart.prepared) updateRestart.start(updateRestart.prepared, { provisional: true })
    else state.pageError = "This page could not finish loading."
    return false
  },
  watch: { barCategory(id) { if (id) this.restingCategory = id },
    'route.path'(path, previous) {
    state.barsHidden = false
    this.scrollBars?.reset(window.scrollY)
    state.pageError = ""
    if (path !== "/settings") state.searchPage = ""
    else if (route.view.searchPage !== undefined) state.searchPage = route.view.searchPage
    this.routeDirection = route.direction < 0 ? -1 : 1
    trackVisit(path, this.destinations)
  } },
  methods: {
    toggleHaptic, mobileCategoryId,
    setPageActive(element, active) { element.inert = !active; element.setAttribute("aria-hidden", String(!active)) },
    reloadPage() { location.reload() },
    go(path) { navigate(path, () => { state.drawerOpen = false; state.searchPage = "" }) },
    goFromMenu(path) {
      state.drawerOpen = false
      if (path === route.path) return
      this.nextLayoutLeavePresentation = "modal"
      this.go(path)
    },
    openCategoryFromMenu(category) {
      const path = "/controls/category/" + category.id
      if (path === route.path && categoryBar.page) { state.drawerOpen = false; categoryBar.page.select(category) }
      else this.goFromMenu(path)
    },
    openSearchHit(hit) {
      navigate(hit.path || "/settings", () => {
        state.drawerOpen = false
        state.searchPage = hit.page || ""
        if (hit.advanced && !advancedSettingsShown()) reportSave(showAdvancedSettings)
        if (hit.setting) { showSetting(hit.setting); goToSetting(hit.setting, hit.path) }
      })
    },
    returnFromSearch() { state.searchPage = "" },
    returnToDriving() { this.go("/driving") },
    returnToDevice() { this.go("/device-preferences") },
    ensureBackEntry,
    routeBack() { state.drawerOpen = false; navigateBack() },
    openBarShortcut(path) {
      if (path === "/settings" && path === route.path && categoryBar.page?.selected === "models") path = "/controls/category/driving"
      const category = CONTROL_CATEGORIES.find(item => "/controls/category/" + item.id === path)
      if (category && path === route.path && categoryBar.page) categoryBar.page.select(category)
      else this.go(path)
    },
    selectBarCategory(category) {
      if (category.path) this.go(category.path)
      else if (categoryBar.page) categoryBar.page.select(category)
      else this.go("/controls/category/" + category.id)
    },
    toggleTheme() {
      state.theme = this.isLight ? "dark" : "light"
      document.documentElement.dataset.theme = state.theme
      save(THEME_KEY, state.theme)
    },
    togglePin() {
      state.navPinned = !state.navPinned
      state.drawerOpen = state.navPinned
      save(PIN_KEY, String(state.navPinned))
    },
    isActive(path) {
      if (path === "/zerog" && (this.barPage?.selected || this.controlsCategory) === "zerog") return true
      if (path === "/galaxy" && ["/networks", "/bluetooth", "/spotify"].some(child =>
        route.path === child || route.path.startsWith(child + "/"))) return true
      return route.path === path || route.path.startsWith(path + "/")
    },
    async signIn() {
      const password = authForm.password
      authForm.password = ""
      await auth.login(password)
    },
    async signOut() { await auth.logout() },
    sessionExpired() { if (initializing) return; auth.expired(); initialize() },
  },
  mounted() {
    try { this.restingCategory ||= localStorage.getItem("gx-controls-category") || "" } catch {}
    this.scrollBars = createScrollBars(window.scrollY)
    this.onPageScroll = () => {
      const blocked = scrollBarsBlocked(state, document)
      state.barsHidden = this.scrollBars.scroll(window.scrollY, blocked, state.barsHidden)
    }
    this.onPageFocus = event => {
      if (!event.target.closest?.('.gx-appbar, .gx-bottom-bar')) return
      state.barsHidden = false
      this.scrollBars.reset(window.scrollY)
    }
    window.addEventListener('scroll', this.onPageScroll, { passive: true })
    window.addEventListener('focusin', this.onPageFocus)
    this.onDrawerKey = event => {
      if (event.key !== 'Escape' || !state.drawerOpen || state.navPinned || document.querySelector('dialog[open]')) return
      state.drawerOpen = false
      this.$refs.menuButton?.focus()
    }
    window.addEventListener('keydown', this.onDrawerKey)
    this.stopLocalization = startLocalization()
    document.documentElement.dataset.theme = state.theme
    document.documentElement.classList.toggle("gx-ios-safari", appDownloadPlatform() === "ios" && navigator.standalone !== true)
    this.visibility = () => {
      if (!document.hidden) deviceRestart.wake()
      clearTimeout(reconnectTimer)
      reconnectTimer = null
      if (!document.hidden && (state.error || authState.status === "unavailable") && !initializing) initialize()
    }
    document.addEventListener("visibilitychange", this.visibility)
    window.addEventListener("pageshow", this.visibility)
    setRouteLeaveGuard((proceed, { back } = {}) => {
      if (back && this.$refs.activeSettings?.navigateBack()) return
      if (back && state.searchPage) { this.returnFromSearch(); return }
      const presentation = this.nextLayoutLeavePresentation
      this.nextLayoutLeavePresentation = "inline"
      if (this.$refs.activeFavorites?.busy) return
      if (this.$refs.activeLayout) this.$refs.activeLayout.requestLeave(proceed, presentation)
      else if (this.$refs.activeSettings) this.$refs.activeSettings.requestRouteLeave(proceed)
      else if (this.$refs.activeBluetooth) this.$refs.activeBluetooth.requestLeave(proceed, presentation)
      else proceed()
    })
  },
  beforeUnmount() {
    window.removeEventListener('scroll', this.onPageScroll)
    window.removeEventListener('focusin', this.onPageFocus)
    window.removeEventListener('keydown', this.onDrawerKey)
    this.stopLocalization?.()
    reconnectEnabled = false
    clearTimeout(reconnectTimer)
    startupGeneration++
    document.removeEventListener("visibilitychange", this.visibility)
    window.removeEventListener("pageshow", this.visibility)
    deviceRestart.stop()
  },
  template: `
    <div class="gx-app" :class="{'gx-nav-pinned':state.navPinned, 'gx-bars-hidden':state.barsHidden}" :inert="state.updateRestarting" @change.capture="toggleHaptic">
      <AppDownloadReminder v-if="route.path === '/' && !state.loading && !state.updateRestarting && (state.monitorMode !== 'local' || authState.status === 'authenticated')" />
      <header class="gx-appbar" :class="{'gx-appbar--root': route.path === '/'}">
        <button type="button" class="gx-icon-btn gx-appbar__back gx-back-btn" aria-label="Back" @click="routeBack"><i class="bi bi-arrow-left"></i></button>
        <div class="gx-appbar__pill">
          <button type="button" class="gx-appbar__home" aria-label="Galaxy Home" @click="go('/')"><span class="gx-brand" aria-hidden="true"></span><span class="gx-appbar__title">Galaxy</span></button>
          <ToggleSearch :enabled="!state.loading" :settings-enabled="state.monitorMode === 'local' && authState.status === 'authenticated'"
            :tools="visibleTools" :unauthorized="sessionExpired" :open-page="openSearchHit" />
          <div class="gx-appbar__right">
            <DeviceState v-if="state.monitorMode === 'local' && authState.status === 'authenticated'" :unauthorized="sessionExpired" :connection="connectionLabel" />
            <span v-else class="gx-status-pill gx-pill"><span class="gx-status-dot offline"></span>{{ connectionLabel }}</span>
            <button v-if="state.monitorMode === 'local' && authState.status === 'authenticated' && !authState.localAccess && !authState.gatewayAccess" type="button" class="gx-btn gx-btn--tonal" @click="signOut">Sign out</button></div>
        </div>
        <button type="button" class="gx-icon-btn gx-theme-toggle" :aria-label="isLight ? 'Switch to dark mode' : 'Switch to light mode'" @click="toggleTheme"><i class="bi" :class="isLight ? 'bi-moon-stars-fill' : 'bi-sun-fill'"></i></button>
        <button type="button" class="gx-icon-btn gx-appbar__menu" ref="menuButton" aria-label="Menu" @click="state.drawerOpen=true"><i class="bi bi-list"></i></button>
      </header>
      <div v-if="state.drawerOpen && !state.navPinned" class="gx-underlay" @click="state.drawerOpen=false"></div>
      <aside class="gx-drawer" :class="{open:state.drawerOpen || state.navPinned}" :inert="!state.drawerOpen && !state.navPinned" aria-label="Galaxy navigation">
        <div class="gx-drawer__header"><span class="gx-brand" aria-hidden="true"></span><span class="gx-drawer-title">Galaxy</span><button type="button" class="gx-icon-btn gx-drawer__pin" :aria-pressed="state.navPinned" :aria-label="state.navPinned ? 'Unpin navigation' : 'Pin navigation'" @click="togglePin"><i class="bi" :class="state.navPinned ? 'bi-pin-angle-fill' : 'bi-pin-angle'"></i></button></div>
        <div class="gx-nav-section"><div class="gx-nav-section__title">Main</div>
          <button v-for="item in menuItems" :key="item.path" type="button" class="gx-nav-item" :class="{active:isActive(item.path)}" :aria-current="isActive(item.path) ? 'page' : null" @click="goFromMenu(item.path)"><i class="bi" :class="item.icon" aria-hidden="true"></i><span>{{ item.name }}</span></button>        </div>
        <div class="gx-nav-section gx-nav-section--controls"><div class="gx-nav-section__title">Settings</div>
          <button v-for="category in CONTROL_CATEGORIES" :key="category.id" type="button" class="gx-nav-item" :class="{active:activeCategoryPath === '/controls/category/' + category.id}" :aria-current="activeCategoryPath === '/controls/category/' + category.id ? 'page' : null" @click="openCategoryFromMenu(category)"><i class="bi" :class="category.icon" aria-hidden="true"></i><span>{{ category.label }}</span></button>
        </div>
        <div class="gx-nav-footer"><DevicePicker />
        </div>
      </aside>
      <main class="gx-content" :style="{'--route-direction': routeDirection}">
        <div class="gx-mobile-device-picker"><DevicePicker /></div>
        <RestartNeeds v-if="state.monitorMode === 'local' && authState.status === 'authenticated' && !state.loading" />
        <nav v-if="breadcrumbs.length > 1" class="gx-breadcrumbs" aria-label="Breadcrumb"><ol>
          <li v-for="crumb in breadcrumbs" :key="crumb.path"><span v-if="crumb.current" class="gx-breadcrumbs__current" aria-current="page">{{ crumb.name }}</span><button v-else type="button" class="gx-breadcrumbs__link" @click="go(crumb.path)">{{ crumb.name }}</button></li>
        </ol></nav>
        <div class="gx-route-stage">
        <Transition name="gx-route" @before-enter="setPageActive($event, true)" @before-leave="setPageActive($event, false)"><div class="gx-route" :key="isActive('/recordings') ? '/recordings' : route.path.startsWith('/navigation') ? '/navigation' : route.path">
        <template v-if="state.loading && !state.error"></template>
        <GxNotice v-else-if="state.error" tone="danger">{{ state.error }}</GxNotice>
        <section v-else-if="state.monitorMode === 'local' && authState.status !== 'authenticated'" class="gx-card gx-auth gx-card--flush-header" aria-label="Galaxy sign in">
          <div class="gx-section__header"><i class="bi bi-shield-lock"></i><h2 class="gx-section__title">Galaxy access</h2></div>
          <p v-if="authState.status === 'checking'">Checking Galaxy access…</p>
          <p v-else-if="authState.status === 'setup_required'">Remote Galaxy access is not configured.</p>
          <p v-else-if="authState.status === 'unavailable'">Galaxy access is unavailable.</p>
          <p v-else-if="authState.status === 'gateway_login'"><a class="gx-btn" href="/">Reconnect to Galaxy</a></p>
          <form v-else @submit.prevent="signIn"><label for="galaxy-password">Password</label><input id="galaxy-password" class="gx-field" type="password" v-model="authForm.password" minlength="8" maxlength="255" autocomplete="current-password" required><button class="gx-btn" type="submit">Sign in</button></form>
          <GxNotice v-if="authState.error" tone="danger">{{ authState.error }}</GxNotice>

        </section>
        <GxNotice v-else-if="state.pageError" tone="danger">{{ state.pageError }} <template #actions><button class="gx-btn" @click="reloadPage">Reload page</button></template></GxNotice>
        <Home v-else-if="route.path === '/'" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" :destinations="destinations" @customize="state.customize = 'home'" />
        <LocalRecordingsPage v-else-if="isActive('/recordings')" :mode="state.monitorMode" :remote="!authState.localAccess" :unauthorized="sessionExpired" :route-path="route.path" :go="go" />
        <SentryEventsPage v-else-if="['/cameras/events', '/cameras/sentry-settings', '/controls/page/sentry'].includes(route.path)" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" :initial-tab="route.path === '/cameras/events' ? 'events' : 'settings'" />
        <PipPage v-else-if="['/cameras/pip', '/controls/page/pip'].includes(route.path)" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <LiveCameraPage v-else-if="route.path === '/cameras/live'" :mode="state.monitorMode" :unauthorized="sessionExpired" />
        <VasmPage v-else-if="['/cameras/vasm', '/controls/page/vasm'].includes(route.path)" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="route.path === '/tools'" :mode="state.monitorMode" :unauthorized="sessionExpired" :tools="visibleTools" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="route.path === '/developer/connect'" :mode="state.monitorMode" :unauthorized="sessionExpired" initial-page="developer" initial-section="device" />
        <ZeroGPage v-else-if="route.path === '/zerog'" :unauthorized="sessionExpired" />
        <GalaxyPage v-else-if="route.path === '/galaxy'" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <NetworksPage v-else-if="route.path === '/networks'" :go="go" :mode="state.monitorMode" :unauthorized="sessionExpired" />
        <OnroadLayoutPage ref="activeLayout" v-else-if="['/theme_maker', '/theme_maker/starport'].includes(route.path)" :key="'layout:' + route.path" :projection="route.path === '/theme_maker/starport'" :mode="state.monitorMode" :unauthorized="sessionExpired" @target="go($event === 'projection' ? '/theme_maker/starport' : '/theme_maker')" @close="routeBack" />
        <SettingsPage v-else-if="route.path === '/appearance'" :mode="state.monitorMode" :unauthorized="sessionExpired" initial-page="display" title="Display" :return-to="routeBack" />
        <SettingsRecoveryPage v-else-if="route.path === '/settings/recovery'" :mode="state.monitorMode" :unauthorized="sessionExpired" />
        <Logs v-else-if="route.path.startsWith('/logs/') || ['/troubleshoot', '/manage_tmux'].includes(route.path)" :path="route.path === '/troubleshoot' ? '/logs/troubleshoot' : route.path === '/manage_tmux' ? '/logs/tmux' : route.path" :mode="state.monitorMode" :unauthorized="sessionExpired" :local-routes="state.monitorMode === 'local' && authState.localAccess" />
        <SoftwarePage v-else-if="route.path === '/system'" :mode="state.monitorMode" :unauthorized="sessionExpired" :restarting="baseline => updateRestart.start({ ...baseline, instance: deviceRestart.instance })"
          :preparing="baseline => updateRestart.prepare({ ...baseline, instance: deviceRestart.instance })" :cancel-preparation="() => updateRestart.cancelPreparation()" />
        <NavigationPage v-else-if="['/navigation', '/navigation/maps', '/navigation/setup', '/navigation/experimental'].includes(route.path)" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" :view="route.path === '/navigation/maps' ? 'maps' : ['/navigation/setup', '/navigation/experimental'].includes(route.path) ? route.path.slice(12) : 'destination'" />
        <ModelsPage v-else-if="route.path === '/model_laboratory'" :mode="state.monitorMode" :unauthorized="sessionExpired" focus="laboratory" />
        <BluetoothPage ref="activeBluetooth" v-else-if="['/bluetooth', '/bluetooth/uniden'].includes(route.path)" :uniden-settings="route.path === '/bluetooth/uniden'" :key="'bluetooth:' + route.path" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <ControllersPage v-else-if="route.path === '/bluetooth/controllers'" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <StarPortPage v-else-if="route.path === '/starport'" :mode="state.monitorMode" :local-access="authState.localAccess" :unauthorized="sessionExpired" />
        <SpotifyPage v-else-if="['/starport/audio', '/spotify'].includes(route.path)" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="route.path === '/settings/vehicle'" :mode="state.monitorMode" :unauthorized="sessionExpired" initial-section="vehicle" />
        <DevicePreferencesPage v-else-if="route.path === '/device-preferences'" :mode="state.monitorMode" :go="go" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="deviceSettingsPage" :key="deviceSettingsPage" :mode="state.monitorMode" :unauthorized="sessionExpired" :initial-page="deviceSettingsPage" :title="deviceSettingsPage === 'sounds' ? 'Sounds & Alerts' : 'Display'" :return-to="returnToDevice" />
        <DrivingPage v-else-if="route.path === '/driving'" :mode="state.monitorMode" :go="go" />
        <LongitudinalCurvesPage v-else-if="route.path === '/driving/longitudinal-curves'" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="drivingSettingsPage" :key="drivingSettingsPage" :mode="state.monitorMode" :unauthorized="sessionExpired" :initial-page="drivingSettingsPage" :title="'Driving settings · ' + drivingSettingsPage.replaceAll('_', ' ')" page-title :return-to="returnToDriving" />
        <FavoritesPage ref="activeFavorites" v-else-if="controlsPage === 'favorites'" :mode="state.monitorMode" :unauthorized="sessionExpired" @close="routeBack" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="controlsPage" :key="controlsPage" :mode="state.monitorMode" :unauthorized="sessionExpired" :initial-page="controlsPage" title="Settings" page-title :return-to="routeBack" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="controlsCategory" :key="controlsCategory" :mode="state.monitorMode" :unauthorized="sessionExpired" :initial-section="controlsCategory" :tools="visibleTools" />
        <SettingsPage @nested="ensureBackEntry" ref="activeSettings" v-else-if="route.path === '/settings'" :key="state.searchPage || 'hub'" :mode="state.monitorMode" :unauthorized="sessionExpired"
          :initial-page="state.searchPage || 'hub'" :tools="visibleTools" :return-to="state.searchPage ? returnFromSearch : null" />
        <FlmPage v-else-if="['/tuning', '/tuning/flm', '/tuning/plots'].includes(route.path)" :initial-view="route.path === '/tuning/plots' ? 'plots' : 'overview'" :mode="state.monitorMode" :unauthorized="sessionExpired" :go="go" />
        <GxState v-else :title="pageName">This capability is unavailable in this build. No operation was attempted.</GxState>
        <ModulePanels v-if="moduleSurface" :key="moduleSurface" :surface="moduleSurface" />
      </div></Transition></div></main>
      <nav class="gx-bottom-bar" aria-label="Primary navigation">
        <button type="button" class="gx-bottom-bar__home" :class="{active: route.path === '/'}" :aria-current="route.path === '/' ? 'page' : null" aria-label="Home" @click="go('/')"><i class="bi" :class="route.path === '/' ? 'bi-house-fill' : 'bi-house'" aria-hidden="true"></i></button>
        <ControlsCategorySelector v-if="state.monitorMode === 'local' && authState.status === 'authenticated'" :categories="MOBILE_CATEGORIES" :selected="mobileCategoryId(barCategory)" :resting="mobileCategoryId(restingCategory)" :disabled="!!barPage?.busy" @select="selectBarCategory"
          @edit="state.customize = 'bar'" v-slot="{ toggle }">
          <BarShortcuts :destinations="destinations" :current="barPath" @go="openBarShortcut" @more="toggle" @edit="state.customize = 'bar'" />
        </ControlsCategorySelector>
      </nav>
      <CustomizeNav v-if="state.customize" :bar="state.customize === 'bar'" :destinations="destinations" @close="state.customize = ''" />
      <SaveFeedback />
    </div>
  `,
}).component("GxState", GxState).component("GxNotice", GxNotice).mount("#galaxy-app")

const galaxyBackground = document.getElementById("galaxy-bg")
spawnAmbientStars(galaxyBackground)
pauseStarsOnSlowFirefoxScroll(galaxyBackground)

startRouter()

let startupGeneration = 0
let reconnectTimer = null
let initializing = false
let reconnectEnabled = true
function scheduleReconnect() {
  if (!reconnectEnabled || document.hidden || initializing || reconnectTimer !== null) return
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    if (reconnectEnabled && !document.hidden && !initializing && (state.error || authState.status === "unavailable")) initialize()
  }, 3000)
}
async function initialize() {
  const generation = ++startupGeneration
  initializing = true
  clearTimeout(reconnectTimer)
  reconnectTimer = null
  state.loading = !state.tools.length
  if (state.loading && !state.updateRestarting) showBootScreen("connecting", "Connecting to your device…")
  try {
    const catalog = await loadCatalog()
    if (generation !== startupGeneration) return
    state.monitorMode = catalog.mode
    deviceRestart.track(catalog.instance)
    state.tools = catalog.tools
    state.error = ""
    if (state.monitorMode === "local") await auth.check()
    else authState.status = "preview"
  } catch {
    if (generation === startupGeneration) state.error = "Galaxy could not connect. Reconnecting automatically…"
  } finally {
    if (generation === startupGeneration) {
      state.loading = false
      if (bootScreenMode() === "connecting") dismissBootScreen()
      initializing = false
      if (state.error || authState.status === "unavailable") scheduleReconnect()
    }
  }
}
initialize()
