import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/accountOrder.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source.replace('import.meta.env.BASE_URL', "'/'"), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { moveAccount, orderAccounts } = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))

const accounts = [1, 2, 3, 4, 5].map((id) => ({ id, name: `账号${id}` }))

test('moving to either end shifts intervening accounts without mutating the list', () => {
  assert.deepEqual(moveAccount(accounts, accounts, 2, 5), [1, 3, 4, 5, 2])
  assert.deepEqual(moveAccount(accounts, accounts, 5, 1), [5, 1, 2, 3, 4])
  assert.deepEqual(accounts.map(({ id }) => id), [1, 2, 3, 4, 5])
})

test('reordering a filtered result keeps all hidden accounts in their original slots', () => {
  const ordered = orderAccounts(accounts, [5, 2, 1, 4, 3])
  const visible = ordered.filter(({ id }) => id % 2)
  assert.deepEqual(moveAccount(ordered, visible, 5, 3), [1, 2, 3, 4, 5])
  assert.deepEqual(moveAccount(ordered, visible, 3, 5), [3, 2, 5, 4, 1])
  assert.equal(moveAccount(ordered, visible, 1, 1), null)
  assert.equal(moveAccount(ordered, visible, 2, 1), null)
  assert.equal(moveAccount(ordered, visible, 1, 99), null)
})

test('refresh uses current account data, ignores missing or duplicate IDs and appends new accounts', () => {
  const latest = [{ id: 1, name: '新名称' }, { id: 3 }, { id: 6 }, { id: 7 }]
  assert.deepEqual(orderAccounts(latest, [2, 3, 3, 1, 4]), [latest[1], latest[0], latest[2], latest[3]])
  assert.deepEqual(orderAccounts(latest, []), latest)
})
