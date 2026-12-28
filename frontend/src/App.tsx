import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import {
  Button,
  Card,
  CardBody,
  Checkbox,
  Chip,
  Input,
  Modal,
  ModalBody,
  ModalContent,
  ModalFooter,
  ModalHeader,
  Spinner,
  Table,
  TableBody,
  TableCell,
  TableColumn,
  TableHeader,
  TableRow,
  Tooltip,
  Textarea,
  useDisclosure,
} from '@heroui/react'
import { api, type Account, type LoginMethod, type Mechanism, type LunaLassoState, type LunaPotRound, type LunaPotState } from './api'
import { describe, hasStellaisleRecovery, isHiyoGitHub, isStellaisle, loginControls, money, toastMoney } from './checkinDisplay'
import AccountForm, { FIELD } from './AccountForm'
import BatchAddAccountsModal from './BatchAddAccountsModal'
import ChatRequestSettingsModal from './ChatRequestSettingsModal'
import IdpCookiesModal from './IdpCookiesModal'
import DeleteAccountModal from './DeleteAccountModal'
import ProfileCleanupModal from './ProfileCleanupModal'
import AccountAvatar from './AccountAvatar'
import AccountDragHandle from './AccountDragHandle'
import MobileAccountCard from './MobileAccountCard'
import { useCardLayout } from './useCardLayout'
import { selectionSummary, selectVisible } from './accountSelection'
import { ACCOUNT_ORDER_KEY, moveAccount, orderAccounts, readAccountOrder } from './accountOrder'
import PromoCard from './PromoCard'
import AnnouncementBell from './AnnouncementBell'
import ModelMonitorBell from './ModelMonitorBell'
import TwelveZXRenewalBell from './TwelveZXRenewalBell'
import ThemeToggle from './ThemeToggle'
import { defaultSkins, type AvatarColor, type AvatarShape } from './avatar'
import { BatchAddIcon, CalendarCheckIcon, loginMethodMeta, LunaPotIcon, RefreshIcon, SearchIcon } from './icons'
import { useStuck } from './useStuck'
import type { AccountSaved, IdpInjection, LuckyCardResult } from './api'

/** One container to append into: every toast used to be pinned at the same top-6 right-6,
 *  so two in a row landed on top of each other. */
function toastStack(): HTMLElement {
  const existing = document.getElementById('toast-stack')
  if (existing) return existing
  const stack = document.createElement('div')
  stack.id = 'toast-stack'
  stack.setAttribute('role', 'status')
  stack.className =
    'pointer-events-none fixed top-3 right-3 left-3 sm:left-auto sm:top-6 sm:right-6 z-[60] flex flex-col items-end gap-2 [overflow-wrap:anywhere]'
  document.body.appendChild(stack)
  return stack
}

function toast(text: string, ok: boolean | 'warning') {
  const el = document.createElement('div')
  el.textContent = text
  // `-foreground` 而不是写死 text-white：HeroUI 的 success/danger 底在亮暗两个主题下
  // 都不是深色（亮色 #12c06a 附近），白字对比度只有 2 出头；token 给的才是配套前景色。
  el.className = `max-w-full sm:max-w-sm px-4 py-2 rounded-lg shadow-lg text-sm ${
    ok === 'warning' ? 'bg-warning text-warning-foreground' : ok ? 'bg-success text-success-foreground' : 'bg-danger text-danger-foreground'
  }`
  toastStack().appendChild(el)
  setTimeout(() => el.remove(), ok === true ? 4000 : 9000)
}

type ChipState = {
  text: string
  color: 'default' | 'danger' | 'success' | 'primary' | 'warning'
  /** Why the state is what it is, when the state alone would overstate it. */
  hint: string | null
}

function statusChip(acc: Account): ChipState {
  // A disabled account still deserves its last result: showing only 已停用 made a
  // successful manual 签到 look like nothing had happened.
  if (acc.last_success == null) return { text: acc.enabled ? '未运行' : '已停用', color: 'default', hint: null }
  const state: ChipState = acc.last_checkin_unavailable
    ? { text: '未识别签到入口', color: 'warning', hint: acc.last_error }
    : !acc.last_success
    ? { text: '失败', color: 'danger', hint: null }
    : !ranToday(acc.last_run_at)
      ? {
          text: '待签到',
          color: 'warning',
          hint: '上次签到不是今天的结果，今天还需要签到。',
        }
      : acc.last_skip_reason === 'window_closed'
        ? { text: '暂未开放', color: 'warning', hint: acc.last_error ?? '站点签到接口暂未开放，面板会继续自动检测。' }
      : acc.last_skip_reason === 'balance_full'
        ? { text: '余额已满', color: 'success', hint: acc.last_error ?? '余额已达到 OpenMinds 的每日领取上限，低于上限时会补足。' }
      : acc.last_checked_in === true
        ? { text: '签到成功', color: 'success', hint: null }
        : acc.last_checked_in === false
          ? { text: '今日已签', color: 'primary', hint: null }
          : // null is nobody's word: rendering it as 今日已签 showed no evidence as evidence.
            {
              text: '已登录·未确认',
              color: 'warning',
              hint: '本次没能确认今天的签到是否落地：站点没给回执，余额也没动过。',
            }
  return acc.enabled ? state : { ...state, text: `${state.text}·已停用`, color: 'default' }
}

const hiyoLoginHint = '如需授权，请在弹出的窗口中阅读并确认条款，登录 GitHub 并完成授权（最多 5 分钟）。'

type RowAction = { key: string; label: string; color: 'default' | 'secondary' | 'danger' | 'success' | 'warning'; run: () => void }

function chatRequestAction(account: Account): Pick<RowAction, 'label' | 'color'> {
  if (!account.chat_request_enabled) return { label: '自动请求设置', color: 'default' }
  if (!account.enabled) return { label: '自动请求已暂停', color: 'default' }
  switch (account.chat_request_status) {
    case 'success': return { label: '请求已成功', color: 'success' }
    case 'failed': return { label: '请求待重试', color: 'danger' }
    case 'pending': return { label: '请求执行中', color: 'secondary' }
    default: return { label: '自动请求已开启', color: 'secondary' }
  }
}

/** Keep optional actions in a predictable order while rendering only the actions each row has. */
const ACTION_SLOTS = [
  { key: 'lucky-cards' },
  { key: 'lucky-settings' },
  { key: 'luna-pot' },
  { key: 'luna-lasso' },
  { key: 'chat-request' },
  { key: 'balance' },
  { key: 'browser' },
  { key: 'inject' },
  { key: 'bootstrap' },
] as const

const host = (url: string) => url.replace(/^https?:\/\//, '')

const runAt = (iso: string | null) =>
  iso
    ? new Date(iso).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
    : '—'

const beijingToday = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date())

function lunaPotActionColor(account: Account): RowAction['color'] {
  if (account.luna_pot_today_result === 'won') return 'success'
  if (account.luna_pot_today_result === 'lost' || account.luna_pot_today_result === 'not_entered') return 'warning'
  return account.luna_pot_enabled ? 'secondary' : 'default'
}

function lunaPotActionHint(account: Account): string {
  if (account.luna_pot_today_result === 'won') return '聚宝盆 · 今日已中奖'
  if (account.luna_pot_today_result === 'lost') return '聚宝盆 · 今日未中奖'
  if (account.luna_pot_today_result === 'not_entered') return '聚宝盆 · 本轮未参与'
  if (account.luna_pot_today_result === 'open') return '聚宝盆 · 等待开奖'
  return `聚宝盆 · 自动投入${account.luna_pot_enabled ? '已开启' : '已关闭'}`
}

function lunaLassoActionColor(account: Account): RowAction['color'] {
  if (account.luna_lasso_today_won === true) return 'success'
  if (account.luna_lasso_today_won === false) return 'warning'
  return account.luna_lasso_enabled ? 'secondary' : 'default'
}

function lunaLassoActionHint(account: Account): string {
  if (account.luna_lasso_today_won === true) return '今日套牛 · 已套中'
  if (account.luna_lasso_today_won === false) return '今日套牛 · 已完成，未套中'
  return account.luna_lasso_enabled ? '自动套牛已开启' : '自动套牛设置'
}

function LuckyCardResults({ account }: { account: Account }) {
  const cards = account.last_lucky_cards ?? []

  return (
    <Card className="border border-default-200 bg-default-50/40" shadow="none">
      <CardBody className="gap-3 p-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <h3 className="text-sm font-medium">最近一次抽取结果</h3>
          <span className="text-tiny text-default-500">
            {cards.length} 次{account.last_lucky_cards_at ? ` · ${runAt(account.last_lucky_cards_at)}` : ''}
          </span>
        </div>
        {cards.length === 0 ? (
          <p className="text-sm text-default-500">暂无已保存的抽卡结果。</p>
        ) : (
          <ol className="grid gap-2 sm:grid-cols-2">
            {cards.map((card, index) => (
              <li key={`${index}-${card.card_code ?? card.card_name ?? 'card'}`} className="min-w-0 rounded-medium border border-default-200 bg-background p-3">
                <div className="mb-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <span className="text-tiny text-default-500">第 {index + 1} 次</span>
                  <span className="text-sm font-semibold text-success">
                    {card.reward == null ? '奖励未知' : `+${card.reward}`}
                  </span>
                </div>
                <p className="break-words text-sm font-medium">{card.card_name?.trim() || '卡牌名称未知'}</p>
                {card.card_code && (
                  <p className="mt-1 break-all font-mono text-tiny text-default-500">卡码：{card.card_code}</p>
                )}
                {card.balance != null && (
                  <p className="mt-1 font-mono text-tiny text-default-500">抽后余额：{money(card.balance)}</p>
                )}
              </li>
            ))}
          </ol>
        )}
      </CardBody>
    </Card>
  )
}

