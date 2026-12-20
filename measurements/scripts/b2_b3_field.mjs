// B2 + B3: field app outbox and offline reload, installed Microsoft Edge (headless), 390x844, account
// val-s6-responder (SIM-VAL-S6-001). Reports are written through the app's own report form while offline.
// Usage: node b2_b3_field.mjs [quick]
import { createRequire } from 'node:module'
import fs from 'node:fs'
const require = createRequire((process.env.VANTA_REPO ?? 'VANTA') + '/frontend/package.json')
const { chromium, request: pwRequest } = require('@playwright/test')

const BASE = 'http://127.0.0.1:4173'
const ACC = JSON.parse(fs.readFileSync(process.env.VAL_ACCOUNTS_FILE, 'utf-8'))
const EV = ACC.event_id
const ME = ACC.accounts.find((a) => a.username === 'val-s6-responder')
const OUT = new URL('../data', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')
const QUICK = process.argv[2] === 'quick'
const LABEL = 'VALIDATION (Section 6 paper measurements)'

const api = await pwRequest.newContext({ baseURL: BASE })
if ((await api.post('/api/v1/auth/login', { data: { username: ME.username, password: ME.password } })).status() !== 200) throw new Error('login failed')
async function serverReports() {
  const r = await api.get(`/api/v1/events/${EV}/field-reports?limit=5000`)
  return (await r.json()).reports
}

const browser = await chromium.launch({ channel: 'msedge', headless: true })
const context = await browser.newContext({ viewport: { width: 390, height: 844 }, permissions: ['geolocation'],
  geolocation: { latitude: 27.6702, longitude: 85.3498 } })
const login = await context.request.post(`${BASE}/api/v1/auth/login`, { data: { username: ME.username, password: ME.password } })
if (login.status() !== 200) throw new Error('browser login failed')
const page = await context.newPage()
page.setDefaultTimeout(60_000)
const conn = page.getByTestId('conn')
await page.goto(BASE + '/')
await page.evaluate(async () => { await navigator.serviceWorker.ready })
await conn.filter({ hasText: 'ONLINE' }).waitFor({ timeout: 60_000 })
await page.waitForTimeout(5000)                 // let the app save its data snapshots
await page.reload()
await conn.filter({ hasText: 'ONLINE' }).waitFor({ timeout: 60_000 })

// one 1280x960 JPEG made in the page (same bytes for every report)
const jpeg = Buffer.from(await page.evaluate(() => {
  const c = document.createElement('canvas'); c.width = 1280; c.height = 960
  const g = c.getContext('2d')
  for (let i = 0; i < 300; i += 1) { g.fillStyle = `hsl(${(i * 37) % 360} 60% 50%)`; g.fillRect((i * 97) % 1280, (i * 53) % 960, 120, 90) }
  return c.toDataURL('image/jpeg', 0.85).split(',')[1]
}), 'base64')
fs.writeFileSync(`${OUT}/../b2_photos/source_1280x960.jpg`, jpeg)

async function queue(n, photo, tag) {
  await page.getByTestId('tab-report').click()
  for (let i = 0; i < n; i += 1) {
    await page.locator('select[name=report_type]').selectOption('damage')
    await page.locator('textarea[name=description]').fill(`${LABEL}: outbox ${tag} report ${i + 1}`)
    await page.locator('select[name=severity]').selectOption('2')
    if (photo) {
      await page.locator('input[name=photo]').setInputFiles({ name: 'site.jpg', mimeType: 'image/jpeg', buffer: jpeg })
      await page.getByText(/^Photo \d+×\d+/).waitFor({ timeout: 30_000 })
    }
    await page.getByRole('button', { name: 'Save report' }).click()
    await page.getByText('Saved on this device').waitFor({ timeout: 30_000 })
  }
  await page.getByTestId('outbox-count').filter({ hasText: new RegExp(`(^|[^0-9])${n} waiting`) }).waitFor({ timeout: 30_000 })
}
const count = async (tag) => (await serverReports()).filter((r) => r.description.includes(`outbox ${tag} report`))

const rows = []
const sizes = QUICK ? [1] : [1, 10, 50, 100]
const reps = QUICK ? 1 : 5
for (const photo of [false, true]) {
  for (const n of sizes) {
    for (let rep = 1; rep <= reps; rep += 1) {
      const tag = `n${n}-${photo ? 'photo' : 'text'}-r${rep}-${Date.now().toString(36)}`
      await context.setOffline(true)
      await conn.filter({ hasText: 'OFFLINE' }).waitFor({ timeout: 30_000 })
      const q0 = Date.now()
      await queue(n, photo, tag)
      const queueMs = Date.now() - q0
      const t0 = Date.now()
      await context.setOffline(false)
      await page.getByTestId('outbox-count').filter({ hasText: /(^|[^0-9])0 waiting/ }).waitFor({ timeout: 900_000 })
      const ms = Date.now() - t0
      const srv = await count(tag)
      const ids = new Set(srv.map((r) => r.report_id))
      const row = { reports: n, photo, repeat: rep, queue_ms: queueMs, reconnect_to_empty_ms: ms, server_rows: srv.length,
        unique_ids: ids.size, duplicates: srv.length - ids.size, with_image: srv.filter((r) => r.has_image).length, utc: new Date().toISOString() }
      rows.push(row); console.log(JSON.stringify(row))
    }
  }
}
fs.writeFileSync(`${OUT}/outbox_sync${QUICK ? '_quick' : ''}.csv`, [Object.keys(rows[0]).join(','), ...rows.map((r) => Object.values(r).join(','))].join('\n') + '\n')

// ---- interruption: 50 reports with photos, network cut during the sync, then back --------------
if (!QUICK) {
  const tag = `interrupt-${Date.now().toString(36)}`
  await context.setOffline(true)
  await conn.filter({ hasText: 'OFFLINE' }).waitFor({ timeout: 30_000 })
  await queue(50, true, tag)
  await context.setOffline(false)
  let left = 50
  for (let k = 0; k < 600; k += 1) {
    const t = await page.getByTestId('outbox-count').innerText()
    left = Number((t.match(/(\d+) waiting/) || [])[1] ?? 50)
    if (left < 40) break
    await page.waitForTimeout(50)
  }
  await context.setOffline(true)
  await page.waitForTimeout(20_000)
  const midServer = (await count(tag)).length
  const midText = await page.getByTestId('outbox-count').innerText()
  const t0 = Date.now()
  await context.setOffline(false)
  await page.getByTestId('outbox-count').filter({ hasText: /(^|[^0-9])0 waiting/ }).waitFor({ timeout: 900_000 })
  const srv = await count(tag)
  const ids = new Set(srv.map((r) => r.report_id))
  const inter = { reports: 50, photo: true, left_in_outbox_when_cut: left, server_rows_while_cut: midServer, outbox_text_while_cut: midText.replace(/,/g, ';'),
    reconnect_to_empty_ms: Date.now() - t0, server_rows_final: srv.length, unique_ids: ids.size, duplicates: srv.length - ids.size, lost: 50 - ids.size }
  console.log(JSON.stringify(inter))
  fs.writeFileSync(`${OUT}/outbox_interrupt.csv`, Object.keys(inter).join(',') + '\n' + Object.values(inter).join(',') + '\n')

  // ---- B3: 10 reloads with the network off ------------------------------------------------------
  await context.setOffline(true)
  await conn.filter({ hasText: 'OFFLINE' }).waitFor({ timeout: 30_000 })
  const b3 = []
  for (let i = 1; i <= 10; i += 1) {
    const t0 = Date.now()
    await page.reload({ waitUntil: 'commit' })
    await page.getByTestId('tab-map').waitFor({ state: 'visible' })
    const shell = Date.now() - t0
    await conn.filter({ hasText: 'OFFLINE' }).waitFor()
    await page.getByTestId('tab-incident').click()
    await page.getByTestId('age-incident').filter({ hasText: 'SAVED COPY' }).waitFor()
    const data = Date.now() - t0
    const nav = await page.evaluate(() => { const e = performance.getEntriesByType('navigation')[0]; const p = performance.getEntriesByName('first-contentful-paint')[0]; return { dcl: e?.domContentLoadedEventEnd, fcp: p?.startTime } })
    const row = { reload: i, first_contentful_paint_ms: nav.fcp?.toFixed(1), dom_content_loaded_ms: nav.dcl?.toFixed(1), shell_visible_ms: shell, incident_saved_copy_shown_ms: data }
    b3.push(row); console.log(JSON.stringify(row))
    await page.getByTestId('tab-map').click()
  }
  fs.writeFileSync(`${OUT}/offline_reload.csv`, [Object.keys(b3[0]).join(','), ...b3.map((r) => Object.values(r).join(','))].join('\n') + '\n')
  await context.setOffline(false)
}
await browser.close()
await api.dispose()
