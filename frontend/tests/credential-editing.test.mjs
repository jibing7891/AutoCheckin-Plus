import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/api.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source.replace('import.meta.env.BASE_URL', JSON.stringify('/')), { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
const api = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))
const form = readFileSync(new URL('../src/AccountForm.tsx', import.meta.url), 'utf8')
const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')

test('NineK model discovery and opt-in are scoped to the selected relay account', async (t) => {
  const calls = []
  const url = 'https://ninek.eu.cc/relay'
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push([url, options.method, JSON.parse(options.body)])
    return Response.json(options.method === 'PUT' ? { chat_request_enabled: true } : { models: ['small'] })
  })
  await api.api.chatRequestModels(4, url, 'model-key')
  await api.api.chatRequestModels(4, url)
  const settings = { expected_base_url: url, api_key: 'model-key', enabled: true, model: 'small', prompt: 'OK' }
  await api.api.saveChatRequestSettings(4, settings)
  assert.deepEqual(calls, [
    ['/api/accounts/4/chat-request-models', 'POST', { expected_base_url: url, api_key: 'model-key' }],
    ['/api/accounts/4/chat-request-models', 'POST', { expected_base_url: url }],
    ['/api/accounts/4/chat-request-settings', 'PUT', settings],
  ])
})

test('empty editing inputs omit secrets while explicit clearing sends null', () => {
  assert.deepEqual(JSON.parse(JSON.stringify(api.credentialPatch({ password: '', session: '', access_token: '' }, []))), {})
  assert.deepEqual(api.credentialPatch({ password: '', session: 'new-cookie', access_token: '' }, ['password']),
    { password: null, session: 'new-cookie' })
})

test('viewing the Luna pot makes a read-only request, changing its setting sends only enabled', async (t) => {
  const calls = []
  const state = { enabled: false, round: null, previous: null, error: null }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, method: options.method ?? 'GET', body: options.body })
    return Response.json(options.method === 'PUT' ? { enabled: true } : state)
  })

  assert.deepEqual(await api.api.lunaPot(7), state)
  assert.deepEqual(await api.api.saveLunaPotSettings(7, true), { enabled: true })
  assert.deepEqual(calls, [
    { url: '/api/accounts/7/luna-pot', method: 'GET', body: undefined },
    { url: '/api/accounts/7/luna-pot', method: 'PUT', body: '{"enabled":true}' },
  ])
})

test('viewing Luna lasso status is read-only and its setting saves an explicit opt-in', async (t) => {
  const calls = []
  const state = {
    enabled: false,
    status: { remaining: 3, used: 0, daily_limit: 3, success_probability: 30, reward: 200, duration_seconds: 5, required_taps: 20 },
    last_auto: null,
    error: null,
  }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, method: options.method ?? 'GET', body: options.body })
    return Response.json(options.method === 'PUT' ? { enabled: true } : state)
  })

  assert.deepEqual(await api.api.lunaLasso(7), state)
  assert.deepEqual(await api.api.saveLunaLassoSettings(7, true), { enabled: true })
  assert.deepEqual(await api.api.saveLunaLassoSettings(7, true, true), { enabled: true })
  assert.deepEqual(calls, [
    { url: '/api/accounts/7/luna-lasso', method: 'GET', body: undefined },
    { url: '/api/accounts/7/luna-lasso', method: 'PUT', body: '{"enabled":true}' },
    { url: '/api/accounts/7/luna-lasso', method: 'PUT', body: '{"enabled":true,"retry_failed":true}' },
  ])
})

test('Luna game buttons use separate colors for wins and completed misses', () => {
  assert.match(app, /luna_pot_today_result === 'won'\) return 'success'/)
  assert.match(app, /luna_pot_today_result === 'lost' \|\| account\.luna_pot_today_result === 'not_entered'\) return 'warning'/)
  assert.match(app, /luna_lasso_today_won === true\) return 'success'/)
  assert.match(app, /luna_lasso_today_won === false\) return 'warning'/)
})

test('the retry-today action is rendered in the Luna lasso modal', () => {
  const lassoModal = app.indexOf('<Modal isOpen={lassoOpen')
  const nextModal = app.indexOf('<Modal isOpen={cardOpen', lassoModal)
  const retryButton = app.indexOf('>重试今天的套牛</Button>')

  assert.ok(lassoModal >= 0)
  assert.ok(retryButton > lassoModal && retryButton < nextModal)
  assert.match(app, /canRetryLunaLasso\(lassoState\)/)
})

test('selected-account toolbar stays on one row on wide sticky screens', () => {
  assert.match(app, /selectedAccounts\.length > 0\s*\? 'xl:flex-row xl:items-center xl:justify-between xl:gap-4'/)
  assert.match(app, /selectedAccounts\.length > 0\s*\? 'sm:gap-3 sm:items-stretch'/)
  assert.match(app, /selectedAccounts\.length > 0 \? 'xl:flex-nowrap' : 'sm:flex-nowrap'/)
  assert.match(app, /flex min-w-0 flex-wrap items-center justify-end gap-2 sm:gap-1/)
})

test('retry hint and profile cleanup link stay on one desktop line', () => {
  assert.match(app, /sm:flex-1 sm:grid-rows-\[1fr\]/)
  assert.match(app, /overflow-hidden text-default-500 text-xs sm:whitespace-nowrap sm:text-sm/)
  assert.match(app, /className="min-w-0 flex-1 sm:w-48 sm:flex-none"/)
})

test('editing and status display depend only on presence flags', () => {
  assert.doesNotMatch(form, /account\?\.(password|session|access_token)\b/)
  assert.doesNotMatch(app, /acc\.(password|session|access_token)\b/)
  assert.match(form, /credentialPatch/)
  assert.match(form, /清除已存/)
  assert.match(form, /刷新令牌（refresh_token）/)
  assert.match(form, /刷新 Cookie（new_api_refresh）/)
  assert.match(form, /session: refreshToken \|\| session/)
  assert.match(app, /last_skip_reason === 'balance_full'/)
  assert.match(app, /余额已满/)
	assert.match(app, /last_skip_reason === 'window_closed'/)
	assert.match(app, /暂未开放/)
	assert.match(app, /waitingForWindow/)
	assert.match(form, /令牌失效后自动登录恢复/)
	assert.match(form, /auto_recover: autoRecover/)
})
