import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/batchAccounts.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const batch = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))

test('batch imports do not authorize automatic acceptance for Stellaisle accounts', () => {
  const result = batch.parseBatchAccounts('A\talice\tpass\nB\tbob\tpass', 'token.stellaisle.com', 'password')
  assert.equal(result.rows.length, 2)
  for (const { input } of result.rows) assert.equal(input.auto_recover ?? false, false)
})

test('password rows share a normalized site and preserve each password', () => {
  const result = batch.parseBatchAccounts(
    '\uFEFFAlice\talice@example.test\t pass one \r\nBob\tbob@example.test\tpass two',
    'chatflows.example.test/',
    'password',
  )

  assert.deepEqual(result.errors, [])
  assert.equal(result.rows[0].key.includes('pass one'), false)
  assert.deepEqual(result.rows.map(({ input }) => input), [
    {
      name: 'Alice', base_url: 'https://chatflows.example.test', login_method: 'password',
      mechanism: 'auto', enabled: true, username: 'alice@example.test', password: ' pass one ',
    },
    {
      name: 'Bob', base_url: 'https://chatflows.example.test', login_method: 'password',
      mechanism: 'auto', enabled: true, username: 'bob@example.test', password: 'pass two',
    },
  ])
})

test('two-column password rows use the login account as both name and username', () => {
  const result = batch.parseBatchAccounts(
    'alice@example.test\t pass one \r\nbob@example.test\tpass two',
    'chatflows.example.test',
    'password',
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => ({
    name: input.name,
    username: input.username,
    password: input.password,
  })), [
    { name: 'alice@example.test', username: 'alice@example.test', password: ' pass one ' },
    { name: 'bob@example.test', username: 'bob@example.test', password: 'pass two' },
  ])
})

test('password rows append the first three username characters to the display name when enabled', () => {
  const result = batch.parseBatchAccounts(
    'Alice\talice@example.test\tpass\n李四\t猫咪账号\tpass',
    'example.test',
    'password',
    { appendUsernameSuffix: true },
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => input.name), ['Aliceali', '李四猫咪账'])
})

test('shared-password rows derive the name suffix from the parsed username and can disable it', () => {
  const sharedRows = batch.parseBatchAccounts(
    '126\tuser126@example.test\nuser209@example.test',
    'example.test',
    'password',
    { namePrefix: 'AI福利站', sharedPassword: 'common pass', appendUsernameSuffix: true },
  )
  const unchanged = batch.parseBatchAccounts(
    'Alice\talice@example.test\tpass',
    'example.test',
    'password',
    { appendUsernameSuffix: false },
  )

  assert.deepEqual(sharedRows.errors, [])
  assert.deepEqual(sharedRows.rows.map(({ input }) => input.name), [
    'AI福利站126use',
    'AI福利站use',
  ])
  assert.equal(sharedRows.rows[1].input.username, 'user209@example.test')
  assert.equal(sharedRows.rows[1].input.password, 'common pass')
  assert.equal(unchanged.rows[0].input.name, 'Alice')
})

test('one-column shared-password rows use only the username when the username suffix is enabled', () => {
  const result = batch.parseBatchAccounts(
    'alice@example.test\nbob@example.test',
    'example.test',
    'password',
    { namePrefix: '星驰', sharedPassword: 'common pass', appendUsernameSuffix: true },
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => ({
    name: input.name,
    username: input.username,
    password: input.password,
  })), [
    { name: '星驰ali', username: 'alice@example.test', password: 'common pass' },
    { name: '星驰bob', username: 'bob@example.test', password: 'common pass' },
  ])
})

test('duplicate names are checked after appending the username suffix', () => {
  const result = batch.parseBatchAccounts(
    'A\tabc\tpass\nAa\tbc\tpass',
    'example.test',
    'password',
    { appendUsernameSuffix: true },
  )

  assert.equal(result.rows.length, 1)
  assert.match(result.errors.join(' '), /账号名称「Aabc」重复/)
})

test('a shared name prefix and password let rows contain only the name suffix and username', () => {
  const result = batch.parseBatchAccounts(
    '126\tuser126@example.test\nAI福利站209\tuser209@example.test',
    'chatflows.example.test',
    'password',
    { namePrefix: 'AI福利站', sharedPassword: 'common pass' },
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => ({
    name: input.name,
    username: input.username,
    password: input.password,
  })), [
    { name: 'AI福利站126', username: 'user126@example.test', password: 'common pass' },
    { name: 'AI福利站209', username: 'user209@example.test', password: 'common pass' },
  ])
})

