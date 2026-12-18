import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { test } from "node:test"
import {
  BRAND_KEY,
  BRANDS,
  DEFAULT_BRAND,
  applyBrandDocument,
  brandPreference,
  normalizeBrand,
  storedBrand,
} from "../web/js/brand.js"

function makeStorage(initial = {}) {
  const values = new Map(Object.entries(initial))
  return {
    getItem: key => (values.has(key) ? values.get(key) : null),
    setItem: (key, value) => values.set(key, String(value)),
    raw: values,
  }
}

function makeTarget(initial = {}, theme = "dark") {
  const attrs = {
    'meta[name="theme-color"]': { content: "#6f42a6" },
    'link[rel="icon"]': { href: "./assets/galaxy-icon.svg" },
    ".gx-boot__logo": { src: "./assets/galaxy-icon.svg" },
    refresh: { "aria-label": "Refresh Galaxy", title: "Refresh Galaxy" },
  }
  const el = key => ({ setAttribute: (name, value) => { attrs[key][name] = value } })
  const heading = { textContent: "Galaxy" }
  const status = { textContent: BRANDS.starpilot.bootMessage }
  const boot = {
    querySelector(selector) {
      if (selector === ".gx-boot__logo") return el(".gx-boot__logo")
      if (selector === "h1") return heading
      if (selector === "p") return status
      if (selector === "button") return el("refresh")
      return null
    },
  }
  const document = {
    title: "Galaxy",
    documentElement: { dataset: { theme } },
    querySelector: selector => (attrs[selector] ? el(selector) : null),
    getElementById: id => (id === "galaxy-boot" ? boot : null),
  }
  return {
    target: { localStorage: makeStorage(initial), document },
    document,
    attrs,
    heading,
    status,
  }
}

test("brand theme defaults cleanly to StarPilot Galaxy and ignores invalid values", () => {
  assert.equal(DEFAULT_BRAND, "starpilot")
  assert.equal(normalizeBrand(null), "starpilot")
  assert.equal(normalizeBrand("unknown"), "starpilot")
  assert.equal(normalizeBrand("aviator"), "aviator")
  assert.equal(storedBrand({ localStorage: makeStorage() }), "starpilot")
  assert.equal(storedBrand({ localStorage: makeStorage({ [BRAND_KEY]: "aviator" }) }), "aviator")
  assert.equal(storedBrand({ localStorage: makeStorage({ [BRAND_KEY]: "bogus" }) }), "starpilot")
})

test("switching between StarPilot and AviatorPilot updates storage, dataset, title, icon, and boot copy", () => {
  const env = makeTarget()
  try {
    assert.equal(brandPreference.set("aviator", env.target), true)
    assert.equal(env.target.localStorage.getItem(BRAND_KEY), "aviator")
    assert.equal(brandPreference.id, "aviator")
    assert.equal(brandPreference.isAviator, true)
    assert.equal(brandPreference.current.appName, "Stratosphere")
    assert.equal(env.document.documentElement.dataset.brand, "aviator")
    assert.equal(env.document.title, "Stratosphere · AviatorPilot")
    assert.equal(env.attrs['meta[name="theme-color"]'].content, "#0ea5e9")
    assert.equal(env.attrs['link[rel="icon"]'].href, "./assets/aviator-icon.svg")
    assert.equal(env.attrs[".gx-boot__logo"].src, "./assets/aviator-icon.svg")
    assert.equal(env.heading.textContent, "Stratosphere")
    assert.equal(env.status.textContent, "Climbing to cruise altitude...")
    assert.equal(env.attrs.refresh["aria-label"], "Refresh Stratosphere")

    applyBrandDocument("aviator", "light", env.target)
    assert.equal(env.attrs['meta[name="theme-color"]'].content, "#0284c7")

    assert.equal(brandPreference.set("starpilot", env.target), true)
    assert.equal(env.target.localStorage.getItem(BRAND_KEY), "starpilot")
    assert.equal("brand" in env.document.documentElement.dataset, false)
    assert.equal(env.document.title, "Galaxy")
    assert.equal(env.attrs['meta[name="theme-color"]'].content, "#6f42a6")
    assert.equal(env.attrs['link[rel="icon"]'].href, "./assets/galaxy-icon.svg")
    assert.equal(env.heading.textContent, "Galaxy")
    assert.equal(env.status.textContent, "Plotting the stars...")
  } finally {
    brandPreference.set("starpilot", env.target)
  }
})

test("storage failure still switches session theme and surfaces a warning", () => {
  const env = makeTarget()
  const denied = { localStorage: { setItem() { throw new Error("Denied") } }, document: env.document }
  try {
    assert.equal(brandPreference.set("aviator", denied), false)
    assert.equal(brandPreference.id, "aviator")
    assert.equal(env.document.documentElement.dataset.brand, "aviator")
    assert.ok(brandPreference.error)
  } finally {
    brandPreference.set("starpilot", env.target)
  }
})

test("Galaxy CSS scopes AviatorPilot overrides under data-brand without altering default theme", () => {
  const css = readFileSync(new URL("../web/css/brand-aviator.css", import.meta.url), "utf8")
  assert.match(css, /:root\[data-brand="aviator"\]/)
  assert.match(css, /:root\[data-brand="aviator"\]\[data-theme="light"\]/)
  assert.match(css, /\[data-brand="aviator"\] \.gx-brand\s*\{[^}]*aviator-logo\.svg/)
  const index = readFileSync(new URL("../web/index.html", import.meta.url), "utf8")
  assert.match(index, /brand-aviator\.css/)
  const settings = readFileSync(new URL("../web/js/settings.js", import.meta.url), "utf8")
  assert.match(settings, /<BrandThemeCard v-if="state\.data\?\.page === 'browser_preferences'"/)
})
