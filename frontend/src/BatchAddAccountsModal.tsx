import { useEffect, useMemo, useState } from 'react'
import type { KeyboardEvent } from 'react'
import {
  Button,
  Checkbox,
  Input,
  Modal,
  ModalBody,
  ModalContent,
  ModalFooter,
  ModalHeader,
  Select,
  SelectItem,
  Textarea,
} from '@heroui/react'
import { api, type Account, type LoginMethod, type Mechanism } from './api'
import { FIELD } from './AccountForm'
import { insertTabAtSelection, normalizeBatchBaseUrl, parseBatchAccounts } from './batchAccounts'
import { isHiyoGitHub, isStellaisle } from './checkinDisplay'
import { EyeIcon, EyeOffIcon } from './icons'
import './BatchAddAccountsModal.css'

interface BatchAddAccountsModalProps {
  isOpen: boolean
  initialBaseUrl: string
  initialLoginMethod: LoginMethod
  initialMechanism: Mechanism
  initialCheckinAfter: string
  accounts: Account[]
  onClose: () => void
  onFinished: () => Promise<void>
}

type RowResult = {
  status: 'saved' | 'skipped' | 'failed'
  message: string
}

const METHOD_LABELS: Record<LoginMethod, string> = {
  password: '账号密码',
  access_token: '访问令牌',
  session: '会话 Cookie / 刷新令牌',
  linuxdo: 'LinuxDO 授权登录',
  github: 'GitHub 授权登录',
}

const MECHANISM_LABELS: Record<Mechanism, string> = {
  auto: '自动检测',
  visit: '登录后打开页面即签到',
}

function formatHint(method: LoginMethod, sharedPassword: boolean, appendUsernameSuffix: boolean): string {
	if (method === 'password' && sharedPassword) {
		if (appendUsernameSuffix) {
			return '用户名/邮箱（单列，名称由前缀和用户名的前三位生成）；或 名称后缀 → 用户名/邮箱（两列，共用密码）；也可用 名称 → 用户名/邮箱 → 单独密码（三列）'
		}
		return '名称后缀 → 用户名/邮箱（两列，共用密码）；或 用户名/邮箱（单列，名称和用户名相同）；也可用 名称 → 用户名/邮箱 → 单独密码（三列）'
	}
  if (method === 'password') return '账号 → 密码（两列，账号同时用作显示名称和登录用户名）；或 名称 → 用户名/邮箱 → 密码（三列，从 Excel 复制）'
  if (method === 'access_token') return '名称 → Access Token → Refresh Token（可选）'
  if (method === 'session') return '名称 → Session / Refresh Token'
  return '名称'
}

function resultLabel(result: RowResult): string {
  if (result.status === 'saved') return '已添加'
  if (result.status === 'skipped') return '已跳过'
  return '失败'
}

