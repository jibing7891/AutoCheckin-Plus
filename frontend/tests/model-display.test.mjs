import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/modelDisplay.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { searchCatalog, searchChanges, newChanges, checkSummary } = await import(
  'data:text/javascript;base64,' + Buffer.from(compiled).toString('base64')
)

const sources = [
  { base_url: 'https://one.test', account_name: '用户', models: ['Model-A', 'Model-B'] },
  { base_url: 'https://two.test', models: ['model-a'] },
  { base_url: 'https://empty.test', models: [] },
]
const items = [
  { id: 4, base_url: 'https://one.test', added: ['model-c'], removed: ['model-old'], is_read: false },
  { id: 3, base_url: 'https://two.test', added: ['model-a'], removed: [], is_read: true },
  { id: 1, base_url: 'https://one.test', added: [], removed: ['old'], is_read: false },
]

test('model searches reveal matching names across sites, preserving the original catalog', () => {
  assert.deepEqual(searchCatalog(sources, ' MODEL-a ').map((s) => s.matches), [['Model-A'], ['model-a']])
  assert.equal(searchCatalog(sources, '用户')[0].matches.length, 2)
  assert.equal(searchCatalog(sources, 'one.test')[0].expand, false)
  assert.equal(searchCatalog(sources, 'empty.test').length, 1)
  assert.equal(searchCatalog(sources, '').length, 3)
  assert.equal(searchCatalog(sources, 'model-old').length, 0)
})

test('change history can find a removed model and still show additions from the same check', () => {
  assert.deepEqual(searchChanges(items, 'Model-OLD'), [items[0]])
  assert.deepEqual(searchChanges(items, 'two'), [items[1]])
  assert.deepEqual(searchChanges(items, 'model-c'), [items[0]])
})

test('initial unread items and already seen changes do not trigger a toast', () => {
  assert.deepEqual(newChanges(items, null), [])
  assert.deepEqual(newChanges(items, 1), [items[0]])
  assert.deepEqual(newChanges(items, 4), [])
})

test('the result separates unavailable catalogs from model changes', () => {
  assert.equal(checkSummary({ checked: 6, new: 1, failed: 1, needs_key: 2, unsupported: 1 }),
    '检查 6 个站点，1 条变更，2 个需配置 Key，1 个失败，1 个暂不支持')
})
