import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/checkinDisplay.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { hasStellaisleRecovery, isStellaisle, stellaisleMethods, money, describe } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))
const origin = 'https://token.stellaisle.com'
const account = { base_url: origin + '/start', login_method: 'password' }

test('Stellaisle UI applies only to the official HTTPS origin and start page', () => {
  for (const path of ['', '/', ':443', '/start', ':443/start/', '/start/']) {
    assert.equal(isStellaisle(origin + path), true, path)
  }
  for (const path of ['.example', '@example.com', ':444', '/start?x=1', '/START', '/other', '/start#x']) {
    assert.equal(isStellaisle(origin + path), false, path)
  }
  assert.equal(isStellaisle('http://token.stellaisle.com'), false)
})

test('the saved Stellaisle method can be kept when editing an existing account', () => {
  assert.deepEqual(stellaisleMethods(null), ['password'])
  assert.deepEqual(stellaisleMethods(account), ['password'])
  assert.deepEqual(stellaisleMethods({ ...account, login_method: 'session' }), ['password', 'session'])
  assert.deepEqual(stellaisleMethods({ base_url: 'https://example.com', login_method: 'github' }), ['password'])
})

test('only an explicitly authorized Stellaisle password account has automatic login', () => {
  const authorized = { ...account, auto_recover: true }
  assert.equal(hasStellaisleRecovery(authorized), true)
  assert.equal(hasStellaisleRecovery({ ...authorized, base_url: origin }), true)
  assert.equal(hasStellaisleRecovery(account), false)
  assert.equal(hasStellaisleRecovery({ ...account, auto_recover: false }), false)
  assert.equal(hasStellaisleRecovery({ ...authorized, base_url: origin + '.other' }), false)
  for (const login_method of ['session', 'access_token', 'github', 'linuxdo']) {
    assert.equal(hasStellaisleRecovery({ ...authorized, login_method }), false)
  }
})

test('Stellaisle status shows yuan rewards only for a new check-in', () => {
  const receipt = { success: true, checked_in: true, after_quota: 15.01, gain: 0.01 }
  assert.equal(money(0, account), '¥0.00')
  assert.equal(money(null, account), '—')
  assert.equal(describe(receipt, account), '签到成功（+¥0.01），余额 ¥15.01')
  assert.equal(describe({ ...receipt, checked_in: false }, account), '今日已签到，余额 ¥15.01')
  assert.equal(describe({ success: false, error: '请在官网完成验证' }, account), '请在官网完成验证')
  assert.equal(money(15.01, { base_url: 'https://example.com' }), '$15.01')
  assert.equal(money(0.000001, { base_url: 'https://ninek.eu.cc', chat_request_site: 'NineK' }), '$0.000001')
  assert.equal(describe({ ...receipt, gain: 0.0003 }, { base_url: 'https://example.com' }), '签到成功（+$0.0003），余额 $15.01')
})
