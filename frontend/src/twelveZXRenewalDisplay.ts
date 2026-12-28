import type { TwelveZXRenewalItem, TwelveZXTokenStatus } from './api'

export const renewalStatuses = {
  idle: ['尚未运行', 'default'],
  running: ['续期中', 'primary'],
  needs_verification: ['需要本人验证', 'warning'],
  success: ['续期成功', 'success'],
  partial: ['部分续期成功', 'warning'],
  error: ['续期失败', 'danger'],
  skipped: ['本次跳过', 'default'],
} as const

export function canStartRenewal(item: TwelveZXRenewalItem) {
  // Older servers expose only the read-only monitor at the same URL.
  return typeof item.auto_enabled === 'boolean' && item.status === 'success'
    && item.reminder_due && item.renewal_status !== 'running'
}

export const tokenPage = 'https://api.12zx.net/tokens'
export const balancePage = 'https://api.12zx.net/dashboard'

// Open the site in the user's own browser. Account information stays in
// the panel. A normal link cannot select the user's active 12ZX login.
export function officialRenewal(item: TwelveZXRenewalItem) {
  if (!canStartRenewal(item)) return null
  if (item.key_due_count > 0) {
    return {
      href: tokenPage,
      hint: item.balance_due
        ? '核对令牌编号，勾选「同时续期当前公益余额」后完成验证并提交。'
        : '核对令牌编号，完成验证后点击「续期 24 小时」。本次无需勾选余额。',
    }
  }
  return item.balance_due ? {
    href: balancePage, hint: '在官网选择「公益余额续期 24 小时」，完成验证并提交。',
  } : null
}

export function recheckMessage(before: TwelveZXRenewalItem, after?: TwelveZXRenewalItem, now = Date.now()) {
  const name = before.account_name
  if (!after || after.account_id !== before.account_id || after.status !== 'success') {
    return `${name} 的有效期暂时无法核实，请点「仅刷新状态」重试`
  }
  const due = before.tokens.filter((token) => token.reminder_due)
  const total = due.length + Number(before.balance_due)
  let renewed = due.filter((token) => {
    const next = after.tokens.find((row) => row.id === token.id)
    return next?.status === 1 && (next.expired_time ?? 0) > Math.max(now / 1000, token.expired_time ?? 0)
  }).length
  if (before.balance_due && (after.balance ?? 0) > 0
    && (after.nearest_expiry_at ?? 0) > Math.max(now / 1000, before.nearest_expiry_at ?? 0)) renewed++
  if (!renewed) return `${name} 暂未检测到有效期延长，请核对官网账号和提交结果`
  return `${name} 已核实 ${renewed}/${total} 项有效期延长`
}

export function renewalResult(item: TwelveZXRenewalItem) {
  // The attempt is historical. A fresh read after a manual renewal can
  // clear the warning, but can't by itself prove what caused the change.
  if (item.status === 'success' && !item.reminder_due
    && ['needs_verification', 'partial', 'error'].includes(item.renewal_status)) {
    return { label: '暂无待续期项目', color: 'default', message: null } as const
  }
  const [label, color] = renewalStatuses[item.renewal_status] ?? renewalStatuses.idle
  // Older servers advise opening the assisted window. The browser tab
  // requires the user to submit on the official site instead.
  const message = item.renewal_status === 'needs_verification' ? null : item.renewal_message
  return { label, color, message }
}

export function renewalAlert(item: TwelveZXRenewalItem) {
  if (item.renewal_status === 'running' || typeof item.auto_enabled !== 'boolean') return null
  if (item.status === 'error') return '检查失败'
  // A successful recheck after the user renewed on the site supersedes the
  // previous attempt's warning without erasing it from the account history.
  if (!canStartRenewal(item)) return null
  if (['needs_verification', 'partial', 'error'].includes(item.renewal_status)) {
    return renewalStatuses[item.renewal_status][0]
  }
  return '待续期'
}

export function newRenewalAlerts(items: TwelveZXRenewalItem[], previous: TwelveZXRenewalItem[]) {
  const prior = new Map(previous.map((item) => [item.account_id, item]))
  return items.filter((item) => {
    const alert = renewalAlert(item)
    if (!alert) return false
    const old = prior.get(item.account_id)
    // Polling and the read-only refresh change checked_at even when no new
    // attempt was made. Only a new warning or attempt warrants a toast.
    return !old || renewalAlert(old) !== alert || old.last_attempt_at !== item.last_attempt_at
  })
}

export function localTime(value: string | number | null) {
  if (!value) return '—'
  const date = new Date(typeof value === 'number' ? value * 1000 : value)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
}

export function quotaExpiry(item: TwelveZXRenewalItem, now = Date.now()) {
  if (item.status !== 'success' || item.balance === null) return '到期时间未知'
  if (!item.balance) return '暂无可用余额'
  const expiry = item.nearest_expiry_at
  if (!expiry || expiry < 0) return '暂无到期余额'
  return expiry * 1000 <= now ? '最近一批已到期，请刷新' : '最近到期 ' + localTime(expiry)
}

export function tokenState(token: TwelveZXTokenStatus, now = Date.now()) {
  if (token.status === 2) return '停用'
  if (token.status === 4) return '已耗尽'
  const expiry = token.expired_time
  if (token.status === 3 || (expiry !== null && expiry >= 0 && expiry * 1000 <= now)) return '已过期'
  return token.status === 1 ? '启用' : '状态未知'
}
