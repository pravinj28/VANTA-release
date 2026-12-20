// B2 interruption (network cut after the 10th acknowledged report POST), 3 runs. Shared setup from b2_b3_field.mjs.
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
for (let rep = 1; rep <= 3; rep += 1) {
  const tag = `interrupt-r${rep}-${Date.now().toString(36)}`
  await context.setOffline(true)
  await conn.filter({ hasText: 'OFFLINE' }).waitFor({ timeout: 30_000 })
  await queue(50, true, tag)
  let ok = 0, cut = false, cutAt = null
  const onResp = async (r) => {
    if (r.request().method() === 'POST' && r.url().includes('/field-reports') && r.status() < 300) {
      ok += 1
      if (ok === 10 && !cut) { cut = true; cutAt = Date.now(); await context.setOffline(true) }
    }
  }
  page.on('response', onResp)
  await context.setOffline(false)
  for (let k = 0; k < 600 && !cut; k += 1) await page.waitForTimeout(20)
  await page.waitForTimeout(20_000)
  page.off('response', onResp)
  const midServer = (await count(tag)).length
  const midText = (await page.getByTestId('outbox-count').innerText()).replace(/,/g, ';')
  const t0 = Date.now()
  await context.setOffline(false)
  await page.getByTestId('outbox-count').filter({ hasText: /(^|[^0-9])0 waiting/ }).waitFor({ timeout: 900_000 })
  const srv = await count(tag)
  const ids = new Set(srv.map((r) => r.report_id))
  const row = { repeat: rep, reports: 50, photo: true, cut_after_acked_posts: ok, server_rows_while_offline: midServer,
    outbox_while_offline: midText, reconnect_to_empty_ms: Date.now() - t0, server_rows_final: srv.length,
    unique_ids: ids.size, duplicates: srv.length - ids.size, lost: 50 - ids.size, utc: new Date().toISOString() }
  rows.push(row); console.log(JSON.stringify(row))
}
fs.writeFileSync(`${OUT}/outbox_interrupt.csv`, [Object.keys(rows[0]).join(','), ...rows.map((r) => Object.values(r).join(','))].join('\n') + '\n')
await browser.close()
await api.dispose()
