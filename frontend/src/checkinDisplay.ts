import type { Account, LoginMethod, Outcome } from './api'

// Accounts have their saved URL but no probe result. Match the same two pages as the backend.
export function isStellaisle(baseUrl: string): boolean {
  const match = /^https:\/\/token\.stellaisle\.com(?::443)?(\/.*)?$/i.exec(baseUrl)
  return !!match && ['', '/', '/start', '/start/'].includes(match[1] ?? '')
}

// A pre-existing login choice can be kept on a rename without offering it to new accounts.
export function stellaisleMethods(account?: Account | null): LoginMethod[] {
  if (account && isStellaisle(account.base_url) && account.login_method !== 'password') {
    return ['password', account.login_method]
  }
  return ['password']
}

// Other sites use the same database flag for token renewal. It cannot authorize
// accepting Stellaisle's two declarations for a different account or login method.
export function hasStellaisleRecovery(account: Account): boolean {
  return isStellaisle(account.base_url) && account.login_method === 'password' && account.auto_recover === true
}

export function money(quota: number | null, account?: Account): string {
  if (quota == null) return '—'
  if (account && isStellaisle(account.base_url)) return `¥${quota.toFixed(2)}`
  return `$${quota.toFixed(account?.chat_request_site === 'NineK' ? 6 : 2)}`
}

// Other sites can grant fractional credits smaller than the rounded table balance.
export function toastMoney(amount: number, account: Account): string {
  return isStellaisle(account.base_url) ? money(amount, account) : `$${amount}`
}

export function describe(outcome: Outcome, account: Account): string {
  if (outcome.skip_reason === 'window_closed') return outcome.error ?? '签到暂未开放，面板会继续自动检测。'
  if (!outcome.success) return outcome.error ?? '未知错误'
  const balance = outcome.after_quota != null ? `，余额 ${toastMoney(outcome.after_quota, account)}` : ''
  // Prefer the reward in the site's receipt over a balance change during the request.
  const gained = outcome.gain ? `（+${toastMoney(outcome.gain, account)}）` : ''
  if (outcome.checked_in == null) return `已重新登录${balance}`
  return outcome.checked_in ? `签到成功${gained}${balance}` : `今日已签到${balance}`
}