const POT_PARTICIPATION_LABELS: Record<LunaPotRound['participation'], string> = {
  unknown: '暂无法确认',
  not_joined: '尚未投入',
  pending: '投入待确认',
  joined: '已投入',
}

const POT_RESULT_LABELS: Record<LunaPotRound['result'], string> = {
  open: '待开奖',
  won: '已中奖',
  lost: '未中奖',
  not_entered: '本轮未参与',
  unknown: '暂无法确认',
}

function LunaPotRoundCard({ title, round }: { title: string; round: LunaPotRound }) {
  const won = round.result === 'won'
  return (
    <Card className="border border-default-200 bg-default-50/40" shadow="none">
      <CardBody className="gap-2 p-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <h3 className="text-sm font-medium">{title}</h3>
          <span className="font-mono text-tiny text-default-500">{round.day}</span>
        </div>
        <dl className="grid gap-1 text-sm sm:grid-cols-2">
          <div className="flex flex-wrap gap-x-1">
            <dt className="text-default-500">参与情况</dt>
            <dd>{POT_PARTICIPATION_LABELS[round.participation]}</dd>
          </div>
          <div className="flex flex-wrap gap-x-1">
            <dt className="text-default-500">开奖结果</dt>
            <dd className={won ? 'font-medium text-success' : ''}>{POT_RESULT_LABELS[round.result]}</dd>
          </div>
        </dl>
        {won && round.prize != null && (
          <p className="text-sm font-medium text-success">中奖额度 {round.prize.toLocaleString('zh-CN')}</p>
        )}
        {round.message && <p className="break-words text-xs text-default-500">{round.message}</p>}
      </CardBody>
    </Card>
  )
}

function LunaLassoAutoCard({ state }: { state: LunaLassoState }) {
  const result = state.last_auto?.result
  if (!state.last_auto || !result) return null
  const wins = result.attempts.filter((attempt) => attempt.success).length

  return (
    <Card className="border border-default-200 bg-default-50/40" shadow="none">
      <CardBody className="gap-2 p-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <h3 className="text-sm font-medium">最近一次自动套牛</h3>
          <span className="font-mono text-tiny text-default-500">{state.last_auto.day}</span>
        </div>
        <p className="text-sm text-default-600">
          完成 {result.attempts.length} 局，套中 {wins} 局，累计奖励 +{result.total_reward}，剩余 {result.remaining} 次
        </p>
        {result.error && <p className="break-words text-xs text-danger">{result.error}</p>}
      </CardBody>
    </Card>
  )
}

function canRetryLunaLasso(state: LunaLassoState | null): boolean {
  const result = state?.last_auto?.result
  return Boolean(
    state?.status?.used === 0 &&
    state.status.remaining > 0 &&
    state.last_auto?.day === beijingToday() &&
    result?.error &&
    result.attempts.length === 0 &&
    (result.retry_count ?? 0) === 0,
  )
}

/** A result from a previous local calendar day is history, not today's state.
 *
 * `last_run_at` is stored as an ISO UTC timestamp. Comparing Date parts here lets the
 * browser's local timezone decide what "today" means, which is also how the timestamp
 * is rendered in the table. A missing/invalid timestamp is deliberately not treated as
 * today: a successful result without a current-day run must not hide a pending check-in.
 */
const ranToday = (iso: string | null): boolean => {
  if (!iso) return false
  const run = new Date(iso)
  if (Number.isNaN(run.getTime())) return false
  const now = new Date()
  return (
    run.getFullYear() === now.getFullYear() &&
    run.getMonth() === now.getMonth() &&
    run.getDate() === now.getDate()
  )
}

