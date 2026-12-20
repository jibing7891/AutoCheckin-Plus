import type { Account } from './api'

export const ACCOUNT_ORDER_KEY = `checkin-account-order:${import.meta.env.BASE_URL}`

export function readAccountOrder(): number[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(ACCOUNT_ORDER_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter(Number.isSafeInteger) : []
  } catch {
    return []
  }
}

/** Always use the latest account data. New accounts follow the saved ones in server order. */
export function orderAccounts(accounts: Account[], order: number[]): Account[] {
  if (!order.length) return accounts
  const remaining = new Map(accounts.map((account) => [account.id, account]))
  const ordered: Account[] = []
  for (const id of order) {
    const account = remaining.get(id)
    if (account) {
      ordered.push(account)
      remaining.delete(id)
    }
  }
  return ordered.concat(Array.from(remaining.values()))
}

/** Fill only the slots occupied by search results, keeping hidden accounts in place. */
export function moveAccount(accounts: Account[], visible: Account[], fromId: number, toId: number): number[] | null {
  const ids = visible.map((account) => account.id)
  const from = ids.indexOf(fromId)
  const to = ids.indexOf(toId)
  if (from < 0 || to < 0 || from === to) return null

  ids.splice(from, 1)
  ids.splice(to, 0, fromId)
  const matched = new Set(ids)
  let index = 0
  return accounts.map(({ id }) => matched.has(id) ? ids[index++] : id)
}