export default function BatchAddAccountsModal({
  isOpen,
  initialBaseUrl,
  initialLoginMethod,
  initialMechanism,
  initialCheckinAfter,
  accounts,
  onClose,
  onFinished,
}: BatchAddAccountsModalProps) {
  const [baseUrl, setBaseUrl] = useState('')
  const [selectedMethod, setMethod] = useState<LoginMethod>('password')
  const [selectedMechanism, setMechanism] = useState<Mechanism>('auto')
  const normalizedUrl = normalizeBatchBaseUrl(baseUrl) ?? ''
  const stellaisle = isStellaisle(normalizedUrl)
  const method = stellaisle ? 'password' : selectedMethod
  const hiyoGitHub = isHiyoGitHub(normalizedUrl, method)
  const mechanism = stellaisle || hiyoGitHub ? 'auto' : selectedMechanism
  const [checkinAfter, setCheckinAfter] = useState('')
  const [namePrefix, setNamePrefix] = useState('')
  const [appendUsernameSuffix, setAppendUsernameSuffix] = useState(true)
  const [sharedPassword, setSharedPassword] = useState('')
  const [showSharedPassword, setShowSharedPassword] = useState(true)
  const [pasted, setPasted] = useState('')
  const [showCredentials, setShowCredentials] = useState(true)
  const [results, setResults] = useState<Map<string, RowResult>>(new Map())
  const [processing, setProcessing] = useState(false)
  const [progress, setProgress] = useState({ completed: 0, total: 0 })

  useEffect(() => {
    if (!isOpen) return
    setBaseUrl(initialBaseUrl)
    setMethod(initialLoginMethod)
    setMechanism(initialMechanism)
    setCheckinAfter(initialCheckinAfter)
    setNamePrefix('')
    setAppendUsernameSuffix(true)
    setSharedPassword('')
    setShowSharedPassword(true)
    setPasted('')
    setShowCredentials(true)
    setResults(new Map())
    setProgress({ completed: 0, total: 0 })
  }, [isOpen, initialBaseUrl, initialLoginMethod, initialMechanism, initialCheckinAfter])

  const scheduleErrors: string[] = []
  if (checkinAfter && !/^([01]?\d|2[0-3]):[0-5]\d$/.test(checkinAfter.trim())) {
    scheduleErrors.push('每日开放时间请使用 HH:MM 格式，例如 12:00')
  }
  if (mechanism === 'visit' && !checkinAfter.trim()) {
    scheduleErrors.push('此签到方式需要填写每日开放时间')
  }

  const parsed = useMemo(
    () => parseBatchAccounts(pasted, baseUrl, method, { namePrefix, sharedPassword, appendUsernameSuffix }),
    [pasted, baseUrl, method, namePrefix, sharedPassword, appendUsernameSuffix],
  )
  const pending = parsed.rows.filter((row) => {
    const result = results.get(row.key)
    return !result || result.status === 'failed'
  })
  const shouldShowValidation = Boolean(pasted.trim() || mechanism === 'visit' || checkinAfter.trim())
  const validationErrors = shouldShowValidation ? [...parsed.errors, ...scheduleErrors] : []
  const complete = parsed.rows.length > 0 && validationErrors.length === 0 && pending.length === 0

  function close() {
    if (!processing) onClose()
  }

  function handleAccountListKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== 'Tab' || event.shiftKey) return

    const textarea = event.currentTarget as unknown as HTMLTextAreaElement
    const start = textarea.selectionStart
    const end = textarea.selectionEnd
    event.preventDefault()
    const inserted = insertTabAtSelection(pasted, start, end)
    setPasted(inserted.value)
    window.requestAnimationFrame(() => textarea.setSelectionRange(inserted.caret, inserted.caret))
  }

  async function addAccounts() {
    if (processing) return
    const errors = [...parsed.errors, ...scheduleErrors]
    if (errors.length > 0) return

    const todo = pending
    if (todo.length === 0) return

    setProcessing(true)
    setProgress({ completed: 0, total: todo.length })
    const nextResults = new Map(results)
    let completed = 0

    try {
      for (const row of todo) {
        const existing = accounts.find((account) =>
          account.name === row.input.name && normalizeBatchBaseUrl(account.base_url) === row.input.base_url,
        )
        if (existing) {
          nextResults.set(row.key, {
            status: 'skipped',
            message: '同一网站下已有同名账号',
          })
        } else {
          try {
            const saved = await api.createAccount({
              ...row.input,
              mechanism,
              checkin_after: checkinAfter.trim() || undefined,
            })
            const warning = saved.credential?.ok === false ? saved.credential.warning : null
            nextResults.set(row.key, {
              status: 'saved',
              message: warning ? `账号已添加，凭据校验提示：${warning}` : '账号已添加',
            })
          } catch (error) {
            let wasSaved = false
            try {
              const latest = await api.listAccounts()
              wasSaved = latest.some((account) =>
                account.name === row.input.name && account.base_url === row.input.base_url,
              )
            } catch {
              // Preserve the creation error if the account list cannot be read either.
            }
            nextResults.set(row.key, wasSaved
              ? { status: 'saved', message: '请求未确认，但账号列表中已找到此账号' }
              : {
                  status: 'failed',
                  message: error instanceof Error ? error.message : String(error),
                })
          }
        }

        completed += 1
        setProgress({ completed, total: todo.length })
        setResults(new Map(nextResults))
      }
    } finally {
      setProcessing(false)
      await onFinished()
    }
  }

  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      size="2xl"
      scrollBehavior="inside"
      isDismissable={!processing}
      isKeyboardDismissDisabled={processing}
    >
      <ModalContent className="max-h-[88vh]">
        <ModalHeader className="pb-2">批量添加同站账号</ModalHeader>
        <ModalBody className="gap-4 overflow-y-auto py-2">
          <p className="text-sm text-default-500">
            {hiyoGitHub
              ? 'Hiyo Free 的 GitHub 账号共用网站地址和开放时间。各账号分别授权，无需在面板中填写密码。'
              : '网站地址、登录方式、签到机制和开放时间对本批账号共用。可设置名称前缀和共用密码，再逐行填写各账号不同的部分。'}
          </p>
          <Input
            label="网站地址"
            labelPlacement="outside"
            value={baseUrl}
            onValueChange={(value) => {
              setBaseUrl(value)
            }}
            placeholder="https://example.com"
            classNames={{ ...FIELD, input: 'font-mono text-sm' }}
          />
          {stellaisle ? (
            <p className="text-sm text-default-500">
              飓星 API 使用账号密码。批量添加默认关闭自动恢复登录。添加后可在「编辑」中为每个账号单独授权，或单独点击「签到」手动登录。
            </p>
          ) : <Select
            label="登录方式（本批共用）"
            labelPlacement="outside"
            selectedKeys={[method]}
            onChange={(event) => {
              if (event.target.value) {
                setMethod(event.target.value as LoginMethod)
              }
            }}
            classNames={{ trigger: FIELD.inputWrapper }}
          >
            {(Object.keys(METHOD_LABELS) as LoginMethod[]).map((loginMethod) => (
              <SelectItem key={loginMethod}>{METHOD_LABELS[loginMethod]}</SelectItem>
            ))}
          </Select>}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-2">
              <Input
                label="账号名称前缀（可选）"
                labelPlacement="outside"
                value={namePrefix}
                onValueChange={setNamePrefix}
                placeholder="例如 AI福利站"
                description="每行可只填变化的后缀；完整名称不会重复添加前缀。"
                classNames={FIELD}
              />
              {method === 'password' && (
                <Checkbox
                  size="sm"
                  isSelected={appendUsernameSuffix}
                  onValueChange={setAppendUsernameSuffix}
                >
                  显示名称追加登录用户名的前三位
                </Checkbox>
              )}
            </div>
            {method === 'password' && (
              <Input
                label="本批共用密码（可选）"
                labelPlacement="outside"
                type={showSharedPassword ? 'text' : 'password'}
                value={sharedPassword}
                onValueChange={setSharedPassword}
                placeholder="留空时按每行填写密码"
                description="设置后可省略每行密码；三列格式仍可单独覆盖。"
                endContent={(
                  <Button
                    isIconOnly
                    size="sm"
                    variant="light"
                    aria-label={showSharedPassword ? '隐藏共用密码' : '显示共用密码'}
                    aria-pressed={showSharedPassword}
                    onPress={() => setShowSharedPassword((visible) => !visible)}
                  >
                    {showSharedPassword ? <EyeOffIcon /> : <EyeIcon />}
                  </Button>
                )}
                classNames={{ ...FIELD, input: 'font-mono text-sm' }}
              />
            )}
          </div>
          {!stellaisle && !hiyoGitHub && <Select
            label="签到方式（本批共用）"
            labelPlacement="outside"
            selectedKeys={[mechanism]}
            onChange={(event) => {
              if (event.target.value) {
                setMechanism(event.target.value as Mechanism)
              }
            }}
            classNames={{ trigger: FIELD.inputWrapper }}
          >
            {(Object.keys(MECHANISM_LABELS) as Mechanism[]).map((item) => (
              <SelectItem key={item}>{MECHANISM_LABELS[item]}</SelectItem>
            ))}
          </Select>}
          <Input
            label={mechanism === 'visit' ? '每日开放时间' : '每日开放时间（可选）'}
            labelPlacement="outside"
            value={checkinAfter}
            onValueChange={(value) => {
              setCheckinAfter(value)
            }}
            placeholder="12:00"
            description="对本批账号共用；留空按 00:00 处理"
            classNames={FIELD}
          />
          <div className="space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm font-medium">账号列表（Tab 分隔，不要粘贴表头）</p>
              <Button
                isIconOnly
                size="sm"
                variant="light"
                aria-label={showCredentials ? '隐藏粘贴内容' : '显示粘贴内容'}
                aria-pressed={showCredentials}
                title={showCredentials ? '隐藏粘贴内容' : '显示粘贴内容'}
                onPress={() => setShowCredentials((shown) => !shown)}
              >
                {showCredentials ? <EyeOffIcon /> : <EyeIcon />}
              </Button>
            </div>
            <p className="break-words text-xs text-default-500">
              每行格式：{formatHint(method, method === 'password' && sharedPassword.trim().length > 0, appendUsernameSuffix)}。在此输入框按 Tab 始终插入列分隔符；按 Enter 开始下一行。离开输入框请按 Shift+Tab。
            </p>
            {(method === 'access_token' || method === 'github' || method === 'linuxdo') && (
              <p className="break-words text-xs text-default-500">
                {method === 'access_token'
                  ? '访问令牌行可省略刷新令牌。'
                  : hiyoGitHub ? '每行只填名称。添加后逐个点「签到」并在窗口中完成 GitHub 授权，定时签到会沿用登录状态。'
                  : '每行只填名称，添加后分别完成浏览器登录。'}
              </p>
            )}
            <p className="break-words text-xs text-default-500">
              不会覆盖同网站下已有的同名账号。添加成功的行会保留结果，重试时只提交失败项。
            </p>
          </div>
          <Textarea
            aria-label="批量账号列表"
            value={pasted}
            onValueChange={(value) => {
              setPasted(value)
            }}
            onKeyDown={handleAccountListKeyDown}
            minRows={6}
            maxRows={12}
            placeholder="每行一个账号，列之间按 Tab 键分隔"
            classNames={{
              ...FIELD,
              input: `font-mono text-xs ${showCredentials ? '' : 'batch-secret-input'}`,
            }}
          />
          {validationErrors.length > 0 && (
            <ul role="alert" className="list-disc space-y-1 pl-5 text-sm text-danger">
              {validationErrors.map((error) => <li key={error}>{error}</li>)}
            </ul>
          )}
          {parsed.rows.length > 0 && (
            <div className="rounded-medium border border-default-200 p-3">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-sm">
                <span>{parsed.rows.length} 个账号</span>
                <span className="text-default-500">
                  {processing ? `正在处理 ${progress.completed}/${progress.total}` : `${pending.length} 个待添加或重试`}
                </span>
              </div>
              <ul className="max-h-40 space-y-2 overflow-y-auto text-xs">
                {parsed.rows.map((row) => {
                  const result = results.get(row.key)
                  return (
                    <li key={row.key} className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
                      <span className="shrink-0 font-medium">第 {row.lineNumber} 行 · {row.input.name}</span>
                      <span className={result?.status === 'failed' ? 'break-words text-danger' : 'break-words text-default-500'}>
                        {result ? `${resultLabel(result)}：${result.message}` : '待添加'}
                      </span>
                    </li>
                  )
                })}
              </ul>
            </div>
          )}
        </ModalBody>
        <ModalFooter className="flex-wrap justify-between border-t border-default-200">
          <Button variant="flat" onPress={close} isDisabled={processing}>
            {complete ? '完成' : '取消'}
          </Button>
          <Button
            color="primary"
            isLoading={processing}
            isDisabled={processing || parsed.rows.length === 0 || pending.length === 0}
            onPress={() => void addAccounts()}
          >
            {processing
              ? `正在添加 ${progress.completed}/${progress.total}`
              : complete ? '已全部处理'
                : results.size > 0 ? `添加或重试 ${pending.length} 个账号` : `添加 ${parsed.rows.length} 个账号`}
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}
