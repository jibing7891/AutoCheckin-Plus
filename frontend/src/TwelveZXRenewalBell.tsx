import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Chip, Modal, ModalBody, ModalContent, ModalFooter, ModalHeader, Switch, Tooltip, useDisclosure } from '@heroui/react'
import { api, type Account, type TwelveZXRenewalItem, type TwelveZXRenewalSnapshot } from './api'
import { RefreshIcon, RenewalIcon } from './icons'
import { balancePage, canStartRenewal, localTime, newRenewalAlerts, officialRenewal, quotaExpiry, recheckMessage, renewalAlert, renewalResult, tokenPage, tokenState } from './twelveZXRenewalDisplay'

interface Props {
  accounts: Account[]
  notifyNew: (message: string) => void
}

const EMPTY: TwelveZXRenewalSnapshot = { items: [], interval_hours: null, official_url: tokenPage }
const amount = (value: number | null) => value === null ? '—' : '$' + value.toLocaleString('zh-CN', {
  minimumFractionDigits: 2, maximumFractionDigits: 6,
})

function Expiries({ item }: { item: TwelveZXRenewalItem }) {
  return (
    <div className="divide-y divide-default-200 rounded-medium bg-default-50 px-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-1 py-2">
        <div>
          <p>公益余额 <strong className="tabular-nums">{amount(item.balance)}</strong></p>
          <p className="mt-0.5 text-xs text-default-500">{quotaExpiry(item)}
            {!!item.balance && !!item.expiring_quota_24h && <> · 24 小时内到期 {amount(item.expiring_quota_24h)}</>}
          </p>
        </div>
        {item.quota_renew_locked ? <span className="text-xs text-danger">余额续期已锁定</span>
          : item.balance_due && <Chip size="sm" color="warning" variant="flat">余额待续期</Chip>}
      </div>
      {!item.tokens.length && <p className="py-2 text-xs text-default-500">暂无令牌</p>}
      {item.tokens.map((token) => (
        <div key={token.id} className="flex flex-wrap items-center justify-between gap-1 py-2">
          <div className="min-w-0">
            <p className="break-all">令牌 <strong>{token.name}</strong> <span className="text-xs text-default-500">#{token.id}</span></p>
            <p className="mt-0.5 text-xs text-default-500">{tokenState(token)} · {token.expired_time === -1
              ? '永不过期' : token.expired_time ? '到期时间 ' + localTime(token.expired_time) : '未提供到期时间'}</p>
          </div>
          {item.key_renew_locked ? <span className="text-xs text-danger">令牌续期已锁定</span>
            : token.reminder_due ? <Chip size="sm" color="warning" variant="flat">令牌待续期</Chip>
            : !token.can_renew && <span className="text-xs text-default-500">暂不可续期</span>}
        </div>
      ))}
    </div>
  )
}

