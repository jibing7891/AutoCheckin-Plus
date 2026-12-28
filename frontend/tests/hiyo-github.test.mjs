import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = (name) => readFileSync(new URL('../src/' + name, import.meta.url), 'utf8')
async function load(name) {
  const { outputText } = ts.transpileModule(source(name).replace('import.meta.env.BASE_URL', '"/"'), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  })
  return import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
}

const { isHiyoGitHub, loginControls } = await load('checkinDisplay.ts')
const { api } = await load('api.ts')
const origin = 'https://free.hiyo.top'
const account = { base_url: origin, login_method: 'github', username: 'member', has_password: true, has_session: true }

test('Hiyo GitHub requires the official HTTPS root and the selected GitHub method', () => {
  for (const url of [origin, origin + '/', origin + ':443/', 'https://FREE.HIYO.TOP:443']) {
    assert.equal(isHiyoGitHub(url, 'github'), true, url)
  }
  for (const url of ['http://free.hiyo.top', origin + ':8443', origin + '/dashboard', origin + '.example',
    origin + '@example.com', origin + '?x', origin + '#x', 'https://member@free.hiyo.top']) {
    assert.equal(isHiyoGitHub(url, 'github'), false, url)
  }
  for (const method of ['password', 'session', 'access_token', 'linuxdo']) {
    assert.equal(isHiyoGitHub(origin, method), false)
  }
})

test('Hiyo GitHub always offers browser login without claiming a password login or offering generic setup', () => {
  for (const row of [account, { ...account, api_user: '42' }, { ...account, has_password: false },
    { ...account, has_password: false, username: null, has_session: false }]) {
    assert.deepEqual(loginControls(row), { browser: true, inject: false, bootstrap: false, passwordMark: false })
  }
  assert.deepEqual(loginControls({ ...account, login_method: 'password' }),
    { browser: false, inject: false, bootstrap: false, passwordMark: true })
  assert.deepEqual(loginControls({ ...account, base_url: 'https://example.test', has_password: false }),
    { browser: true, inject: true, bootstrap: true, passwordMark: false })
})

test('Hiyo GitHub form omits hidden credentials and both list layouts use the same password indicator', () => {
  const form = source('AccountForm.tsx')
  assert.match(form, /hiyoGitHub \? \{ password: null \} : credentialPatch/)
  assert.match(form, /api_user: .*hiyoGitHub \? undefined/)
  assert.match(form, /username: hiyoGitHub \? username\.trim\(\)/)
  assert.match(form, /const autoRecover = !hiyoGitHub &&/)
  assert.match(form, /!hiyoGitHub && \(method === 'linuxdo' \|\| method === 'github'\)/)
  const app = source('App.tsx')
  assert.equal(app.match(/row\.passwordMark &&/g)?.length, 2)
  assert.match(app, /api\.browserLogin\(acc\.id, false, false\)/)
})

test('interactive Hiyo login does not request a password change and other login defaults are preserved', async (t) => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push([path, JSON.parse(options.body)])
    return Response.json({ session_stored: true, username: null })
  })
  await api.browserLogin(3, false, false)
  await api.browserLogin(4)
  assert.deepEqual(calls, [
    ['/api/accounts/3/browser-login', { headless: false, set_password: false }],
    ['/api/accounts/4/browser-login', { headless: false, set_password: true }],
  ])
})
