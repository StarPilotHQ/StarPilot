const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright')
const { execFileSync } = require('node:child_process')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')

const web = path.resolve(__dirname, '../../web')
const layout = JSON.parse(execFileSync(process.env.PYTHON || 'python3', ['-c',
  'import json; from openpilot.starpilot.ui.onroad_customization import default_document, customization_metadata; print(json.dumps(dict(document=default_document(), defaults=default_document(), metadata=customization_metadata(), revision="design", editable=True, valid=True, activeProfile="large", supportedProfiles=["large","compact"])))'], { encoding: 'utf8' }))
const mime = { '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.woff': 'font/woff', '.svg': 'image/svg+xml', '.png': 'image/png' }

;(async () => {
  const browser = await chromium.launch({ headless: true })
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce' })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('http://shared-design.test/**', route => {
      const pathname = new URL(route.request().url()).pathname
      if (pathname === '/api/ui/layout/preview') return route.fulfill({ status: 503, json: { error: 'Fixture has no camera frame' } })
      if (pathname.startsWith('/api/')) return route.fulfill({ json: layout })
      if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><html data-theme="dark"><head>
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <link rel="stylesheet" href="/vendor/bootstrap-icons/bootstrap-icons.min.css"><link rel="stylesheet" href="/css/galaxy.css"></head>
        <body><main class="gx-content"><div id="app"></div></main><script type="module">
        import { createApp } from '/vendor/vue/vue.esm-browser.js'
        import { OnroadLayoutPage } from '/js/onroad-layout.js'
        window.editor = createApp(OnroadLayoutPage, { mode: 'local', unauthorized() {} }).mount('#app')
        </script></body></html>` })
      return route.fulfill({ body: readFileSync(path.join(web, pathname)), contentType: mime[path.extname(pathname)] || 'application/octet-stream' })
    })
    await page.goto('http://shared-design.test/')
    await page.locator('.gx-layout__preview').waitFor()
    await page.locator('.gx-layout__layer').first().waitFor()
    const sheet = await page.evaluate(() => [...document.styleSheets].map(sheet => ({
      path: new URL(sheet.href).pathname,
      layers: [...sheet.cssRules].filter(rule => rule.constructor.name === 'CSSLayerBlockRule').map(rule => rule.name),
    })))
    assert.deepEqual(sheet, [
      { path: '/vendor/bootstrap-icons/bootstrap-icons.min.css', layers: [] },
      { path: '/css/galaxy.css', layers: ['reset', 'tokens', 'base', 'layout', 'primitives', 'views'] },
    ])
    const saved = await page.evaluate(() => JSON.stringify(editor.state.draft))
    for (const theme of ['dark', 'light']) {
      await page.locator('html').evaluate(async (el, theme) => { el.dataset.theme = theme; await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame) }, theme)
      for (const [width, height, columns] of [[320, 850, 1], [390, 844, 1], [768, 900, 1], [1280, 900, 2], [720, 440, 2]]) {
        await page.setViewportSize({ width, height })
        await page.evaluate(() => window.scrollTo(0, 0))
        const geometry = await page.evaluate(() => {
          const workspace = document.querySelector('.gx-layout__workspace')
          const savebar = document.querySelector('.gx-layout__savebar')
          const selected = document.querySelector('.gx-layout__targets .gx-segmented button[aria-pressed="true"]')
          const more = document.querySelector('.gx-layout__savebar [aria-haspopup="menu"]')
          const rect = savebar.getBoundingClientRect()
          const reference = document.createElement('span')
          reference.style.background = 'var(--primary)'
          document.body.append(reference)
          const primary = getComputedStyle(reference).backgroundColor
          reference.remove()
          return { columns: getComputedStyle(workspace).gridTemplateColumns.split(' ').length,
            sticky: getComputedStyle(savebar).position, left: rect.left, right: rect.right,
            overflow: document.documentElement.scrollWidth > innerWidth + 1,
            selected: getComputedStyle(selected).backgroundColor, primary,
            more: more.getBoundingClientRect().height }
        })
        assert.equal(geometry.columns, columns, theme + '/' + width + 'x' + height + ': responsive workspace columns')
        assert.equal(geometry.sticky, 'sticky', 'Save bar remains pinned')
        assert.equal(geometry.overflow, false, theme + '/' + width + 'x' + height + ': no horizontal overflow')
        assert.ok(geometry.left >= -1 && geometry.right <= width + 1)
        assert.equal(geometry.selected, geometry.primary, 'Selected layout target uses the shared accent')
        assert.ok(geometry.more >= 36, 'Compact actions remain reachable')
        const menuButton = page.getByRole('button', { name: 'More actions', exact: true })
        await menuButton.click()
        const menu = page.getByRole('menu', { name: 'More actions' })
        await menu.waitFor()
        assert.ok(await menu.evaluate(el => getComputedStyle(el).backgroundImage.includes('linear-gradient')), 'Menu has a solid-backed surface')
        assert.equal(await menu.evaluate(el => getComputedStyle(el).opacity), '1', 'Menu is visible with reduced motion')
        await page.keyboard.press('Escape')
        await menu.waitFor({ state: 'hidden' })
        assert.equal(await page.evaluate(() => JSON.stringify(editor.state.draft)), saved, 'Opening menus does not edit the layout')
      }
    }
    // Exercise real class combinations across layer boundaries, including both motion preferences.
    await page.evaluate(() => {
      const fixture = document.createElement('section')
      fixture.id = 'cascade-fixture'
      fixture.style.cssText = 'position:absolute;top:0;left:0;width:320px;visibility:hidden;pointer-events:none'
      fixture.innerHTML = `
        <div style="container:galaxy-header / inline-size">
          <span class="gx-status-pill gx-pill gx-pill--success">Ready</span>
          <span class="gx-status-pill gx-pill gx-pill--warn">Warning</span>
          <span class="gx-status-pill gx-pill gx-pill--danger">Error</span>
          <span class="gx-status-pill gx-pill gx-device-state">Parked</span>
        </div>
        <div class="gx-update-progress__track gx-progress">
          <div class="gx-update-progress__fill gx-progress__fill gx-update-progress__fill--indeterminate"></div>
        </div>
        <div class="gx-list"><div class="gx-row">First</div><div class="gx-row">Second</div></div>
        <div class="gx-card"><div class="gx-row">First</div></div>
        <span class="gx-step__num gx-starport-home__icon--live">✓</span>
        <ul class="gx-starport-checks"><li class="gx-starport-check--done">Done</li></ul>
        <span class="gx-navigation__save--on">★</span>
        <div class="gx-tuner">
          <nav class="gx-tuner__tabs gx-segmented"><button aria-selected="true">Overview</button><button>Review</button><button>Tune</button><button>Manual</button></nav>
          <div class="gx-card"><span class="gx-tuner__pill gx-pill">Ready</span></div>
        </div>`
      document.body.append(fixture)
    })
    for (const theme of ['dark', 'light']) {
      await page.locator('html').evaluate((el, theme) => el.dataset.theme = theme, theme)
      for (const reducedMotion of ['no-preference', 'reduce']) {
        await page.emulateMedia({ reducedMotion })
        await page.waitForTimeout(350)
        for (const width of [320, 900]) {
          await page.setViewportSize({ width: width + 30, height: 900 })
          const state = await page.locator('#cascade-fixture').evaluate((fixture, width) => {
            fixture.style.width = width + 'px'
            const style = selector => getComputedStyle(fixture.querySelector(selector))
            const color = token => {
              const probe = document.createElement('span')
              probe.style.color = 'var(' + token + ')'
              fixture.append(probe)
              const value = getComputedStyle(probe).color
              probe.remove()
              return value
            }
            const progress = fixture.querySelector('.gx-progress__fill')
            const tabs = style('.gx-tuner__tabs')
            const check = getComputedStyle(fixture.querySelector('.gx-starport-check--done'), '::before')
            return {
              tones: ['success', 'warn', 'danger'].map(tone => style('.gx-pill--' + tone).color),
              expectedTones: ['--success', '--warning', '--error'].map(color),
              statusDisplay: style('.gx-status-pill').display,
              deviceDisplay: style('.gx-device-state').display,
              progressRatio: progress.offsetWidth / progress.parentElement.clientWidth,
              animation: getComputedStyle(progress).animationName,
              borders: ['.gx-list > .gx-row:first-child', '.gx-list > .gx-row:last-child', '.gx-card > .gx-row'].map(selector => style(selector).borderTopWidth),
              checkColors: [style('.gx-starport-home__icon--live').color, check.color],
              onSuccess: color('--on-success'),
              star: style('.gx-navigation__save--on').color,
              gold: color('--gold'),
              tabPadding: [tabs.paddingTop, tabs.paddingRight, tabs.paddingBottom, tabs.paddingLeft],
              tabColumns: tabs.gridTemplateColumns.split(' ').length,
              blur: style('.gx-tuner .gx-card').backdropFilter,
              pillSize: parseFloat(style('.gx-tuner__pill').fontSize),
            }
          }, width)
          assert.deepEqual(state.tones, state.expectedTones, 'Header pills honor semantic tones')
          assert.equal(state.statusDisplay, width < 743 ? 'none' : 'inline-flex')
          assert.equal(state.deviceDisplay, 'inline-flex')
          assert.ok(Math.abs(state.progressRatio - (reducedMotion === 'reduce' ? 1 : .35)) < .01, `Update progress remains visible (${theme}/${reducedMotion}/${width}: ${state.progressRatio})`)
          assert.equal(state.animation, reducedMotion === 'reduce' ? 'none' : 'gx-update-progress')
          assert.deepEqual(state.borders, ['0px', '1px', '0px'], 'First rows have no duplicate border')
          assert.deepEqual(state.checkColors, [state.onSuccess, state.onSuccess])
          assert.equal(state.star, state.gold)
          assert.deepEqual(state.tabPadding, ['4px', '4px', '4px', '4px'])
          assert.equal(state.tabColumns, width <= 340 ? 2 : 4)
          assert.equal(state.blur, 'none')
          assert.ok(state.pillSize >= 11)
        }
      }
    }
    assert.deepEqual(errors, [])
    console.log('Layer ordering, shared controls, menu behavior, both themes, phone/desktop/landscape editor sizing and draft preservation passed.')
  } finally {
    await browser.close()
  }
})().catch(error => { console.error(error); process.exit(1) })