export default function TwelveZXRenewalBell({ accounts, notifyNew }: Props) {
  const [snapshot, setSnapshot] = useState<TwelveZXRenewalSnapshot>(EMPTY)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<'refresh' | 'settings' | number | null>(null)
  const [offline, setOffline] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const refreshGeneration = useRef(0)
  const pendingVisit = useRef<{ before?: TwelveZXRenewalItem, startedAt: number } | null>(null)
  const previous = useRef<TwelveZXRenewalItem[]>([])
  const notifyRef = useRef(notifyNew)
  const { isOpen, onOpen, onClose } = useDisclosure()
  notifyRef.current = notifyNew
  const accountsKey = accounts.map((account) => [account.id, account.base_url, account.enabled].join('|')).sort().join('\n')
  const attention = snapshot.items.filter(renewalAlert).length
  const legacy = snapshot.items.some((item) => typeof item.auto_enabled !== 'boolean')
  const running = snapshot.items.some((item) => item.renewal_status === 'running')
  const pollMs = running ? 2_000 : 30_000

  const refresh = useCallback(async () => {
    const generation = ++refreshGeneration.current
    try {
      const latest = await api.twelveZXRenewal()
      if (generation !== refreshGeneration.current) return
      const alerts = newRenewalAlerts(latest.items, previous.current)
      if (alerts.length) {
        notifyRef.current(alerts.length === 1
          ? `12ZX · ${alerts[0].account_name} ${renewalAlert(alerts[0])}，请查看续期详情`
          : `12ZX 有 ${alerts.length} 个账号需要关注，请查看续期详情`)
      }
      previous.current = latest.items
      setSnapshot(latest)
      setOffline(false)
      return latest
    } catch {
      if (generation === refreshGeneration.current) setOffline(true)
    } finally {
      if (generation === refreshGeneration.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
    return () => { refreshGeneration.current++ }
  }, [accountsKey, refresh])

  const checkStatus = useCallback(async () => {
    const before = pendingVisit.current?.before
    pendingVisit.current = null
    setBusy('refresh')
    setError(null)
    setMessage(before ? `正在核对 ${before.account_name} 的有效期…` : null)
    try {
      const result = await api.checkTwelveZXRenewal()
      const latest = await refresh()
      setMessage(before
        ? recheckMessage(before, latest?.items.find((item) => item.account_id === before.account_id))
        : `已刷新 ${result.checked} 个账号${result.failed ? `，${result.failed} 个检查失败` : ''}`)
    } catch (reason) {
      setMessage(null)
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      setBusy(null)
    }
  }, [refresh])

  useEffect(() => {
    if (busy !== null) return
    const visible = () => {
      if (document.visibilityState !== 'visible') return
      if (pendingVisit.current) void checkStatus()
      else void refresh()
    }
    // Switching tabs generally fires both events. Consume the visit once,
    // and never make an upstream check for an ordinary polling tick.
    const focus = () => { if (pendingVisit.current) visible() }
    // Embedded browsers can open an external tab without reporting a
    // visibility or focus change. Also check when the user returns here.
    const resume = () => {
      if (pendingVisit.current && Date.now() - pendingVisit.current.startedAt > 2000) visible()
    }
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh()
    }, pollMs)
    document.addEventListener('visibilitychange', visible)
    window.addEventListener('focus', focus)
    window.addEventListener('pointermove', resume)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', visible)
      window.removeEventListener('focus', focus)
      window.removeEventListener('pointermove', resume)
    }
  }, [busy, checkStatus, refresh, pollMs])

  function visit(before?: TwelveZXRenewalItem) {
    pendingVisit.current = { before, startedAt: Date.now() }
    setMessage('请在官网提交续期。返回后若未自动核对，可点击「仅刷新状态」。')
    setError(null)
  }

  async function toggle(item: TwelveZXRenewalItem) {
    if (busy !== null) return
    setMessage(null)
    setError(null)
    try {
      setBusy('settings')
      const { enabled } = await api.saveTwelveZXRenewalSettings(item.account_id, !item.auto_enabled)
      setMessage(`${item.account_name} 已${enabled ? '开启' : '关闭'}自动续期`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      await refresh()
      setBusy(null)
    }
  }

  async function run(item: TwelveZXRenewalItem) {
    if (busy !== null || !canStartRenewal(item)) return
    pendingVisit.current = null
    setBusy(item.account_id)
    setMessage(null)
    setError(null)
    try {
      await api.runTwelveZXRenewal(item.account_id)
      setMessage(`${item.account_name} 已启动后台续期尝试，请查看账号的核实结果。`)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      await refresh()
      setBusy(null)
    }
  }

  return (
    <>
      <Tooltip content={attention ? `${attention} 个 12ZX 账号需要关注` : '12ZX 令牌与公益余额续期'}>
        <Button
          color={attention ? 'warning' : 'default'} variant="flat" className="shrink-0"
          onPress={() => { setMessage(null); setError(null); onOpen(); void refresh() }}
          aria-label={`12ZX 续期，${attention} 个账号需关注`}
        >
          <RenewalIcon />
          <span>12ZX</span>
          {attention > 0 && <Chip size="sm" color="danger" variant="solid" className="h-5 min-w-5 px-1">{attention > 99 ? '99+' : attention}</Chip>}
        </Button>
      </Tooltip>

      <Modal isOpen={isOpen} onClose={onClose} size="2xl" scrollBehavior="inside">
        <ModalContent className="max-h-[90dvh]">
          <ModalHeader className="flex flex-col gap-2 px-4 pb-3 sm:px-6">
            <div className="flex flex-wrap items-center justify-between gap-2 pr-6">
              <div className="flex items-center gap-2"><RenewalIcon className="text-primary" />12ZX 续期</div>
              <Button size="sm" variant="flat" isLoading={busy === 'refresh'}
                isDisabled={busy !== null || running || !snapshot.items.length}
                startContent={busy !== 'refresh' && <RefreshIcon />} onPress={() => void checkStatus()}>
                仅刷新状态
              </Button>
            </div>
            <div className="space-y-1 text-xs font-normal leading-5 text-default-600">
              {legacy ? (
                <p role="alert" className="text-warning-700 dark:text-warning">面板后端仍是旧版，请重启面板后刷新页面以启用自动续期。</p>
              ) : !loading && !offline && (
                <>
                  <p>{snapshot.interval_hours ? `开启后立即检查，之后每 ${snapshot.interval_hours} 小时检查一次。`
                    : '面板调度已关闭，目前仅支持手动续期。'}仅处理剩余有效期不超过 18 小时的可续期令牌和公益余额。</p>
                  <p>后台尝试完成验证、提交并核实有效期，最多尝试两轮，每轮等待 45 秒。「立即尝试续期」只执行本次任务，不改变自动续期开关。</p>
                  <p>需要本人验证时，请在官网核对登录账号，完成验证并提交续期。返回面板后会自动核对有效期。</p>
                </>
              )}
              {offline && <p role="alert" className="text-danger">无法连接面板，当前数据可能已过期。</p>}
              {error && <p role="alert" className="break-all text-danger">{error}</p>}
              {message && <p role="status" className="break-all text-primary">{message}</p>}
            </div>
          </ModalHeader>

          <ModalBody className="min-h-28 gap-0 divide-y divide-default-200 border-y border-default-200 px-4 py-0 sm:px-6">
            {!snapshot.items.length && !offline && (
              <p className="py-9 text-center text-sm text-default-500">{loading ? '正在读取续期状态…' : '暂无已启用的 12ZX 账号'}</p>
            )}
            {snapshot.items.map((item) => {
              const { label, color, message: resultMessage } = renewalResult(item)
              const manual = officialRenewal(item)
              const active = item.renewal_status === 'running' || busy === item.account_id
              const userId = accounts.find((account) => account.id === item.account_id)?.api_user
              return (
                <section key={item.account_id} className="space-y-2.5 py-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="min-w-0 break-all font-semibold">{item.account_name}
                      {userId && /^\d+$/.test(userId) && <span className="ml-2 text-xs font-normal text-default-500">官网用户 ID {userId}</span>}
                    </h3>
                    {!legacy && <Switch size="sm" isSelected={item.auto_enabled}
                      isDisabled={busy !== null || offline || (!snapshot.interval_hours && !item.auto_enabled)}
                      aria-label={`${item.account_name} 自动续期`} onValueChange={() => void toggle(item)}>
                      自动续期
                    </Switch>}
                  </div>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-default-500">
                    <span>{item.checked_at ? '上次检查 ' + localTime(item.checked_at) : '尚未检查'}</span>
                    {item.auto_enabled && <span>{!snapshot.interval_hours ? '自动计划已暂停'
                      : item.next_run_at ? '下次计划 ' + localTime(item.next_run_at) : '等待调度'}</span>}
                  </div>
                  {item.status === 'error' && <p role="alert" className="break-words text-sm text-danger">{item.error || '状态检查失败'}</p>}
                  {item.status === 'pending' && <p className="text-sm text-default-500">等待首次检查，可点击「仅刷新状态」。</p>}
                  {!legacy && item.status === 'success' && <Expiries item={item} />}
                  {!legacy && (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1 basis-48" role="status">
                        <div className="flex flex-wrap items-center gap-2">
                          <Chip size="sm" variant="flat" color={color}>{label}</Chip>
                          {item.last_attempt_at && <span className="text-xs text-default-500">{item.renewal_status === 'running' ? '开始于' : '上次尝试'} {localTime(item.last_attempt_at)}</span>}
                        </div>
                        {resultMessage && <p className="mt-1 break-words text-xs leading-5 text-default-600">{resultMessage}</p>}
                        {manual && <p className="mt-1 text-xs leading-5 text-default-600">{manual.hint}</p>}
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        {(canStartRenewal(item) || active) && <Button size="sm" color="primary"
                          isLoading={active} isDisabled={!canStartRenewal(item) || busy !== null || offline}
                          aria-label={`为 ${item.account_name} 立即尝试续期`} onPress={() => void run(item)}>
                          {active ? '正在尝试续期' : '立即尝试续期'}
                        </Button>}
                        {manual && <a href={manual.href} target="_blank" rel="noopener noreferrer"
                          className="inline-flex min-h-9 items-center rounded-medium px-3 text-sm font-medium text-primary hover:bg-primary-50"
                          aria-label={`为 ${item.account_name} 前往官网续期`} onClick={() => visit(item)}>
                          去官网续期 ↗
                        </a>}
                      </div>
                    </div>
                  )}
                </section>
              )
            })}
          </ModalBody>

          <ModalFooter className="flex flex-wrap items-center gap-2 px-4 sm:px-6">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-default-500">12ZX 官网</span>
              <a href={tokenPage} target="_blank" rel="noopener noreferrer" onClick={() => visit()}
                className="text-primary hover:underline">令牌 ↗</a>
              <a href={balancePage} target="_blank" rel="noopener noreferrer" onClick={() => visit()}
                className="text-primary hover:underline">余额 ↗</a>
            </div>
            <Button size="sm" variant="flat" className="ml-auto" onPress={onClose}>关闭</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </>
  )
}
