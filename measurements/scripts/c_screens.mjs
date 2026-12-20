// Part C: screenshots of the real app (stored data, GET requests only besides sign-in), installed Edge headless.
// Dashboards: demo-commander on SIM-KTM-001 (?event=), 1600x900. Field app: demo-responder (its own event), 390x844.
// The signed-in user name is masked. Usage: node c_screens.mjs [only-name]
import { createRequire } from 'node:module'
import fs from 'node:fs'
const require = createRequire((process.env.VANTA_REPO ?? 'VANTA') + '/frontend/package.json')
const { chromium } = require('@playwright/test')

const BASE = 'http://127.0.0.1:4173'
const KTM = '401b99c2-9aac-44cf-a832-ae4c1926a2f4'
const OUT = new URL('../screens', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')
const DEMO = JSON.parse(fs.readFileSync(process.env.DEMO_ACCOUNTS_FILE, 'utf-8')).accounts
const acc = (role) => DEMO.find((a) => a.role === role)
const ONLY = process.argv[2]
const log = []
fs.mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch({ channel: 'msedge', headless: true })
async function ctxFor(role, vp, extra = {}) {
  const ctx = await browser.newContext({ viewport: vp, ...extra })
  const a = acc(role)
  const r = await ctx.request.post(`${BASE}/api/v1/auth/login`, { data: { username: a.username, password: a.password } })
  if (r.status() !== 200) throw new Error(`sign-in ${role}: HTTP ${r.status()}`)
  return ctx
}
const masks = () => []
// account names shown in message lists are replaced by "[account]" in the page before the shot (display only)
const redact = (page) => page.evaluate(() => {
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  for (let n = w.nextNode(); n; n = w.nextNode()) if (/Demo (commander|coordinator|responder)/.test(n.nodeValue)) n.nodeValue = n.nodeValue.replace(/Demo (commander|coordinator|responder)/g, '[account]')
  w.currentNode = document.body
  for (let n = w.nextNode(); n; n = w.nextNode()) if (/demo-(commander|coordinator|responder)/.test(n.nodeValue)) n.nodeValue = n.nodeValue.replace(/demo-(commander|coordinator|responder)/g, '[account]')
})
async function shot(page, name, opts = {}) {
  await page.evaluate(() => document.fonts.ready)
  await page.waitForTimeout(1500)
  await redact(page)
  await page.addStyleTag({ content: '.v-topbar__user { visibility: hidden !important; }' })
  await page.screenshot({ path: `${OUT}/${name}.png`, mask: masks(page), maskColor: '#2b2f36', ...opts })
  log.push(name); console.log('saved', name)
}
const want = (n) => !ONLY || ONLY === n

const D = { width: 1600, height: 900 }
async function commanderPage() {
  const ctx = await ctxFor('commander', D)
  const page = await ctx.newPage()
  page.setDefaultTimeout(60_000)
  await page.goto(`${BASE}/commander?event=${KTM}`)
  await page.getByTestId('rec-card').first().waitFor()
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForTimeout(3000)
  return { ctx, page }
}

try {
  if (want('dashboard')) {
    const { ctx, page } = await commanderPage()
    console.log('cards', await page.getByTestId('rec-card').evaluateAll((e) => e.map((x) => x.dataset.status + ':' + x.dataset.kind).join(' ')))
    await shot(page, 'dashboard')
    await ctx.close()
  }
  for (const [name, kind] of [['approval', 'evacuation_plan'], ['evacuation', 'evacuation_plan'], ['allocation', 'resource_allocation']]) {
    if (!want(name)) continue
    const { ctx, page } = await commanderPage()
    const card = page.locator(`[data-testid=rec-card][data-kind=${kind}]`).first()
    await card.getByTestId('rec-open').click()
    await page.waitForTimeout(2500)
    if (name === 'approval') {
      const dec = page.getByTestId('decide')
      if (await dec.count()) await dec.first().scrollIntoViewIfNeeded()
      console.log('approval panel text:', (await card.innerText()).slice(0, 600).replace(/\n/g, ' | '))
    } else {
      await card.scrollIntoViewIfNeeded()
    }
    await shot(page, name)
    await ctx.close()
  }
  if (want('assistant')) {
    const { ctx, page } = await commanderPage()
    const ans = page.getByTestId('assistant-answer').filter({ hasText: 'verified word for word' }).first()
    if (await ans.count() === 0) {
      console.log('assistant: no answer with a verified quote on SIM-KTM-001; answers:', await page.getByTestId('assistant-answer').count())
      const any = page.getByTestId('assistant-answers')
      console.log((await any.innerText().catch(() => '')).slice(0, 800))
    } else {
      await ans.scrollIntoViewIfNeeded()
      const det = ans.locator('details, summary')
      if (await det.count()) await det.first().click().catch(() => {})
      await ans.getByText('verified word for word').first().scrollIntoViewIfNeeded()
      await shot(page, 'assistant')
    }
    await ctx.close()
  }
  if (want('comms')) {
    const { ctx, page } = await commanderPage()
    const m = page.getByTestId('recent-messages')
    console.log('messages shown:', await m.locator('li').count())
    if (await m.count()) { await m.scrollIntoViewIfNeeded(); await shot(page, 'comms') }
    await ctx.close()
  }
  const P = { width: 390, height: 844 }
  if (want('field_online') || want('field_offline')) {
    const ctx = await ctxFor('responder', P, { permissions: ['geolocation'], geolocation: { latitude: 37.585, longitude: 36.937 }, isMobile: true, hasTouch: true })
    const page = await ctx.newPage()
    page.setDefaultTimeout(60_000)
    const conn = page.getByTestId('conn')
    await page.goto(BASE + '/')
    await page.evaluate(async () => { await navigator.serviceWorker.ready })
    await conn.filter({ hasText: 'ONLINE' }).waitFor()
    await page.waitForTimeout(6000)
    await page.reload()
    await conn.filter({ hasText: 'ONLINE' }).waitFor()
    await page.waitForTimeout(4000)
    await page.getByText(/min by road/).first().waitFor({ timeout: 30_000 }).catch(() => console.log('route not shown'))
    await shot(page, 'field_online')
    // offline: queue one report; the browser context is closed before it reconnects, so it is never sent
    await ctx.setOffline(true)
    await conn.filter({ hasText: 'OFFLINE' }).waitFor()
    await page.getByTestId('tab-report').click()
    await page.locator('select[name=report_type]').selectOption('damage')
    await page.locator('textarea[name=description]').fill('Cracked wall at the school gate (screenshot only, never sent)')
    await page.locator('select[name=severity]').selectOption('2')
    await page.getByRole('button', { name: 'Save report' }).click()
    await page.getByText('Saved on this device').waitFor()
    await page.waitForTimeout(800)
    await shot(page, 'field_offline_report')
    await page.getByTestId('tab-map').click()
    await page.waitForTimeout(4000)
    await shot(page, 'field_offline')
    await page.getByTestId('tab-outbox').click()
    await page.waitForTimeout(1500)
    await shot(page, 'field_offline_outbox')
    await ctx.close()
  }
} finally {
  await browser.close()
  fs.writeFileSync(`${OUT}/../screens_log.txt`, log.join('\n') + '\n')
}
