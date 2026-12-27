import { reactive } from "../vendor/vue/vue.esm-browser.js"

export const BRAND_KEY = "galaxy-brand-theme"
export const DEFAULT_BRAND = "starpilot"

export const BRANDS = Object.freeze({
  starpilot: Object.freeze({
    id: "starpilot",
    label: "StarPilot",
    appName: "Galaxy",
    productName: "StarPilot",
    title: "Galaxy",
    themeColorDark: "#6f42a6",
    themeColorLight: "#7849e8",
    icon: "./assets/galaxy-icon.svg",
    bootMessage: "Plotting the stars...",
    navIcon: "bi-globe",
    darkIcon: "bi-moon-stars-fill",
    lightIcon: "bi-sun-fill",
    darkAria: "Switch to dark mode",
    lightAria: "Switch to light mode",
    description: "Cosmic purple palette with ambient starfield (default).",
  }),
  aviator: Object.freeze({
    id: "aviator",
    label: "AviatorPilot",
    appName: "Stratosphere",
    productName: "AviatorPilot",
    title: "Stratosphere · AviatorPilot",
    themeColorDark: "#0ea5e9",
    themeColorLight: "#0284c7",
    icon: "./assets/aviator-icon.svg",
    bootMessage: "Climbing to cruise altitude...",
    navIcon: "bi-cloud-check",
    darkIcon: "bi-cloud-lightning-rain-fill",
    lightIcon: "bi-cloud-sun-fill",
    darkAria: "Switch to thunderstorm night mode",
    lightAria: "Switch to sunlit clouds day mode",
    description: "Stratosphere sky-blue palette with thunderstorm night and sunlit clouds day.",
  }),
})

export const BRAND_OPTIONS = Object.freeze([BRANDS.starpilot, BRANDS.aviator])

export function normalizeBrand(value) {
  return Object.prototype.hasOwnProperty.call(BRANDS, value) ? value : DEFAULT_BRAND
}

export function storedBrand(target = globalThis) {
  try {
    return normalizeBrand(target.localStorage?.getItem(BRAND_KEY))
  } catch {
    return DEFAULT_BRAND
  }
}

export function applyBrandDocument(brandId = brandPreference.id, theme = null, target = globalThis) {
  const brand = BRANDS[normalizeBrand(brandId)]
  const doc = target.document
  if (!doc) return brand
  const root = doc.documentElement
  if (root?.dataset) {
    if (brand.id === "starpilot") delete root.dataset.brand
    else root.dataset.brand = brand.id
  }
  const activeTheme = theme || root?.dataset?.theme || "dark"
  doc.title = brand.title
  const themeMeta = doc.querySelector?.('meta[name="theme-color"]')
  if (themeMeta) themeMeta.setAttribute("content", activeTheme === "light" ? brand.themeColorLight : brand.themeColorDark)
  const favicon = doc.querySelector?.('link[rel="icon"]')
  if (favicon) favicon.setAttribute("href", brand.icon)
  const boot = doc.getElementById?.("galaxy-boot")
  if (boot) {
    const logo = boot.querySelector?.(".gx-boot__logo")
    if (logo) logo.setAttribute("src", brand.icon)
    const heading = boot.querySelector?.("h1")
    if (heading) heading.textContent = brand.appName
    const status = boot.querySelector?.("p")
    if (status && (status.textContent === BRANDS.starpilot.bootMessage || status.textContent === BRANDS.aviator.bootMessage)) {
      status.textContent = brand.bootMessage
    }
    const refresh = boot.querySelector?.("button")
    if (refresh) {
      const label = `Refresh ${brand.appName}`
      refresh.setAttribute("aria-label", label)
      refresh.setAttribute("title", label)
    }
  }
  return brand
}

export const brandPreference = reactive({
  id: storedBrand(),
  error: "",
  get current() { return BRANDS[normalizeBrand(this.id)] },
  get isAviator() { return this.id === "aviator" },
  set(value, target = globalThis) {
    const next = normalizeBrand(value)
    try {
      target.localStorage?.setItem(BRAND_KEY, next)
      if (target.localStorage && storedBrand(target) !== next) throw new Error("Storage unavailable")
      this.id = next
      this.error = ""
      applyBrandDocument(next, null, target)
      return true
    } catch {
      this.id = next
      this.error = "Your browser could not save this theme preference. It will apply for this session only."
      applyBrandDocument(next, null, target)
      return false
    }
  },
})

export const BrandThemeSwitch = {
  name: "BrandThemeSwitch",
  data: () => ({ brand: brandPreference, options: BRAND_OPTIONS }),
  template: `<div class="gx-brand-switch" role="group" aria-label="Interface theme">
    <button v-for="option in options" :key="option.id" type="button" class="gx-brand-switch__btn"
      :class="{ active: brand.id === option.id }" :aria-pressed="brand.id === option.id"
      @click="brand.set(option.id)">{{ option.label }}</button>
  </div>`,
}

export const BrandThemeCard = {
  name: "BrandThemeCard",
  components: { BrandThemeSwitch },
  data: () => ({ brand: brandPreference }),
  template: `<section class="gx-card" aria-label="Interface theme">
    <div class="gx-section__header"><i class="bi bi-palette" aria-hidden="true"></i><span class="gx-section__title">Interface theme</span></div>
    <div class="gx-row gx-brand-row">
      <div class="gx-row__info">
        <span class="gx-row__label">Whitelabel theme</span>
        <small>{{ brand.current.description }} Saved for this browser.</small>
      </div>
      <BrandThemeSwitch />
    </div>
    <p v-if="brand.error" class="gx-note gx-inset" role="alert">{{ brand.error }}</p>
  </section>`,
}
