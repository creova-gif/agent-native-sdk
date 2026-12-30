import { chromium } from 'playwright';
import fs from 'fs';

const BASE = process.env.PLANE_BASE || 'http://127.0.0.1:8400';
const VP = (process.env.VIEWPORT || '1440x900').split('x').map(Number);
const TAG = process.env.VIEWPORT ? `${VP[0]}-` : '';
const SHOTS = '/tmp/plane_dev/shots';
const DOM = '/tmp/plane_dev/dom';
const errors = [];

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: VP[0], height: VP[1] } });
const page = await ctx.newPage();
page.on('console', m => { if (m.type() === 'error') errors.push(`[console] ${m.text()}`); });
page.on('pageerror', e => errors.push(`[pageerror] ${e.message}`));

async function snap(name) {
  await page.waitForTimeout(600);
  fs.writeFileSync(`${DOM}/${TAG}${name}.html`, await page.content());
  await page.screenshot({ path: `${SHOTS}/${TAG}${name}.png`, fullPage: false });
  console.log('snap', name);
}

// login view
await page.goto(`${BASE}/console`, { waitUntil: 'networkidle' });
await snap('00-login');
// perform login
const secret = fs.readFileSync('/tmp/plane_dev/owner.secret', 'utf8').trim();
const emailInput = page.locator('input[type="email"], input[name="email"], #email, input[autocomplete="username"]').first();
await emailInput.fill('owner@dev.local');
const secretInput = page.locator('input[type="password"]').first();
await secretInput.fill(secret);
await page.locator('button[type="submit"], button:has-text("Sign in"), button:has-text("Log in"), button:has-text("Continue")').first().click();
await page.waitForLoadState('networkidle').catch(() => {});
await page.waitForTimeout(1500);
await snap('01-fleet');

const views = ['connect', 'approvals', 'keys', 'pull', 'actuate', 'billing', 'team', 'audit', 'quarantine', 'egress', 'alerts', 'settings'];
for (const v of views) {
  const btn = page.locator(`button[data-v="${v}"]`);
  if (await btn.count() === 0) { console.log('missing nav', v); continue; }
  await btn.click();
  await snap(`v-${v}`);
}
// drill into a cluster card from fleet
await page.locator('button[data-v="fleet"]').click();
await page.waitForTimeout(700);
const card = page.locator('.card').first();
if (await card.count()) { await card.click(); await snap('d-cluster-drill'); }
console.log('JS_ERRORS', JSON.stringify(errors));
await browser.close();
