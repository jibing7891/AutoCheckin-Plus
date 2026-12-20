import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/announcementStatuses.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { siteSignature, siteStatuses } = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))

const oldCheck = '2026-12-08T12:00:00+00:00'
const newCheck = '2026-12-08T12:01:00+00:00'

test('the site signature tracks unique account sites independent of account order', () => {
  assert.equal(siteSignature(['https://one.test/', 'https://two.test', 'https://one.test']), 'https://one.test\nhttps://two.test')
  assert.notEqual(siteSignature(['https://one.test']), siteSignature([]))
})

test('an observed unsupported endpoint is retained despite other legacy connection failures', () => {
  const base_url = 'https://oneimg.cc'
  for (const [errorTime, unsupportedTime] of [[oldCheck, newCheck], [newCheck, oldCheck]]) {
    const failed = { base_url, source_key: base_url, status: 'error', last_checked_at: errorTime, last_error: 'ConnectError' }
    const unsupported = { base_url, source_key: `${base_url}#account:1`, status: 'unsupported', last_checked_at: unsupportedTime, last_error: null }
    for (const sources of [[failed, unsupported], [unsupported, failed]]) {
      const bySite = siteStatuses(sources)
      assert.equal(bySite.size, 1)
      assert.equal(bySite.get('oneimg.cc'), unsupported)
    }
  }
})

test('a successful account read still marks its site healthy when another account fails', () => {
  const base_url = 'https://site.test'
  const success = { base_url, source_key: `${base_url}#account:1`, status: 'success', last_checked_at: oldCheck }
  const failure = { base_url, source_key: `${base_url}#account:2`, status: 'error', last_checked_at: newCheck }
  const other = { base_url: 'https://other.test', status: 'unsupported', last_checked_at: oldCheck }

  const bySite = siteStatuses([failure, success, other])
  assert.equal(bySite.size, 2)
  assert.equal(bySite.get('site.test'), success)
  assert.equal(bySite.get('other.test'), other)
})
