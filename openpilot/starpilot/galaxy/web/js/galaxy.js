import { BluetoothTabs } from './bluetooth-tabs.js'
import { WikiHelp } from './wiki-help.js'
import { AppStoreLinks } from './app-downloads.js'
import { InstallApp } from './install-app.js'
import { RemoteAccess } from './remote-access.js'
import { CompanionUpdates } from './companion-updates.js'
import { brandPreference, BrandThemeCard } from './brand.js'

export const GalaxyPage = {
  name: 'GalaxyPage',
  components: { WikiHelp, AppStoreLinks, InstallApp, RemoteAccess, CompanionUpdates, BluetoothTabs, BrandThemeCard },
  props: {
    mode: { type: String, required: true }, unauthorized: { type: Function, required: true },
    go: { type: Function, default: path => { location.hash = path } },
  },
  data: () => ({ url: '', brand: brandPreference }),
  template: `<div class="gx-settings gx-tunnel">
    <header class="gx-settings__header gx-page-header">
      <div><h2 v-if="!brand.isAviator">Galaxy Access &amp; Connections</h2><h2 v-else>{{ brand.current.appName }} Access &amp; Connections</h2><p>Remote access, app setup, networks, Bluetooth, and peripherals.</p></div>
      <div class="gx-actions">
        <button type="button" class="gx-btn gx-btn--tonal" @click="go('/logs/help')">Get help</button>
        <WikiHelp />
      </div>
    </header>
    <BluetoothTabs active="access" :go="go" />
    <ol class="gx-steps">
      <RemoteAccess title="Set up remote access" :mode="mode" :unauthorized="unauthorized" @link="url = $event" />
      <li class="gx-card gx-step" aria-label="Get the app">
        <div class="gx-step__head"><span class="gx-step__num" aria-hidden="true">2</span>
          <div><h3>Get the app</h3><p>Choose the phone app or install {{ brand.current.appName }} in your browser.</p></div></div>
        <div class="gx-step__body">
          <AppStoreLinks><InstallApp :url="url" /></AppStoreLinks>
          <p class="gx-note">Connect through your Firestar Link, nearby Wi-Fi, or Bluetooth.</p>
          <CompanionUpdates :mode="mode" :unauthorized="unauthorized" />
        </div>
      </li>
    </ol>
    <BrandThemeCard />
  </div>`,
}