test('a single-column row uses the shared password and preserves the unprefixed login name', () => {
  const result = batch.parseBatchAccounts(
    '126\n209',
    'example.test',
    'password',
    { namePrefix: 'AI福利站', sharedPassword: 'common pass' },
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => ({
    name: input.name,
    username: input.username,
    password: input.password,
  })), [
    { name: 'AI福利站126', username: '126', password: 'common pass' },
    { name: 'AI福利站209', username: '209', password: 'common pass' },
  ])
})

test('three-column rows keep per-account passwords and fall back to the shared password when blank', () => {
  const result = batch.parseBatchAccounts(
    '126\tuser126@example.test\tpersonal pass\n209\tuser209@example.test\t',
    'example.test',
    'password',
    { namePrefix: 'AI福利站', sharedPassword: 'common pass' },
  )

  assert.deepEqual(result.errors, [])
  assert.deepEqual(result.rows.map(({ input }) => input.password), ['personal pass', 'common pass'])
})

test('access-token rows store the optional refresh token in the existing session field', () => {
  const result = batch.parseBatchAccounts(
    'A\taccess-a\trefresh-a\nB\taccess-b',
    'https://example.test',
    'access_token',
  )

  assert.deepEqual(result.errors, [])
  assert.equal(result.rows[0].input.session, 'refresh-a')
  assert.equal(result.rows[1].input.session, undefined)
  assert.equal(result.rows[1].input.access_token, 'access-b')
})

test('retry keys change when the shared site or login method changes', () => {
  const password = batch.parseBatchAccounts('A\tuser\tpass', 'one.test', 'password')
  const token = batch.parseBatchAccounts('A\tuser\tpass', 'two.test', 'password')
  const session = batch.parseBatchAccounts('A\tcredential', 'one.test', 'session')

  assert.notEqual(password.rows[0].key, token.rows[0].key)
  assert.notEqual(password.rows[0].key, session.rows[0].key)
})

test('Tab insertion replaces the selected text and returns the new caret position', () => {
  assert.deepEqual(batch.insertTabAtSelection('Aliceusername', 5, 5), {
    value: 'Alice\tusername',
    caret: 6,
  })
  assert.deepEqual(batch.insertTabAtSelection('Alice old', 5, 9), {
    value: 'Alice\t',
    caret: 6,
  })
})

test('repeated Tab insertion supports three-column password rows', () => {
  let value = 'DemoAccount'
  let caret = value.length
  for (const field of ['demo@example.test', 'password']) {
    const inserted = batch.insertTabAtSelection(value, caret, caret)
    value = inserted.value + field
    caret = value.length
  }

  assert.equal(value, 'DemoAccount\tdemo@example.test\tpassword')
  assert.equal(batch.parseBatchAccounts(value, 'https://example.test', 'password').rows[0].input.username,
    'demo@example.test')
})

test('session and OAuth rows follow their selected method column layouts', () => {
  const sessions = batch.parseBatchAccounts('A\tsession-a', 'https://example.test', 'session')
  const oauth = batch.parseBatchAccounts('GitHub account 1\nGitHub account 2', 'https://example.test', 'github')

  assert.equal(sessions.rows[0].input.session, 'session-a')
  assert.deepEqual(oauth.rows.map(({ input }) => input.login_method), ['github', 'github'])
  assert.deepEqual(oauth.rows.map(({ input }) => input.name), ['GitHub account 1', 'GitHub account 2'])
})

test('invalid column counts, credentials, duplicate names, and URLs are reported before saving', () => {
  const result = batch.parseBatchAccounts(
    'same\tuser\tpass\nsame\tuser2\tpass2\nmissing\nempty\t\tpass',
    'https://example.test',
    'password',
  )

  assert.equal(result.rows.length, 1)
  assert.match(result.errors.join(' '), /重复/)
  assert.match(result.errors.join(' '), /需要 2 或 3 列/)
  assert.match(result.errors.join(' '), /账号和密码/)
  assert.deepEqual(batch.parseBatchAccounts('A\tuser\tpass', '', 'password').errors, ['请输入有效的网站地址'])
})
