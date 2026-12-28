import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

async function load(name) {
  const source = readFileSync(new URL(`../src/${name}.ts`, import.meta.url), 'utf8')
  const compiled = ts.transpileModule(source.replace('import.meta.env.BASE_URL', '"/panel/"'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText
  return import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))
}

const { api } = await load('api')
const { canStartRenewal, localTime, newRenewalAlerts, officialRenewal, quotaExpiry, recheckMessage, renewalAlert, renewalResult, tokenState } = await load('twelveZXRenewalDisplay')
const due = { account_id: 1, status: 'success', auto_enabled: false, renewal_status: 'idle', reminder_due: true }

test('12ZX polling, refreshing, toggling automation and running a background attempt are independent actions', async (t) => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.method ?? 'GET', options.body])
    return Response.json({})
  })
  await api.twelveZXRenewal()
  await api.checkTwelveZXRenewal()
  await api.saveTwelveZXRenewalSettings(7, true)
  await api.saveTwelveZXRenewalSettings(7, false)
  await api.runTwelveZXRenewal(8)
  const root = '/panel/api/12zx-renewal'
  assert.deepEqual(calls, [
    [root, 'GET', undefined],
    [root + '/check', 'POST', undefined],
    [root + '/7/settings', 'PUT', '{"enabled":true}'],
    [root + '/7/settings', 'PUT', '{"enabled":false}'],
    [root + '/8/run', 'POST', '{"interactive":false}'],
  ])
})

test('manual renewal works with automation off but requires a current due item and a capable backend', () => {
  assert.equal(canStartRenewal(due), true)
  assert.equal(canStartRenewal({ ...due, auto_enabled: true, renewal_status: 'needs_verification' }), true)
  for (const change of [
    { status: 'error' }, { status: 'pending' }, { auto_enabled: undefined },
    { renewal_status: 'running' }, { reminder_due: false },
  ]) assert.equal(canStartRenewal({ ...due, ...change }), false)
})

test('manual handoff links only to the official page, without account data or a browser job', () => {
  const item = { ...due, base_url: 'https://example.com', account_name: 'private', key_due_count: 1, balance_due: false }
  assert.equal(officialRenewal(item).href, 'https://api.12zx.net/tokens')
  assert.match(officialRenewal(item).hint, /无需勾选余额/)
  assert.match(officialRenewal({ ...item, balance_due: true }).hint, /同时续期/)
  assert.equal(officialRenewal({ ...item, key_due_count: 0, balance_due: true }).href, 'https://api.12zx.net/dashboard')
  assert.equal(officialRenewal({ ...item, renewal_status: 'running' }), null)
  assert.equal(officialRenewal({ ...item, reminder_due: false }), null)
  const source = readFileSync(new URL('../src/TwelveZXRenewalBell.tsx', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /打开续期窗口/)
  assert.match(source, /await api\.runTwelveZXRenewal\(item\.account_id\)/)
  assert.match(source, /href=\{manual\.href\} target="_blank" rel="noopener noreferrer"/)
})

test('returning from the site only credits extended expiries for the selected account and token', () => {
  const now = 1_800_000_000
  const before = { ...due, account_name: 'Main', tokens: [{ id: 22, reminder_due: true, status: 1, expired_time: now - 300 }],
    balance_due: true, balance: 4, nearest_expiry_at: now + 60 }
  const after = { ...before, tokens: [{ id: 22, status: 1, expired_time: now + 86400 }], nearest_expiry_at: now + 86400 }
  const result = (changes) => recheckMessage(before, { ...after, ...changes }, now * 1000)
  assert.match(result({}), /2\/2/)
  assert.match(result({ tokens: [] }), /1\/2/)
  assert.match(result({ balance: 0 }), /1\/2/)
  assert.match(result({ ...before, reminder_due: false }), /暂未检测/)
  assert.match(result({ tokens: [{ ...after.tokens[0], id: 23 }], nearest_expiry_at: null }), /暂未检测/)
  assert.match(result({ tokens: [{ ...after.tokens[0], expired_time: now - 1 }], balance: 0 }), /暂未检测/)
  assert.match(result({ account_id: 2 }), /无法核实/)
  assert.match(result({ status: 'error' }), /无法核实/)
  assert.match(recheckMessage(before, undefined), /无法核实/)
})

test('an earlier verification prompt does not send the user back to the failed window', () => {
  const item = { ...due, renewal_status: 'needs_verification', renewal_message: '旧的窗口提示' }
  assert.equal(renewalResult(item).message, null)
  assert.equal(renewalResult(item).label, '需要本人验证')
  assert.equal(renewalResult({ ...item, reminder_due: false }).label, '暂无待续期项目')
})

test('only new attempts or changed warnings trigger notifications', () => {
  const human = { ...due, last_attempt_at: 'A', renewal_status: 'needs_verification' }
  const error = { ...due, account_id: 2, status: 'error' }
  assert.equal(renewalAlert(human), '需要本人验证')
  assert.equal(renewalAlert(error), '检查失败')
  assert.deepEqual(newRenewalAlerts([human, error], [due]), [human, error])
  assert.deepEqual(newRenewalAlerts([{ ...human, checked_at: 'new' }, error], [error, human]), [])
  const next = { ...human, last_attempt_at: 'B' }
  assert.deepEqual(newRenewalAlerts([next], [human]), [next])
  assert.equal(renewalAlert({ ...human, reminder_due: false }), null)
  assert.equal(renewalAlert({ ...human, renewal_status: 'running' }), null)
})

test('quota and token expiry respect Unix seconds, disabled status and special values', () => {
  const now = Date.parse('2026-12-23T03:00:00Z')
  const seconds = now / 1000
  assert.equal(localTime(seconds), localTime(new Date(now).toISOString()))
  assert.equal(localTime(0), '—')
  assert.equal(quotaExpiry({ ...due, nearest_expiry_at: 0, balance: 0 }, now), '暂无可用余额')
  assert.equal(quotaExpiry({ ...due, nearest_expiry_at: 0, balance: 1 }, now), '暂无到期余额')
  assert.match(quotaExpiry({ ...due, nearest_expiry_at: seconds, balance: 1 }, now), /已到期/)
  assert.equal(tokenState({ status: 1, expired_time: -1 }, now), '启用')
  assert.equal(tokenState({ status: 1, expired_time: seconds - 1 }, now), '已过期')
  assert.equal(tokenState({ status: 2, expired_time: seconds - 1 }, now), '停用')
  assert.equal(tokenState({ status: 4, expired_time: seconds + 1 }, now), '已耗尽')
})