export default function App() {
  const cardLayout = useCardLayout()
  const [accounts, setAccounts] = useState<Account[]>([])
  const [accountOrder, setAccountOrder] = useState(readAccountOrder)
  const [orderMessage, setOrderMessage] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [cardBusyIds, setCardBusyIds] = useState<Set<number>>(new Set())
  const [balanceBusyIds, setBalanceBusyIds] = useState<Set<number>>(new Set())
  const [refreshingAllBalances, setRefreshingAllBalances] = useState(false)
  const [bulkBalanceProgress, setBulkBalanceProgress] = useState<{ completed: number; total: number } | null>(null)
  const [batchIds, setBatchIds] = useState<Set<number> | null>(null)
  const batching = batchIds !== null
  const [editing, setEditing] = useState<Account | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [search, setSearch] = useState('')
  const [injecting, setInjecting] = useState<Account | null>(null)
  const [deletingAccounts, setDeletingAccounts] = useState<Account[]>([])
  const [deletingSelected, setDeletingSelected] = useState(false)
  const [cardAccount, setCardAccount] = useState<Account | null>(null)
  const [chatRequestAccount, setChatRequestAccount] = useState<Account | null>(null)
  const [cardMode, setCardMode] = useState<'results' | 'settings'>('results')
  const [potAccount, setPotAccount] = useState<Account | null>(null)
  const [potState, setPotState] = useState<LunaPotState | null>(null)
  const [potBusyId, setPotBusyId] = useState<number | null>(null)
  const [savingPotSettings, setSavingPotSettings] = useState(false)
  const [potError, setPotError] = useState<string | null>(null)
  const potRequestId = useRef(0)
  const [lassoAccount, setLassoAccount] = useState<Account | null>(null)
  const [lassoState, setLassoState] = useState<LunaLassoState | null>(null)
  const [lassoBusyId, setLassoBusyId] = useState<number | null>(null)
  const [savingLassoSettings, setSavingLassoSettings] = useState(false)
  const [lassoError, setLassoError] = useState<string | null>(null)
  const lassoRequestId = useRef(0)
  const [savingCardSettings, setSavingCardSettings] = useState(false)
  const [autoDrawEnabled, setAutoDrawEnabled] = useState(true)
  const [cardTimezone, setCardTimezone] = useState('UTC')
  const [forumEnabled, setForumEnabled] = useState(false)
  const [forumTitle, setForumTitle] = useState('')
  const [forumContent, setForumContent] = useState('')
  const [batchAddDefaults, setBatchAddDefaults] = useState<{
    baseUrl: string
    loginMethod: LoginMethod
    mechanism: Mechanism
    checkinAfter: string
  }>({
    baseUrl: '',
    loginMethod: 'password',
    mechanism: 'auto',
    checkinAfter: '',
  })
  const { isOpen, onOpen, onClose } = useDisclosure()
  const { isOpen: injectOpen, onOpen: onInjectOpen, onClose: onInjectClose } = useDisclosure()
  const { isOpen: deleteOpen, onOpen: onDeleteOpen, onClose: onDeleteClose } = useDisclosure()
  const { isOpen: cleanupOpen, onOpen: onCleanupOpen, onClose: onCleanupClose } = useDisclosure()
  const { isOpen: cardOpen, onOpen: onCardOpen, onClose: onCardClose } = useDisclosure()
  const { isOpen: chatRequestOpen, onOpen: onChatRequestOpen, onClose: onChatRequestClose } = useDisclosure()
  const { isOpen: potOpen, onOpen: onPotOpen, onClose: onPotClose } = useDisclosure()
  const { isOpen: lassoOpen, onOpen: onLassoOpen, onClose: onLassoClose } = useDisclosure()
  const { isOpen: batchAddOpen, onOpen: onBatchAddOpen, onClose: onBatchAddClose } = useDisclosure()
  const { sentinel, stuck } = useStuck()

  const refresh = useCallback(async (): Promise<Account[] | null> => {
    setLoading(true)
    try {
      const latest = await api.listAccounts()
      setAccounts(latest)
      const currentIds = new Set(latest.map((account) => String(account.id)))
      setSelected((current) => new Set(Array.from(current).filter((id) => currentIds.has(id))))
      setCardAccount((current) => current ? latest.find((account) => account.id === current.id) ?? current : current)
      setLassoAccount((current) => current ? latest.find((account) => account.id === current.id) ?? current : current)
      // Deliberately does not clear `error`: this runs inside run()'s finally, and
      // clearing here wiped every failure before it could render.
      return latest
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return null
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  useEffect(() => {
    function syncOrder(event: StorageEvent) {
      if (event.key === ACCOUNT_ORDER_KEY || event.key === null) setAccountOrder(readAccountOrder())
    }
    window.addEventListener('storage', syncOrder)
    return () => window.removeEventListener('storage', syncOrder)
  }, [])

  useEffect(() => {
    if (!chatRequestOpen || !chatRequestAccount) return
    let refreshing = false
    const refreshRequestStatus = async () => {
      if (refreshing) return
      refreshing = true
      try {
        const latest = await api.listAccounts()
        setAccounts(latest)
        const current = latest.find((account) => account.id === chatRequestAccount.id)
        if (current) setChatRequestAccount(current)
      } catch {
        // Status polling is read-only. Keep the panel usable if this one refresh fails.
      } finally {
        refreshing = false
      }
    }
    void refreshRequestStatus()
    const timer = window.setInterval(() => void refreshRequestStatus(), 10000)
    return () => window.clearInterval(timer)
  }, [chatRequestOpen, chatRequestAccount?.id])

  async function run<T>(id: number | null, action: () => Promise<T>, onDone: (result: T) => void) {
    setBusyId(id)
    setError(null)
    try {
      onDone(await action())
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusyId(null)
      await refresh()
    }
  }

  /** Reload the list, and report what the pasted credential turned out to be worth.
   *
   *  The account is saved either way — a site behind a WAF can refuse a perfectly good
   *  cookie (ADR-0010), so a failed check is a warning, never a lost account. Silence here
   *  would mean discovering it at 08:30 tomorrow instead. */
  async function afterSaved(saved?: AccountSaved) {
    await refresh()
    if (saved && isHiyoGitHub(saved.account.base_url, saved.account.login_method)) {
      toast(`${saved.account.name} 已保存。单独点击「签到」可登录并签到，「浏览器登录」仅授权。`, true)
      return
    }
    const check = saved?.credential
    if (!check) return
    if (check.ok) {
      const who = check.username ? `${check.username}` : '已登录'
      const balance = check.quota != null ? `，余额 ${toastMoney(check.quota, saved.account)}` : ''
      toast(`${saved.account.name}: 凭据可用（${who}${balance}）`, true)
    } else {
      toast(`${saved.account.name}: 账号已保存，但凭据没通过 —— ${check.warning ?? '站点没有说明原因'}`, false)
    }
  }

  const checkIn = (acc: Account) => {
    if (isStellaisle(acc.base_url) && acc.login_method === 'password') {
      toast(hasStellaisleRecovery(acc)
        ? `${acc.name} 正在查询签到状态。需要时会自动登录，请留意官网窗口的验证提示。`
        : `${acc.name} 正在查询签到状态。若需登录，请在 5 分钟内确认两项声明并登录。`, true)
    } else if (isHiyoGitHub(acc.base_url, acc.login_method)) {
      toast(`${acc.name} 正在检查 Hiyo Free 签到状态。${hiyoLoginHint}`, true)
    } else if (loginControls(acc).inject) toast(`${acc.name}: 正在签到，要走一次浏览器登录，可能要 1~2 分钟`, true)
    return run(acc.id, () => api.checkIn(acc.id), (outcome) => toast(
      `${acc.name}: ${describe(outcome, acc)}`,
      outcome.checkin_unavailable || outcome.skip_reason === 'window_closed' ? 'warning' : outcome.success,
    ))
  }

  async function refreshBalanceWithRetry(accountId: number) {
    let result
    try {
      result = await api.refreshBalance(accountId)
    } catch {
      await new Promise<void>((resolve) => window.setTimeout(resolve, 800))
      return api.refreshBalance(accountId)
    }

    if (result.success && result.balance != null) return result
    await new Promise<void>((resolve) => window.setTimeout(resolve, 800))
    return api.refreshBalance(accountId)
  }

  async function refreshBalance(acc: Account) {
    if (refreshingAllBalances || balanceBusyIds.has(acc.id)) return
    setBalanceBusyIds((previous) => new Set(previous).add(acc.id))
    try {
      const result = await refreshBalanceWithRetry(acc.id)
      if (!result.success || result.balance == null) {
        toast(`${acc.name}: 余额刷新失败 —— ${result.error ?? '站点没有返回余额'}`, false)
        return
      }
      setAccounts((current) => current.map((account) => account.id === acc.id
        ? { ...account, last_quota: result.balance }
        : account))
      toast(`${acc.name} 余额已刷新为 ${money(result.balance, acc)}`, true)
    } catch (e) {
      toast(`${acc.name}: 余额刷新失败 —— ${e instanceof Error ? e.message : String(e)}`, false)
    } finally {
      setBalanceBusyIds((previous) => {
        const next = new Set(previous)
        next.delete(acc.id)
        return next
      })
      await refresh()
    }
  }

  async function refreshAllBalances() {
    if (
      refreshingAllBalances || balanceBusyIds.size > 0 || busyId !== null || batching ||
      cardBusyIds.size > 0 || accounts.length === 0
    ) return

    const targets = [...accounts]
    let successful = 0
    const failures: string[] = []
    setRefreshingAllBalances(true)
    setBulkBalanceProgress({ completed: 0, total: targets.length })
    setBalanceBusyIds(new Set(targets.map((account) => account.id)))
    setError(null)

    let completed = 0
    await Promise.all(targets.map(async (account) => {
      try {
        const result = await refreshBalanceWithRetry(account.id)
        if (!result.success || result.balance == null) {
          failures.push(`${account.name}: ${result.error ?? '站点没有返回余额'}`)
        } else {
          successful += 1
          setAccounts((current) => current.map((item) => item.id === account.id
            ? { ...item, last_quota: result.balance }
            : item))
        }
      } catch (e) {
        failures.push(`${account.name}: ${e instanceof Error ? e.message : String(e)}`)
      } finally {
        setBalanceBusyIds((previous) => {
          const next = new Set(previous)
          next.delete(account.id)
          return next
        })
        completed += 1
        setBulkBalanceProgress({ completed, total: targets.length })
      }
    }))

    setRefreshingAllBalances(false)
    setBulkBalanceProgress(null)
    setError(failures.length
      ? `余额刷新失败（${failures.length} 个）${failures.length <= 3 ? `：${failures.join('；')}` : `：${failures.slice(0, 3).join('；')}；其余 ${failures.length - 3} 个请查看对应账号。`}`
      : null)
    toast(`余额刷新完成：${successful} 个成功，${failures.length} 个失败`, failures.length ? 'warning' : true)
    await refresh()
  }

  const browserLogin = (acc: Account) => {
    if (isHiyoGitHub(acc.base_url, acc.login_method)) {
      toast(`${acc.name} 正在打开 Hiyo Free 登录窗口。${hiyoLoginHint}`, true)
      return run(acc.id, () => api.browserLogin(acc.id, false, false), (result) => {
        toast(result.warning ?? (result.session_stored
          ? `${acc.name} 已完成 Hiyo Free 登录。点击「签到」可领取今日奖励。`
          : `${acc.name} 未能确认 Hiyo Free 登录状态，请重新登录。`), result.session_stored && !result.warning)
      })
    }
    const isPenguin = acc.base_url.replace(/\/+$/, '') === 'https://go.penguin.ooo'
    toast(
      isPenguin
        ? `${acc.name}: 正在自动登录并完成滑块验证，必要时可在窗口中继续操作（最多等 5 分钟）`
        : `${acc.name}: 正在打开浏览器窗口，请在窗口里登录并授权（最多等 5 分钟）`,
      true,
    )
    return run(acc.id, () => api.browserLogin(acc.id), (result) =>
      toast(
        result.warning
          ? `${acc.name}: 会话已保存，之后仍用浏览器登录签到（${result.warning}）`
          : isPenguin
            ? `${acc.name}: 已完成 Penguin Go 登录，会话已保存`
            : `${acc.name}: 已登录${result.username ? `，已设置密码（${result.username}）` : ''}`,
        true,
      ),
    )
  }

  const bootstrap = (acc: Account) =>
    run(acc.id, () => api.bootstrap(acc.id), (result) => toast(`${acc.name}: 已设置密码（${result.username}）`, true))

  function openLuckySettings(acc: Account) {
    setCardAccount(acc)
    setCardMode('settings')
    setForumEnabled(acc.lucky_forum_enabled)
    setForumTitle(acc.lucky_forum_title ?? '')
    setForumContent(acc.lucky_forum_content ?? '')
    setAutoDrawEnabled(acc.lucky_auto_draw_enabled)
    setCardTimezone(acc.lucky_timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
    onCardOpen()
  }

  function openChatRequestSettings(acc: Account) {
    setChatRequestAccount(acc)
    onChatRequestOpen()
  }

  function saveChatRequestAccount(updated: Account) {
    setChatRequestAccount(updated)
    setAccounts((current) => current.map((account) => account.id === updated.id ? updated : account))
  }

  async function refreshLunaPot(id: number) {
    const requestId = ++potRequestId.current
    setPotBusyId(id)
    setPotError(null)
    try {
      const state = await api.lunaPot(id)
      if (requestId !== potRequestId.current) return
      setPotState(state)
      setPotError(state.error)
      setAccounts((current) => current.map((account) => account.id === id
        ? {
            ...account,
            luna_pot_enabled: state.enabled,
            luna_pot_today_result: state.round?.result ?? null,
          }
        : account))
      return { state, error: state.error }
    } catch (e) {
      if (requestId !== potRequestId.current) return
      const error = e instanceof Error ? e.message : String(e)
      setPotError(error)
      return { state: null, error }
    } finally {
      if (requestId === potRequestId.current) setPotBusyId(null)
    }
  }

  function openLunaPot(acc: Account) {
    setPotAccount(acc)
    setPotState(null)
    setPotError(null)
    onPotOpen()
    void refreshLunaPot(acc.id)
  }

  function closeLunaPot() {
    if (savingPotSettings) return
    potRequestId.current += 1
    setPotBusyId(null)
    onPotClose()
  }

  async function saveLunaPotEnabled(enabled: boolean) {
    if (!potAccount || savingPotSettings) return
    const account = potAccount
    setSavingPotSettings(true)
    setPotError(null)
    try {
      const saved = await api.saveLunaPotSettings(account.id, enabled)
      if ('round' in saved) {
        setPotState(saved)
        setPotError(saved.error)
      } else {
        setPotState((current) => current ? { ...current, enabled: saved.enabled } : current)
      }
      setAccounts((current) => current.map((item) =>
        item.id === account.id ? { ...item, luna_pot_enabled: saved.enabled } : item))
      if (!saved.enabled) {
        toast(`${account.name}: 已关闭每日聚宝盆自动投入`, true)
        return
      }

      const latest = 'round' in saved ? { state: saved, error: saved.error } : await refreshLunaPot(account.id)
      await refresh()
      if (!latest) return
      const round = latest.state?.round
      const today = round ? `${round.day} · ${POT_PARTICIPATION_LABELS[round.participation]}` : '暂无当期记录'
      const detail = latest.error || round?.message
      toast(`${account.name} 已开启每日自动投入。${today}${detail ? `（${detail}）` : ''}`, latest.error ? 'warning' : true)
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setPotError(message)
      toast(`${account.name}: 聚宝盆设置没能保存 —— ${message}`, false)
    } finally {
      setSavingPotSettings(false)
    }
  }

  async function refreshLunaLasso(id: number) {
    const requestId = ++lassoRequestId.current
    setLassoBusyId(id)
    setLassoError(null)
    try {
      const state = await api.lunaLasso(id)
      if (requestId !== lassoRequestId.current) return
      setLassoState(state)
      setLassoError(state.error)
      const attempts = state.last_auto?.day === beijingToday() ? state.last_auto.result.attempts : []
      const won = attempts.length > 0 ? attempts.some((attempt) => attempt.success) : null
      setAccounts((current) => current.map((account) => account.id === id
        ? { ...account, luna_lasso_enabled: state.enabled, luna_lasso_today_won: won }
        : account))
      return { state, error: state.error }
    } catch (e) {
      if (requestId !== lassoRequestId.current) return
      const error = e instanceof Error ? e.message : String(e)
      setLassoError(error)
      return { state: null, error }
    } finally {
      if (requestId === lassoRequestId.current) setLassoBusyId(null)
    }
  }

  function openLunaLasso(acc: Account) {
    setLassoAccount(acc)
    setLassoState(null)
    setLassoError(null)
    onLassoOpen()
    void refreshLunaLasso(acc.id)
  }

  function closeLunaLasso() {
    if (savingLassoSettings) return
    lassoRequestId.current += 1
    setLassoBusyId(null)
    onLassoClose()
  }

  async function saveLunaLassoEnabled(enabled: boolean, retryFailed = false) {
    if (!lassoAccount || savingLassoSettings) return
    if (retryFailed) {
      const used = lassoState?.status?.used ?? '未知'
      const remaining = lassoState?.status?.remaining ?? '未知'
      const confirmed = window.confirm(
        `官网当前显示已用 ${used} 次、剩余 ${remaining} 次。上次结果未确认；继续后面板会自动尝试官网今天剩余的次数，最多 ${remaining} 次。要继续吗？`,
      )
      if (!confirmed) return
    }
    const account = lassoAccount
    setSavingLassoSettings(true)
    setLassoError(null)
    try {
      const saved = await api.saveLunaLassoSettings(account.id, enabled, retryFailed)
      if ('status' in saved) {
        setLassoState(saved)
        setLassoError(saved.error)
      } else {
        setLassoState((current) => current ? { ...current, enabled: saved.enabled } : current)
      }
      setAccounts((current) => current.map((item) =>
        item.id === account.id ? { ...item, luna_lasso_enabled: saved.enabled } : item))
      setLassoAccount((current) => current?.id === account.id
        ? { ...current, luna_lasso_enabled: saved.enabled }
        : current)
      if (!saved.enabled) {
        toast(`${account.name}: 已关闭每日自动套牛`, true)
        return
      }

      const latest = 'status' in saved
        ? { state: saved, error: saved.error }
        : await refreshLunaLasso(account.id)
      await refresh()
      if (!latest) return
      const run = latest.state?.last_auto?.result
      const detail = latest.error || run?.error
      const outcome = run
        ? `今天完成 ${run.attempts.length} 局，套中 ${run.attempts.filter((attempt) => attempt.success).length} 局，剩余 ${run.remaining} 次。`
        : '今天的自动套牛已开启。'
      toast(`${account.name}: ${outcome}${detail ? `（${detail}）` : ''}`, detail ? 'warning' : true)
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setLassoError(message)
      toast(`${account.name}: ${retryFailed ? '重试' : '自动套牛设置'}没能完成 —— ${message}`, false)
    } finally {
      setSavingLassoSettings(false)
    }
  }

  async function startLuckyCards(acc: Account) {
    setCardAccount(acc)
    setCardMode('results')
    onCardOpen()
    const timezone = acc.lucky_timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
    setCardBusyIds((previous) => new Set(previous).add(acc.id))
    toast(
      acc.lucky_forum_enabled
        ? `${acc.name}: 正在按已保存的留言设置抽取卡牌`
        : `${acc.name}: 正在读取签到后的可用抽卡次数`,
      true,
    )
    try {
      const result = await api.luckyCards(acc.id, { timezone })
      if (result.draws.length) {
        const completedAt = new Date().toISOString()
        setCardAccount((current) => current?.id === acc.id
          ? { ...current, last_lucky_cards: result.draws, last_lucky_cards_at: completedAt }
          : current)
        setAccounts((current) => current.map((account) => account.id === acc.id
          ? { ...account, last_lucky_cards: result.draws, last_lucky_cards_at: completedAt }
          : account))
      }
      let message = result.draws.length ? `抽到 ${result.draws.length} 张，详细结果已显示在窗口中` : '没有剩余抽卡次数'
      if (result.balance != null) message += `，免费额度 ${result.balance.toFixed(2)}`
      if (result.draws_available != null) message += `，剩余 ${result.draws_available} 次`
      if (result.forum_posted) message += '，论坛留言已发布'
      if (result.checkin_error) message += `，签到检查：${result.checkin_error}`
      if (result.error) message += `，${result.error}`
      toast(`${acc.name}: ${message}`, result.error ? 'warning' : true)
    } catch (e) {
      toast(`${acc.name}: 幸运卡牌操作失败 —— ${e instanceof Error ? e.message : String(e)}`, false)
    } finally {
      setCardBusyIds((previous) => {
        const next = new Set(previous)
        next.delete(acc.id)
        return next
      })
      await refresh()
    }
  }

  async function saveLuckyCardSettings() {
    if (!cardAccount) return
    const acc = cardAccount
    setSavingCardSettings(true)
    try {
      await api.saveLuckyCardSettings(acc.id, {
        enabled: forumEnabled,
        title: forumTitle.trim(),
        content: forumContent.trim(),
        auto_draw_enabled: autoDrawEnabled,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || cardTimezone || 'UTC',
      })
      await refresh()
      toast(
        `${acc.name}: 幸运卡牌设置已保存，定时抽卡${autoDrawEnabled ? '已开启' : '已关闭'}，自动留言${forumEnabled ? '已开启' : '已关闭'}`,
        true,
      )
      onCardClose()
    } catch (e) {
      toast(`${acc.name}: 留言设置没能保存 —— ${e instanceof Error ? e.message : String(e)}`, false)
    } finally {
      setSavingCardSettings(false)
    }
  }

  /** Deliberately not run(): that sets busyId, which would put the row's 签到 button into a
   *  loading spinner just because someone picked a colour. */
  async function saveAvatar(acc: Account, patch: { avatar_color: AvatarColor; avatar_shape: AvatarShape }) {
    setAccounts((prev) => prev.map((a) => (a.id === acc.id ? { ...a, ...patch } : a)))
    try {
      await api.updateAccount(acc.id, patch)
    } catch (e) {
      setAccounts((prev) =>
        prev.map((a) =>
          a.id === acc.id ? { ...a, avatar_color: acc.avatar_color, avatar_shape: acc.avatar_shape } : a,
        ),
      )
      toast(`${acc.name}: 头像没保存成功 —— ${e instanceof Error ? e.message : String(e)}`, false)
    }
  }

  // A modal rather than `window.confirm`, because the profile is a choice and confirm cannot
  // hold one. What that choice is about: the profile holds the IdP session, so the old
  // "profile 保留" left a live github.com login on disk under a name nothing showed.
  function askToDelete(acc: Account) {
    setDeletingAccounts([acc])
    onDeleteOpen()
  }

  function askToDeleteSelected() {
    const targets = accounts.filter((account) => selected.has(String(account.id)))
    if (!targets.length) return
    setDeletingAccounts(targets)
    onDeleteOpen()
  }

  async function remove(targets: Account[], forgetProfile: boolean) {
    if (targets.length === 1) {
      const [account] = targets
      await run(
        account.id,
        () => api.deleteAccount(account.id, forgetProfile),
        (result) =>
          toast(`${account.name}: 已删除${result.profile_removed ? '，浏览器 profile 一起删了' : ''}`, true),
      )
      return
    }
    if (!targets.length) return

    setDeletingSelected(true)
    setError(null)
    const failures: Array<{ account: Account; message: string }> = []
    let profilesRemoved = 0
    let requestsSucceeded = 0
    try {
      // Delete in sequence so profiles shared by legacy account layouts are not removed
      // concurrently. Keep going after an error so one stuck profile cannot block the rest.
      for (const account of targets) {
        try {
          const result = await api.deleteAccount(account.id, forgetProfile)
          requestsSucceeded += 1
          if (result.profile_removed) profilesRemoved += 1
        } catch (e) {
          failures.push({ account, message: e instanceof Error ? e.message : String(e) })
        }
      }

      const latest = await refresh()
      const remainingFailures = latest
        ? failures.filter(({ account }) => latest.some((current) => current.id === account.id))
        : failures
      const removedDespiteError = latest
        ? failures.filter(({ account }) => !latest.some((current) => current.id === account.id))
        : []
      const removedCount = latest
        ? targets.filter((account) => !latest.some((current) => current.id === account.id)).length
        : requestsSucceeded
      setSelected(new Set(remainingFailures.map(({ account }) => String(account.id))))

      if (failures.length) {
        const details = [
          ...remainingFailures.map(({ account, message }) => `${account.name}: ${message}`),
          ...removedDespiteError.map(({ account, message }) => `${account.name}: 账号记录已删除，但请求返回异常（${message}），请检查 profile`),
        ]
        setError(details.join(' · '))
        toast(`已删除 ${removedCount} 个账号，${failures.length} 项需要检查`, 'warning')
      } else {
        toast(`已删除 ${targets.length} 个选中账号${profilesRemoved ? `，同时删除 ${profilesRemoved} 个浏览器 profile` : ''}`, true)
      }
    } finally {
      setDeletingSelected(false)
    }
  }

  async function checkInMany(ids: number[]) {
    if (ids.length === 0) return
    setBatchIds(new Set(ids))
    setError(null)
    try {
      const results = await api.checkInMany(ids)
      const outcomes = Object.values(results)
      const failed = Object.entries(results).filter(([, o]) =>
        !o.success && !o.checkin_unavailable && o.skip_reason !== 'window_closed',
      )
      const unavailable = outcomes.filter((o) => o.checkin_unavailable).length
      const waitingForWindow = outcomes.filter((o) => o.skip_reason === 'window_closed').length
      let summary = `签到完成：${outcomes.filter((o) => o.success && o.skip_reason !== 'window_closed').length}/${ids.length} 成功`
      if (unavailable) summary += `，${unavailable} 个账号未识别签到入口`
      if (waitingForWindow) summary += `，${waitingForWindow} 个账号暂未开放，面板会继续检测`
      toast(summary, failed.length ? false : unavailable || waitingForWindow ? 'warning' : true)
      if (failed.length) {
        setError(
          failed
            .map(([id, o]) => `${accounts.find((a) => a.id === Number(id))?.name ?? id}: ${o.error}`)
            .join(' · '),
        )
      }
      setSelected(new Set())
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBatchIds(null)
      await refresh()
    }
  }

  function openForm(acc: Account | null) {
    setEditing(acc)
    onOpen()
  }

  function openBatchAdd() {
    const candidates = selectedAccounts.length > 0 ? selectedAccounts : visible
    const sites = new Set(candidates.map((account) => account.base_url))
    const methods = new Set(candidates.map((account) => account.login_method))
    const mechanisms = new Set(candidates.map((account) => account.mechanism ?? 'auto'))
    const checkinTimes = new Set(candidates.map((account) => account.checkin_after ?? ''))
    setBatchAddDefaults({
      baseUrl: sites.size === 1 ? candidates[0]?.base_url ?? '' : '',
      loginMethod: methods.size === 1 ? candidates[0]?.login_method ?? 'password' : 'password',
      mechanism: mechanisms.size === 1 ? candidates[0]?.mechanism ?? 'auto' : 'auto',
      checkinAfter: checkinTimes.size === 1 ? candidates[0]?.checkin_after ?? '' : '',
    })
    onBatchAddOpen()
  }

  function openInject(acc: Account) {
    setInjecting(acc)
    onInjectOpen()
  }

  /** Report what an injection proved, in the three shapes it can come back as.
   *
   *  `verified` is three-valued and the difference matters: true is the only evidence that
   *  tomorrow's unattended run will work, false means these cookies did not get through,
   *  and null means nobody asked — so it must not be reported as success. */
  async function afterInjected(acc: Account, result: IdpInjection) {
    await refresh()
    if (result.warning) toast(`${acc.name}: ${result.warning}`, false)
    if (result.verified === true) {
      toast(`${acc.name}: 已注入 ${result.injected} 条 cookie，无头登录验证通过，之后每天自动`, true)
    } else if (result.verified === false) {
      toast(`${acc.name}: 已注入 ${result.injected} 条，但登录没通过 —— ${result.reason ?? '站点没有说明原因'}`, false)
    } else {
      toast(`${acc.name}: 已注入 ${result.injected} 条 cookie，未验证，成不成要等下次签到`, true)
    }
  }

  /** The card layout has no table row to press, so its checkbox drives the same Set directly. */
  function toggleOne(id: number, on: boolean) {
    setSelected((prev) => {
      const next = new Set(prev)
      if (on) next.add(String(id))
      else next.delete(String(id))
      return next
    })
  }

  const ordered = useMemo(() => orderAccounts(accounts, accountOrder), [accounts, accountOrder])
  const query = search.trim().toLowerCase()
  const visible = query
    ? ordered.filter((a) => a.name.toLowerCase().includes(query) || a.base_url.toLowerCase().includes(query))
    : ordered
  const selectedAccounts = accounts.filter((account) => selected.has(String(account.id)))
  const selection = selectionSummary(visible, selected)
  const batchTargets = selection.targets
  const canRefreshBalances = !refreshingAllBalances && !balanceBusyIds.size && accounts.length > 0 &&
    busyId === null && !batching && !cardBusyIds.size
  // Over the full list, never `visible`: colours would jump around while typing a query.
  const skins = useMemo(() => defaultSkins(accounts), [accounts])

  function reorderAccount(account: Account, targetId: number) {
    const next = moveAccount(ordered, visible, account.id, targetId)
    if (!next) return
    setAccountOrder(next)
    setOrderMessage(`已将「${account.name}」移至第 ${next.indexOf(account.id) + 1} 位`)
    try {
      localStorage.setItem(ACCOUNT_ORDER_KEY, JSON.stringify(next))
    } catch {
      toast('浏览器无法保存账号顺序，本次调整仅在当前页面生效。', 'warning')
    }
  }

  // React Aria handles arrows during cell capture. Intercept them only on the reorder handle.
  function moveByKey(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
    const handle = event.target
    if (!(handle instanceof HTMLButtonElement) || !handle.dataset.accountHandle) return
    event.preventDefault()
    event.stopPropagation()
    const from = visible.findIndex(({ id }) => id === Number(handle.dataset.accountHandle))
    const target = visible[from + (event.key === 'ArrowUp' ? -1 : 1)]
    if (from < 0 || !target) return
    reorderAccount(visible[from], target.id)
    requestAnimationFrame(() => {
      handle.focus({ preventScroll: true })
      handle.scrollIntoView({ block: 'nearest' })
    })
  }

  // Both layouts use the same capability checks, busy states and handlers.
  const rendered = visible.map((acc) => {
    const chip = statusChip(acc)
    const controls = loginControls(acc)
    return {
      acc,
      chip,
      passwordMark: controls.passwordMark,
      passwordHint: hasStellaisleRecovery(acc) ? '已开启自动恢复登录，可在「编辑」中关闭'
        : isStellaisle(acc.base_url) ? '已保存账号密码，点击「签到」可在官网完成登录验证' : '已有账号密码，签到走纯 HTTP，不开浏览器',
      dragHandle: visible.length > 1 && (
        <AccountDragHandle account={acc} onMove={(targetId) => reorderAccount(acc, targetId)} />
      ),
      method: loginMethodMeta(acc.login_method),
      /** The site's own error, else why a status is less certain than it looks. */
      note: acc.last_error ?? chip.hint,
      busy: busyId === acc.id || !!batchIds?.has(acc.id),
      cardBusy: cardBusyIds.has(acc.id),
      balanceBusy: balanceBusyIds.has(acc.id),
      actions: [
        ...(acc.supports_lucky_cards
          ? [
              { key: 'lucky-cards', label: '幸运卡牌', color: 'secondary' as const, run: () => void startLuckyCards(acc) },
              { key: 'lucky-settings', label: '留言设置', color: 'default' as const, run: () => openLuckySettings(acc) },
            ]
          : []),
        ...(acc.supports_luna_pot
          ? [{ key: 'luna-pot', label: '聚宝盆', color: lunaPotActionColor(acc), run: () => openLunaPot(acc) }]
          : []),
        ...(acc.supports_luna_lasso
          ? [{ key: 'luna-lasso', label: acc.luna_lasso_enabled ? '自动套牛' : '套牛设置', color: lunaLassoActionColor(acc), run: () => openLunaLasso(acc) }]
          : []),
        ...(acc.supports_chat_request
          ? [{
              key: 'chat-request',
              ...chatRequestAction(acc),
              run: () => openChatRequestSettings(acc),
            }]
          : []),
        { key: 'balance', label: '刷新余额', color: 'default' as const, run: () => void refreshBalance(acc) },
        ...(controls.browser
          ? [{ key: 'browser', label: '浏览器登录', color: 'secondary' as const, run: () => void browserLogin(acc) }]
          : []),
        ...(controls.inject
          ? [{ key: 'inject', label: '注入会话', color: 'secondary' as const, run: () => openInject(acc) }]
          : []),
        ...(controls.bootstrap
          ? [{ key: 'bootstrap', label: '设置密码', color: 'default' as const, run: () => void bootstrap(acc) }]
          : []),
        { key: 'edit', label: '编辑', color: 'default', run: () => openForm(acc) },
        { key: 'remove', label: '删除', color: 'danger', run: () => askToDelete(acc) },
      ] as RowAction[],
      avatar: (
        <AccountAvatar
          name={acc.name}
          color={acc.avatar_color}
          shape={acc.avatar_shape}
          fallbackColor={skins.get(acc.id) ?? 'slate'}
          onPick={(color, shape) => saveAvatar(acc, { avatar_color: color, avatar_shape: shape })}
        />
      ),
    }
  })


  /** Keep utility actions beside the run time and row management at the far edge of the table. */
  const renderActions = (row: (typeof rendered)[number]) => {
    const actions: RowAction[] = [
      {
        key: 'checkin',
        label: row.acc.last_checkin_unavailable ? '重新检测' : '签到',
        color: 'default',
        run: () => void checkIn(row.acc),
      },
      ...ACTION_SLOTS.flatMap((slot) => row.actions.filter((action) => action.key === slot.key)),
      ...row.actions.filter((action) => !ACTION_SLOTS.some((slot) => slot.key === action.key)),
    ]
    const utilityActions = actions.filter((action) => action.key !== 'edit' && action.key !== 'remove')
    const managementActions = actions.filter((action) => action.key === 'edit' || action.key === 'remove')

    const renderAction = (action: RowAction) => {
      const buttonProps = {
        size: 'sm' as const,
        variant: 'light' as const,
        color: action.key === 'checkin' ? 'primary' as const : action.color,
        isLoading: action.key === 'checkin'
          ? row.busy
          : action.key === 'lucky-cards'
            ? row.cardBusy
            : action.key === 'balance'
              ? row.balanceBusy
            : action.key === 'luna-lasso'
              ? lassoBusyId === row.acc.id || (savingLassoSettings && lassoAccount?.id === row.acc.id)
              : action.key === 'edit' || action.key === 'remove'
                ? false
                : row.busy,
        isDisabled:
          (refreshingAllBalances && action.key !== 'balance') ||
          (balanceBusyIds.has(row.acc.id) && action.key !== 'balance') ||
          (action.key === 'lucky-settings' && row.cardBusy) ||
          (action.key === 'luna-lasso' && savingLassoSettings) ||
          (action.key === 'balance' && (refreshingAllBalances || row.busy || row.cardBusy)),
        onPress: action.run,
      }

      if (cardLayout) {
        return (
          <Button key={action.key} {...buttonProps} size="md" variant="flat"
            className="min-h-10 h-auto min-w-0 whitespace-normal px-1 py-2 leading-5">
            {action.label}
          </Button>
        )
      }

      if (action.key === 'balance' || action.key === 'luna-pot') {
        const hint = action.key === 'luna-pot'
          ? lunaPotActionHint(row.acc)
          : action.label
        return (
          <span key={action.key} className="inline-flex shrink-0 justify-center">
            <Tooltip content={hint}>
              <Button
                {...buttonProps}
                isIconOnly
                aria-label={action.label}
                title={hint}
                className="min-w-8 w-8 h-8 p-0"
              >
                {action.key === 'balance' ? <RefreshIcon /> : <LunaPotIcon />}
              </Button>
            </Tooltip>
          </span>
        )
      }

      return (
        <Button
          key={action.key}
          {...buttonProps}
          className="min-w-0 shrink-0 px-1.5 text-tiny"
          title={action.key === 'luna-lasso' ? lunaLassoActionHint(row.acc) : undefined}
        >
          {action.label}
        </Button>
      )
    }

    if (cardLayout) {
      const { acc, chip } = row
      const isPrimary = (action: RowAction) => action.key === 'checkin' || action.key === 'balance'
      const hints = []
      if (acc.supports_luna_pot) hints.push(lunaPotActionHint(acc))
      if (acc.supports_luna_lasso) hints.push(lunaLassoActionHint(acc))
      if (actions.some(({ key }) => key === 'browser') || isStellaisle(acc.base_url)) {
        hints.push('如需浏览器授权，请在运行面板的电脑上完成。')
      }
      return (
        <MobileAccountCard
          key={acc.id}
          account={acc}
          selected={selected.has(String(acc.id))}
          onSelect={(on) => toggleOne(acc.id, on)}
          avatar={row.avatar}
          dragHandle={row.dragHandle}
          status={<Chip color={chip.color} variant="flat" size="sm">{chip.text}</Chip>}
          lastRun={runAt(acc.last_run_at)}
          note={row.note}
          passwordHint={row.passwordMark && row.passwordHint}
          primaryActions={actions.filter(isPrimary).map(renderAction)}
          moreActions={actions.filter((action) => !isPrimary(action)).map(renderAction)}
          actionHints={hints}
        />
      )
    }
    return (
        <div className="flex w-full min-w-0 items-center justify-between gap-6">
          <div className="flex min-w-0 flex-wrap items-center gap-0.5">
            {utilityActions.map(renderAction)}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {managementActions.map(renderAction)}
          </div>
        </div>
    )
  }
  return (
    <div className="panel-page min-h-screen bg-background p-3 sm:p-6">
      <div className={cardLayout ? 'mobile-panel mx-auto max-w-2xl' : 'mx-auto max-w-[1400px] space-y-4 sm:space-y-6'} onKeyDownCapture={moveByKey}>
        {/* Sticky sentinel. The negative margin cancels the container's space-y so the header stays put. */}
        <div ref={sentinel} className="hidden h-0 -mb-6 lg:block" />
        <header
          data-account-toolbar={!cardLayout || undefined}
          className={cardLayout ? 'contents' : `sticky top-2 sm:top-4 z-30 flex flex-col border transition-all duration-300 ease-out ${
            stuck
              ? `gap-0 rounded-large bg-background/70 backdrop-blur-xl shadow-medium border-default-200/50 p-2 ${
                  selectedAccounts.length > 0
                    ? 'xl:flex-row xl:items-center xl:justify-between xl:gap-4'
                    : 'lg:flex-row lg:items-center lg:justify-between lg:gap-4'
                }`
              : `gap-3 rounded-none bg-transparent shadow-none border-transparent p-0 ${
                  selectedAccounts.length > 0
                    ? 'sm:gap-3 sm:items-stretch'
                    : 'lg:flex-row lg:items-center lg:justify-between lg:gap-4'
                }`
          }`}
        >
          {!cardLayout && (
            <div
              className={`grid min-w-0 transition-all duration-300 ease-out sm:flex-1 sm:grid-rows-[1fr] sm:opacity-100 ${
                stuck ? 'grid-rows-[0fr] opacity-0' : 'grid-rows-[1fr] opacity-100'
              }`}
            >
              <div className="account-heading overflow-hidden sm:overflow-visible">
                <h1 className="text-xl sm:text-2xl font-bold font-serif">自动签到管理面板</h1>
                <div
                  className={`grid transition-all duration-300 ease-out ${stuck ? 'grid-rows-[0fr] opacity-0' : 'grid-rows-[1fr] opacity-100'}`}
                >
                  <p className="overflow-hidden text-default-500 text-xs sm:whitespace-nowrap sm:text-sm">
                    <span className="account-hint-full">面板开着就会自动补签，每个账号每天成功一次，失败后按 15、30、60、120 分钟重试</span>
                    <span className="account-hint-short" title="每个账号每天成功一次，失败后按 15、30、60、120 分钟重试">每日自动补签<span>，失败后按 15、30、60、120 分钟重试</span></span>
                    <button
                      type="button"
                      onClick={onCleanupOpen}
                      className="ml-2 underline decoration-dotted underline-offset-2 hover:text-default-700"
                    >
                      清理 profile
                    </button>
                  </p>
                </div>
              </div>
            </div>
          )}
          <div
            className={cardLayout ? 'contents' : `flex min-w-0 flex-wrap items-center justify-end gap-2 sm:gap-1 ${
              selectedAccounts.length > 0 ? 'xl:flex-nowrap' : 'sm:flex-nowrap'
            }`}
          >
            <div className="mb-4 flex items-center gap-2 lg:contents">
              {cardLayout && (
                <div className="mr-auto flex min-w-0 items-center gap-2">
                  <span className="hidden h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary text-primary-foreground min-[360px]:grid">
                    <CalendarCheckIcon className="h-6 w-6" />
                  </span>
                  <div>
                    <h1 className="text-xl font-bold leading-tight">自动签到</h1>
                    <p className="text-xs leading-5 text-default-500">
                      共 {accounts.length} 个 · 启用 {accounts.filter((a) => a.enabled).length} 个
                    </p>
                  </div>
                </div>
              )}
              <ThemeToggle />
              {cardLayout && (
                <Button color="primary" className="shrink-0 px-3" onPress={() => openForm(null)}>+ 添加账号</Button>
              )}
            </div>
            <div className="panel-shortcuts grid grid-cols-3 gap-2 lg:contents">
              <AnnouncementBell
                sites={accounts.map((account) => account.base_url)}
                notifyNew={(count) => toast(`检测到 ${count} 条新站点公告`, 'warning')}
              />
              <ModelMonitorBell
                accounts={accounts}
                notifyNew={(message) => toast(message, 'warning')}
              />
              <TwelveZXRenewalBell
                accounts={accounts}
                notifyNew={(message) => toast(message, 'warning')}
              />
            </div>
            <div data-account-toolbar={cardLayout || undefined} className="panel-filter lg:contents">
              <div className="flex items-center gap-2 lg:contents">
                <Input
                  name="account-filter"
                  autoComplete="off"
                  isClearable
                  value={search}
                  onValueChange={setSearch}
                  onClear={() => setSearch('')}
                  placeholder={cardLayout ? '搜名称或网站' : '搜索名称或网站'}
                  aria-label="搜索账号"
                  startContent={<SearchIcon className="shrink-0 text-default-400" />}
                  className="min-w-0 flex-1 sm:w-48 sm:flex-none"
                  classNames={cardLayout ? { inputWrapper: 'bg-content1 shadow-none border border-default-200', input: 'text-base' } : FIELD}
                />
                {!cardLayout && (
                  <Button color="primary" variant="flat" className="shrink-0 min-w-16 px-4" onPress={() => openForm(null)}>
                    + 添加账号
                  </Button>
                )}
                <Tooltip content="批量添加同站账号">
                  <Button
                    color="default" variant="flat"
                    aria-label="批量添加同站账号" title="批量添加同站账号"
                    className="shrink-0 min-w-0 gap-1 px-2 lg:px-3"
                    onPress={openBatchAdd}
                  >
                    <BatchAddIcon className="lg:hidden" />
                    批量添加
                  </Button>
                </Tooltip>
              </div>
              {cardLayout && (
                <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-2 text-xs text-default-500">
                  <Checkbox
                    aria-label={query ? '全选筛选结果' : '全选账号'}
                    isSelected={selection.all}
                    isIndeterminate={selection.partial}
                    isDisabled={!visible.length || batching || deletingSelected}
                    onValueChange={(on) => setSelected(selectVisible(visible, on))}
                    className="-my-1 min-h-10"
                  >
                    <span className="text-sm text-default-600">全选{query ? '当前' : ''} ({visible.length})</span>
                  </Checkbox>
                  {selected.size > 0 ? (
                    <div className="flex items-center gap-1">
                      <span role="status">已选 {selected.size}{selection.hidden > 0 && `，含筛选外 ${selection.hidden} 个`}</span>
                      <Button variant="light" color="primary" className="min-w-0 px-2" isDisabled={batching || deletingSelected}
                        onPress={() => setSelected(new Set())}>清空</Button>
                    </div>
                  ) : (
                    <Button variant="light" className="min-w-0 px-1 text-xs text-default-500" onPress={onCleanupOpen}>
                      清理 profile
                    </Button>
                  )}
                </div>
              )}
            </div>
            <div className="panel-batch-bar lg:contents">
              <Tooltip content={bulkBalanceProgress
                ? `正在刷新余额 ${bulkBalanceProgress.completed}/${bulkBalanceProgress.total}`
                : '刷新所有账号余额'}>
                <Button
                  color="default"
                  variant="flat"
                  isIconOnly={!cardLayout || !!selected.size}
                  isLoading={refreshingAllBalances}
                  isDisabled={!canRefreshBalances}
                  aria-label="刷新所有账号余额"
                  title="刷新所有账号余额"
                  className={cardLayout ? 'min-w-11 h-11 px-2' : 'shrink-0 min-w-9 w-9 h-9 p-0'}
                  onPress={() => void refreshAllBalances()}
                >
                  {!refreshingAllBalances && <RefreshIcon />}
                  {cardLayout && !selected.size && (bulkBalanceProgress
                    ? `刷新中 ${bulkBalanceProgress.completed}/${bulkBalanceProgress.total}` : '刷新全部余额')}
                </Button>
              </Tooltip>
              <Button
                color="primary"
                className={cardLayout ? 'order-last h-11 min-w-0 flex-1 gap-1 px-1 font-semibold' : 'shrink-0'}
                isLoading={batching}
                isDisabled={refreshingAllBalances || deletingSelected || batchTargets.length === 0}
                onPress={() => checkInMany(batchTargets)}
              >
                {cardLayout && !batching && !selected.size && !query && <CalendarCheckIcon />}
                {batching ? `签到中 (${batchIds.size})` : selected.size ? `签到选中 (${selected.size})`
                  : query ? `签到筛选结果 (${batchTargets.length})` : '全部签到'}
              </Button>
              {selectedAccounts.length > 0 && (
                <Button
                  color="danger"
                  variant="flat"
                  className={cardLayout ? 'h-11 min-w-0 px-2' : 'shrink-0'}
                  isDisabled={deletingSelected || batching || refreshingAllBalances}
                  onPress={askToDeleteSelected}
                >
                  {cardLayout ? '删除选中' : `删除选中 (${selectedAccounts.length})`}
                </Button>
              )}
            </div>
          </div>
        </header>

        {error && (
          <Card className="border border-danger-200 bg-danger-50">
            <CardBody className="flex flex-row items-start justify-between gap-3 py-3">
              <p className="min-w-0 flex-1 text-sm text-danger-700 [overflow-wrap:anywhere]">{error}</p>
              <Button
                isIconOnly
                size="sm"
                variant="light"
                color="danger"
                aria-label="关闭错误提示"
                title="关闭错误提示"
                className="-my-1 shrink-0 text-lg"
                onPress={() => setError(null)}
              >
                ×
              </Button>
            </CardBody>
          </Card>
        )}

        {loading && !accounts.length ? (
          <div className="flex justify-center py-8">
            <Spinner label="加载中..." />
          </div>
        ) : accounts.length === 0 ? (
          <Card className="border border-default-200">
            <CardBody className="py-10 text-center text-default-500 text-sm">
              还没有账号 —— 点右上角「+ 添加账号」，填一个网站地址，签到方式会自动检测。
            </CardBody>
          </Card>
        ) : visible.length === 0 ? (
          <Card className="border border-default-200">
            <CardBody className="py-10 text-center text-default-500 text-sm">
              没有匹配「{search.trim()}」的账号 —— 换个关键词，或清空搜索框看全部 {accounts.length} 个。
            </CardBody>
          </Card>
        ) : (
          cardLayout ? (
            <div className="space-y-3" aria-label="账号列表">
              {rendered.map(renderActions)}
            </div>
          ) : (
            <Table
              aria-label="账号列表"
              removeWrapper={false}
              classNames={{ th: 'text-tiny uppercase tracking-wide', td: 'py-3' }}
              selectionMode="multiple"
              selectedKeys={selected}
              onSelectionChange={(keys) =>
                setSelected(keys === 'all' ? selectVisible(visible, true) : new Set(Array.from(keys, String)))
              }
            >
              <TableHeader>
                <TableColumn>名称</TableColumn>
                <TableColumn className="hidden 2xl:table-cell">网站</TableColumn>
                {/* Tablet width cannot hold all seven; these two are the ones the name and site
                    cells already hint at. */}
                <TableColumn className="hidden xl:table-cell">登录方式</TableColumn>
                <TableColumn>状态</TableColumn>
                <TableColumn>余额</TableColumn>
                <TableColumn className="hidden xl:table-cell">最近运行</TableColumn>
                <TableColumn align="end">操作</TableColumn>
              </TableHeader>
              <TableBody>
                {rendered.map((row) => {
                  const { acc, chip, method, note, avatar } = row
                  return (
                    <TableRow key={acc.id} data-account-row={acc.id}>
                      <TableCell className="font-medium">
                        {/* min-w-0: a flex child defaults to min-width:auto, and truncate does nothing without it. */}
                        <div className="flex items-center gap-2 min-w-0">
                          {row.dragHandle}
                          {avatar}
                          <div className="flex min-w-0 flex-col leading-tight">
                            {/* Tooltip wraps the text only: over the whole row it would fight the avatar's popover. */}
                            <Tooltip content={acc.name} showArrow>
                              <span className="truncate max-w-[168px]">{acc.name}</span>
                            </Tooltip>
                            {/* Stands in for the 网站 column until there is room for it, so no
                                width short of 2xl loses information. */}
                            <span className="2xl:hidden truncate max-w-[220px] text-tiny text-default-400">
                              <a
                                href={acc.base_url}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(event) => event.stopPropagation()}
                                className="font-mono text-primary underline underline-offset-2 hover:opacity-80"
                              >
                                {host(acc.base_url)}
                              </a>
                              {' · '}
                              {acc.mechanism === 'visit' ? '打开页面即签到' : '自动检测'}
                              {acc.checkin_after ? ` · ${acc.checkin_after} 起` : ''}
                            </span>
                          </div>
                        </div>
                      </TableCell>
                      <TableCell className="hidden 2xl:table-cell">
                        <div className="flex flex-col leading-tight">
                          <a
                            href={acc.base_url}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(event) => event.stopPropagation()}
                            className="block max-w-[176px] truncate font-mono text-primary underline underline-offset-2 hover:opacity-80"
                          >
                            {host(acc.base_url)}
                          </a>
                          <span className="text-tiny text-default-400">
                            {acc.mechanism === 'visit' ? '打开页面即签到' : '自动检测'}
                            {acc.checkin_after ? ` · ${acc.checkin_after} 起` : ''}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell className="hidden xl:table-cell text-default-500 whitespace-nowrap">
                        <span className="inline-flex items-center gap-1.5">
                          <method.Icon className="shrink-0 text-default-400" />
                          {method.label}
                          {row.passwordMark && (
                            <Tooltip content={row.passwordHint}>
                              <span className="text-success">✓</span>
                            </Tooltip>
                          )}
                        </span>
                      </TableCell>
                      <TableCell>
                        <Tooltip content={note} isDisabled={!note}>
                          <Chip color={chip.color} variant="flat" size="sm">
                            {chip.text}
                          </Chip>
                        </Tooltip>
                      </TableCell>
                      <TableCell className="text-default-600 font-mono tabular-nums">{money(acc.last_quota, acc)}</TableCell>
                      <TableCell className="hidden xl:table-cell text-default-400 text-xs font-mono tabular-nums whitespace-nowrap">
                        {runAt(acc.last_run_at)}
                      </TableCell>
                      <TableCell>{renderActions(row)}</TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          )
        )}
      </div>

      {cardLayout && (
        <p className="mx-auto mt-5 max-w-2xl text-center text-xs leading-5 text-default-500">
          面板运行时每天自动补签，失败后按 15、30、60、120 分钟重试。
        </p>
      )}
      <div className="sr-only" role="status">{orderMessage}</div>
      <AccountForm account={editing} isOpen={isOpen} onClose={onClose} onSaved={afterSaved} />
      <ChatRequestSettingsModal
        account={chatRequestAccount}
        isOpen={chatRequestOpen}
        onClose={onChatRequestClose}
        onSaved={saveChatRequestAccount}
      />
      <BatchAddAccountsModal
        isOpen={batchAddOpen}
        initialBaseUrl={batchAddDefaults.baseUrl}
        initialLoginMethod={batchAddDefaults.loginMethod}
        initialMechanism={batchAddDefaults.mechanism}
        initialCheckinAfter={batchAddDefaults.checkinAfter}
        accounts={accounts}
        onClose={onBatchAddClose}
        onFinished={async () => {
          await refresh()
        }}
      />
      <Modal isOpen={potOpen} onClose={closeLunaPot} size="md" scrollBehavior="inside" isDismissable={!savingPotSettings} isKeyboardDismissDisabled={savingPotSettings}>
        <ModalContent>
          <ModalHeader className="min-w-0 break-all">每日聚宝盆 · {potAccount?.name}</ModalHeader>
          <ModalBody className="gap-3">
            <p className="text-sm text-default-600">账号启用且面板运行时，每天北京时间 12:00 前投入一次。今天尚可参与时，开启即尝试投入。</p>
            {potState && (
              <Checkbox
                isSelected={potState.enabled}
                isDisabled={savingPotSettings || potBusyId !== null}
                onValueChange={(enabled) => void saveLunaPotEnabled(enabled)}
              >
                每日自动投入 1000 免费额度
              </Checkbox>
            )}
            {savingPotSettings && <p role="status" className="text-sm text-primary">正在保存设置…</p>}
            {potBusyId !== null && !potState && <Spinner size="sm" label="正在读取聚宝盆状态" />}
            {potError && <p role="alert" className="break-words text-sm text-danger">{potError}</p>}
            {potState && (
              <>
                {potState.round
                  ? <LunaPotRoundCard title="当期" round={potState.round} />
                  : <p className="text-sm text-default-500">暂无当期记录</p>}
                {potState.previous && potState.previous.day !== potState.round?.day && (
                  <LunaPotRoundCard title="最近记录" round={potState.previous} />
                )}
              </>
            )}
          </ModalBody>
          <ModalFooter className="flex-wrap">
            <Button variant="flat" startContent={<RefreshIcon />}
              isLoading={potBusyId !== null}
              isDisabled={savingPotSettings || potBusyId !== null || !potAccount}
              onPress={() => potAccount && void refreshLunaPot(potAccount.id)}
            >刷新结果</Button>
            <Button color="primary" onPress={closeLunaPot} isDisabled={savingPotSettings}>关闭</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <Modal isOpen={lassoOpen} onClose={closeLunaLasso} size="md" scrollBehavior="inside" isDismissable={!savingLassoSettings} isKeyboardDismissDisabled={savingLassoSettings}>
        <ModalContent>
          <ModalHeader className="min-w-0 break-all">露娜套牛 · {lassoAccount?.name}</ModalHeader>
          <ModalBody className="gap-3">
            <p className="text-sm text-default-600">启用后会立即尝试今天剩余的官网次数，之后由面板按北京时间每天自动执行。每局会在牛经过中线时套绳，再完成点击要求，每天最多 3 次。</p>
            {lassoState && (
              <Checkbox
                isSelected={lassoState.enabled}
                isDisabled={savingLassoSettings || lassoBusyId !== null}
                onValueChange={(enabled) => void saveLunaLassoEnabled(enabled)}
              >
                每日自动套牛
              </Checkbox>
            )}
            {savingLassoSettings && <p role="status" className="text-sm text-primary">正在保存设置并执行套牛…</p>}
            {lassoBusyId !== null && !lassoState && <Spinner size="sm" label="正在读取套牛状态" />}
            {lassoError && <p role="alert" className="break-words text-sm text-danger">{lassoError}</p>}
            {lassoState?.status && (
              <Card className="border border-default-200 bg-default-50/40" shadow="none">
                <CardBody className="gap-2 p-3">
                  <dl className="grid gap-2 text-sm sm:grid-cols-2">
                    <div className="flex flex-wrap gap-x-1">
                      <dt className="text-default-500">今日剩余</dt>
                      <dd>{lassoState.status.remaining} 次</dd>
                    </div>
                    <div className="flex flex-wrap gap-x-1">
                      <dt className="text-default-500">套中概率</dt>
                      <dd>{lassoState.status.success_probability}%</dd>
                    </div>
                    <div className="flex flex-wrap gap-x-1">
                      <dt className="text-default-500">套中奖励</dt>
                      <dd>+{lassoState.status.reward} 免费额度</dd>
                    </div>
                    <div className="flex flex-wrap gap-x-1">
                      <dt className="text-default-500">单局要求</dt>
                      <dd>{lassoState.status.required_taps} 次点击</dd>
                    </div>
                  </dl>
                </CardBody>
              </Card>
            )}
            {lassoState && <LunaLassoAutoCard state={lassoState} />}
          </ModalBody>
          <ModalFooter className="flex-wrap">
            {canRetryLunaLasso(lassoState) && (
              <Button color="warning" isDisabled={savingLassoSettings || lassoBusyId !== null}
                onPress={() => void saveLunaLassoEnabled(true, true)}
              >重试今天的套牛</Button>
            )}
            <Button variant="flat" startContent={<RefreshIcon />}
              isLoading={lassoBusyId !== null}
              isDisabled={savingLassoSettings || lassoBusyId !== null || !lassoAccount}
              onPress={() => lassoAccount && void refreshLunaLasso(lassoAccount.id)}
            >刷新状态</Button>
            <Button color="primary" onPress={closeLunaLasso} isDisabled={savingLassoSettings}>关闭</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <Modal isOpen={cardOpen} onClose={onCardClose} size="lg" scrollBehavior="inside">
        <ModalContent>
          {(close) => (
            <>
              <ModalHeader className="flex flex-col gap-1">
                {cardMode === 'settings' ? `露娜留言设置 · ${cardAccount?.name ?? ''}` : `露娜幸运卡牌 · ${cardAccount?.name ?? ''}`}
              </ModalHeader>
              <ModalBody>
                {cardMode === 'settings' ? (
                  <>
                    <p className="text-sm text-default-500">
                      面板运行且账号启用时，会按账号的签到时间自动检查并抽取官网开放的次数。每次抽卡会消耗官网显示的免费额度。
                    </p>
                    <Checkbox isSelected={autoDrawEnabled} onValueChange={setAutoDrawEnabled}>
                      自动定时抽取幸运卡牌
                    </Checkbox>
                    <p className="text-xs text-default-500">
                      使用时区 {Intl.DateTimeFormat().resolvedOptions().timeZone || cardTimezone}。关闭后仍可手动点击账号行的「幸运卡牌」。
                    </p>
                    <Checkbox isSelected={forumEnabled} onValueChange={setForumEnabled}>
                      自动留言领取额外机会
                    </Checkbox>
                    {forumEnabled && (
                      <>
                        <p className="text-xs text-warning-700">
                          每次自动或手动抽取时，若官网显示今天尚未留言，面板会公开发布下方内容。多个账号共用 IP 时，发帖至少间隔 1 分钟。
                        </p>
                        <Input
                          label="论坛标题"
                          value={forumTitle}
                          onValueChange={setForumTitle}
                          maxLength={150}
                          isRequired
                          classNames={FIELD}
                        />
                        <Textarea
                          label="论坛正文"
                          value={forumContent}
                          onValueChange={setForumContent}
                          maxLength={20000}
                          minRows={3}
                          isRequired
                          classNames={FIELD}
                        />
                        <a
                          href="https://freeapi.site/community"
                          target="_blank"
                          rel="noreferrer"
                          className="text-sm text-primary underline underline-offset-2"
                        >
                          打开露娜官方论坛
                        </a>
                      </>
                    )}
                    {!forumEnabled && (
                      <p className="text-xs text-default-500">关闭后只签到并抽取官网当前已开放的次数，不会自动发布论坛留言。</p>
                    )}
                    {cardAccount && <LuckyCardResults account={cardAccount} />}
                  </>
                ) : (
                  <>
                    <p className="text-sm text-default-500">
                      面板会先检查签到，再抽取官网当前开放的次数。每抽消耗官网显示的免费额度，不会自动产生 API 使用量。
                    </p>
                    {cardBusyIds.has(cardAccount?.id ?? -1) && (
                      <p className="text-sm text-primary">正在处理签到、留言和抽卡，请稍候。论坛发帖可能按 IP 等待间隔。</p>
                    )}
                    {cardAccount && <LuckyCardResults account={cardAccount} />}
                    {cardAccount && (
                      <p className="text-xs text-default-500">
                        定时抽卡{cardAccount.lucky_auto_draw_enabled ? '已启用' : '未启用'} · 自动留言{cardAccount.lucky_forum_enabled ? '已启用' : '未启用'} · 可通过「留言设置」修改
                      </p>
                    )}
                  </>
                )}
              </ModalBody>
              <ModalFooter>
                {cardMode === 'settings' ? (
                  <>
                    <Button variant="light" onPress={close}>取消</Button>
                    <Button
                      color="primary"
                      isLoading={savingCardSettings}
                      isDisabled={
                        !cardAccount || savingCardSettings || cardBusyIds.has(cardAccount?.id ?? -1) ||
                        (forumEnabled && (!forumTitle.trim() || !forumContent.trim()))
                      }
                      onPress={() => void saveLuckyCardSettings()}
                    >
                      保存设置
                    </Button>
                  </>
                ) : (
                  <>
                    <Button
                      variant="light"
                      isDisabled={!cardAccount || cardBusyIds.has(cardAccount?.id ?? -1)}
                      onPress={() => cardAccount && openLuckySettings(cardAccount)}
                    >
                      留言设置
                    </Button>
                    <Button color="primary" onPress={close}>关闭</Button>
                  </>
                )}
              </ModalFooter>
            </>
          )}
        </ModalContent>
      </Modal>
      <IdpCookiesModal
        account={injecting}
        isOpen={injectOpen}
        onClose={onInjectClose}
        onInjected={(acc, result) => void afterInjected(acc, result)}
      />
      <DeleteAccountModal
        accounts={deletingAccounts}
        isOpen={deleteOpen}
        onClose={onDeleteClose}
        isLoading={deletingSelected}
        onConfirm={remove}
      />
      <ProfileCleanupModal
        isOpen={cleanupOpen}
        onClose={onCleanupClose}
        onDeleted={(removed) =>
          toast(removed ? `已清理 ${removed} 个浏览器 profile` : '没有删掉任何 profile', removed > 0)
        }
      />
      <PromoCard />
    </div>
  )
}
