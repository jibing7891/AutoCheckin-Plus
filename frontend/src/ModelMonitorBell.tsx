import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Chip, Input, Modal, ModalBody, ModalContent, ModalFooter, ModalHeader, Tooltip, useDisclosure } from '@heroui/react'
import { api, type Account, type ModelSnapshot } from './api'
import { checkSummary, newChanges, searchCatalog, searchChanges, sourceNames } from './modelDisplay'
import { ModelsIcon, RefreshIcon, SearchIcon } from './icons'
import { siteLabel } from './announcementStatuses'
import { FIELD } from './AccountForm'

interface Props {
  accounts: Account[]
  notifyNew: (message: string) => void
}

const EMPTY: ModelSnapshot = { sources: [], items: [], unread_count: 0, interval_minutes: null }

function time(value: string | null) {
  if (!value) return '尚未检查'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN')
}

const statuses = {
  pending: ['待检查', 'default'], success: ['正常', 'success'], error: ['检查失败', 'danger'],
  unsupported: ['暂不支持', 'warning'], disabled: ['已停用', 'default'], needs_key: ['需配置 Key', 'warning'],
} as const

function ModelNames({ names, kind }: { names: string[]; kind?: 'added' | 'removed' }) {
  if (!names.length) return null
  const style = kind === 'added' ? 'bg-success-50 text-success-700 dark:text-success-500'
    : kind === 'removed' ? 'bg-danger-50 text-danger-700 dark:text-danger-500' : 'bg-default-100 text-default-700'
  return (
    <div className="mt-2 flex flex-wrap items-baseline gap-1.5">
      {kind && <strong className="text-xs">{kind === 'added' ? '新增' : '移除'} {names.length}</strong>}
      {names.map((name) => (
        <code key={name} className={`max-w-full select-all break-all rounded-md px-2 py-1 text-xs ${style}`}>{name}</code>
      ))}
    </div>
  )
}

export default function ModelMonitorBell({ accounts, notifyNew }: Props) {
  const [snapshot, setSnapshot] = useState<ModelSnapshot>(EMPTY)
  const [loading, setLoading] = useState(false)
  const [checking, setChecking] = useState<string | null>(null)
  const [history, setHistory] = useState(false)
  const [search, setSearch] = useState('')
  const [keySite, setKeySite] = useState<string | null>(null)
  const [keyValue, setKeyValue] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [offline, setOffline] = useState(false)
  const latestId = useRef<number | null>(null)
  const notifyRef = useRef(notifyNew)
  notifyRef.current = notifyNew
  const refreshGeneration = useRef(0)
  const { isOpen, onOpen, onClose } = useDisclosure()
  const accountsKey = accounts.map((a) => [a.id, a.name, a.enabled, a.base_url, a.has_chat_request_api_key].join('|')).sort().join('\n')
  const busy = checking !== null

  const refresh = useCallback(async () => {
    const generation = ++refreshGeneration.current
    setLoading(true)
    try {
      const latest = await api.modelMonitor()
      if (generation !== refreshGeneration.current) return
      const added = newChanges(latest.items, latestId.current)
      if (added.length) {
        const first = added[0]
        const label = first.source_type === 'channel_monitor' ? '监测样本' : '模型目录'
        notifyRef.current(added.length > 1 ? `检测到 ${added.length} 条模型或样本变更`
          : `${siteLabel(first.base_url)} ${label}变更，新增 ${first.added.length} 个，移除 ${first.removed.length} 个`)
      }
      latestId.current = Math.max(latestId.current ?? 0, latest.items[0]?.id ?? 0)
      setSnapshot(latest)
      setOffline(false)
    } catch {
      if (generation === refreshGeneration.current) setOffline(true)
    } finally {
      if (generation === refreshGeneration.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    setMessage(null)
    void refresh()
    return () => { refreshGeneration.current++ }
  }, [accountsKey, refresh])

  useEffect(() => {
    const visible = () => {
      if (document.visibilityState === 'visible') void refresh()
    }
    const timer = window.setInterval(visible, 30_000)
    document.addEventListener('visibilitychange', visible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [refresh])

  function editKey(url: string | null) {
    setKeyValue('')
    setKeySite(url)
  }

  async function checkNow(baseUrl?: string, key?: string | null) {
    if (busy) return
    setChecking(baseUrl ?? 'all')
    setMessage(null)
    try {
      if (baseUrl && key !== undefined) {
        await api.setModelKey(baseUrl, key)
        editKey(null)
      }
      const result = await api.checkModels(baseUrl)
      setMessage((key === null ? '已恢复自动识别。' : key ? '已保存监测 Key。' : '') + checkSummary(result))
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error))
    } finally {
      await refresh()
      setChecking(null)
    }
  }

  async function markRead(id?: number) {
    try {
      if (id === undefined) await api.markAllModelsRead()
      else await api.markModelRead(id)
      await refresh()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error))
    }
  }

  const catalog = searchCatalog(snapshot.sources, search)
  const changes = searchChanges(snapshot.items, search)
  const active = snapshot.sources.filter((s) => s.status !== 'disabled')
  const successful = active.filter((s) => s.status === 'success')
  const samples = successful.filter((s) => s.source_type === 'channel_monitor').length

  return (
    <>
      <Tooltip content={snapshot.unread_count ? snapshot.unread_count + ' 条模型目录变更' : '可用模型监测'}>
        <Button
          color={snapshot.unread_count ? 'warning' : 'default'}
          variant="flat"
          className="shrink-0"
          onPress={() => {
            setHistory(snapshot.unread_count > 0)
            setMessage(null)
            setSearch('')
            onOpen()
            void refresh()
          }}
          aria-label={'可用模型监测，' + snapshot.unread_count + ' 条未读变更'}
        >
          <ModelsIcon />
          <span>模型</span>
          {snapshot.unread_count > 0 && <Chip size="sm" color="danger" variant="solid" className="h-5 min-w-5 px-1">{snapshot.unread_count > 99 ? '99+' : snapshot.unread_count}</Chip>}
        </Button>
      </Tooltip>

      <Modal isOpen={isOpen} onClose={() => { editKey(null); onClose() }} size="3xl" scrollBehavior="inside">
        <ModalContent className="max-h-[90dvh]">
          <ModalHeader className="flex flex-col gap-3 px-4 pb-0 sm:px-6">
            <div className="flex items-center justify-between gap-2 pr-7">
              <div className="flex items-center gap-2">
                <ModelsIcon className="text-primary" />
                <span>模型监测</span>
              </div>
              <Button size="sm" variant="flat" color="primary" isLoading={checking === 'all'}
                isDisabled={busy || !active.length} startContent={!busy && <RefreshIcon />} onPress={() => void checkNow()}>
                立即检查
              </Button>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1 rounded-large bg-default-100 p-1">
                <Button size="sm" aria-pressed={!history} variant="light" className={!history ? 'bg-content1 shadow-small' : ''}
                  onPress={() => setHistory(false)}>站点模型 {snapshot.sources.length}</Button>
                <Button size="sm" aria-pressed={history} variant="light" className={history ? 'bg-content1 shadow-small' : ''}
                  onPress={() => { editKey(null); setHistory(true) }}>
                  变更记录
                  {!!snapshot.unread_count && <span className="font-semibold text-danger">{snapshot.unread_count}</span>}
                </Button>
              </div>
              <Input value={search} onValueChange={(v) => { editKey(null); setSearch(v) }} isClearable onClear={() => setSearch('')}
                placeholder="搜索站点或模型" aria-label="搜索站点或模型" startContent={<SearchIcon className="text-default-500" />}
                className="min-w-44 flex-1 sm:max-w-64" classNames={FIELD} />
            </div>
            <div className="flex flex-wrap justify-between gap-1 text-xs font-normal text-default-500">
              <span>{history ? '保留最近 100 条及全部未读记录'
                : `已获取 ${successful.length - samples} 个站点目录 · ${samples} 个仅有样本 · ${active.length - successful.length} 个待处理`}</span>
              <span>{snapshot.interval_minutes ? `每 ${snapshot.interval_minutes} 分钟自动检查` : '自动检查已关闭'}</span>
            </div>
            {offline && <p role="alert" className="text-xs text-danger">面板连接失败，当前显示的数据可能已过期。</p>}
            {message && <p role="status" className="text-xs font-normal text-primary">{message}</p>}
          </ModalHeader>
          <ModalBody key={history ? 'history' : 'sites'} className="mt-3 min-h-32 gap-0 border-y border-default-200 px-4 py-0 sm:px-6">
            {history ? (
              <div className="divide-y divide-default-200">
                {!changes.length && (
                  <p className="py-10 text-center text-sm text-default-500">
                    {search.trim() ? '未找到匹配的变更' : '暂无变更。首次读取成功后，模型增减会显示在这里。'}
                  </p>
                )}
                {changes.map((change) => (
                  <article key={change.id} className="py-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          {!change.is_read && <span className="h-2 w-2 shrink-0 rounded-full bg-primary" aria-label="未读" />}
                          <strong className="break-all text-sm">{siteLabel(change.base_url)}</strong>
                        </div>
                        <p className="mt-1 text-xs text-default-500">{sourceNames[change.source_type]} · {time(change.detected_at)}</p>
                      </div>
                      {!change.is_read && (
                        <Button size="sm" color="primary" variant="light" onPress={() => void markRead(change.id)}>标为已读</Button>
                      )}
                    </div>
                    <ModelNames names={change.added} kind="added" />
                    <ModelNames names={change.removed} kind="removed" />
                  </article>
                ))}
              </div>
            ) : (
              <div className="divide-y divide-default-200">
                {!catalog.length && (
                  <p className="py-10 text-center text-sm text-default-500">
                    {loading ? '正在读取模型目录…' : search.trim() ? '未找到匹配的站点或模型' : '添加站点账号后，即可查看模型目录。'}
                  </p>
                )}
                {catalog.map(({ source, matches, expand }) => {
                  const url = source.base_url
                  const [label, color] = statuses[source.status]
                  const sample = source.source_type === 'channel_monitor'
                  const disabled = source.status === 'disabled'
                  const stale = source.status !== 'success' && !!source.last_success_at
                  return (
                    <section key={url} className="py-3">
                      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <strong className="break-all text-sm">{siteLabel(url)}</strong>
                            <Chip size="sm" color={color} variant="flat">{label}</Chip>
                          </div>
                          <p className="mt-1 break-all text-xs text-default-500">
                            {sourceNames[source.source_type] || '自动识别'}{source.account_name && ' · ' + source.account_name}
                            {' · '}{time(source.last_checked_at)}
                          </p>
                        </div>
                        <div className="flex items-center gap-1">
                          {(!disabled || source.has_custom_key) && (
                            <Button size="sm" variant="light" color={source.status === 'needs_key' ? 'primary' : 'default'}
                              isDisabled={busy} onPress={() => editKey(keySite === url ? null : url)}>
                              {source.has_custom_key ? '管理 Key' : '配置 Key'}
                            </Button>
                          )}
                          {!disabled && (
                            <Button size="sm" variant="flat" isLoading={checking === url} isDisabled={busy}
                              aria-label={`检查 ${siteLabel(url)}`} onPress={() => void checkNow(url)}>检查</Button>
                          )}
                        </div>
                      </div>
                      {source.last_error && (
                        <p className={`mt-2 text-xs ${source.status === 'error' ? 'text-danger' : 'text-default-500'}`}>{source.last_error}</p>
                      )}
                      {sample && source.models.length > 0 && (
                        <p className="mt-2 text-xs text-warning-700 dark:text-warning">仅含站点健康检查样本。配置模型 Key 可查看对应密钥的目录。</p>
                      )}
                      {matches.length > 0 && (
                        <details key={expand ? 'matches' : 'all'} open={expand || undefined} className="mt-2">
                          <summary className="w-fit cursor-pointer select-none text-xs font-medium text-primary">
                            {expand ? `匹配 ${matches.length} / ` : ''}{source.models.length} 个{sample ? '样本' : '模型'}
                            {stale && `（上次成功于 ${time(source.last_success_at)}）`}
                          </summary>
                          <ModelNames names={matches} />
                        </details>
                      )}
                      {keySite === url && (
                        <div className="mt-3 space-y-2 rounded-medium bg-default-50 p-3">
                          <p className="break-all text-xs leading-5 text-default-600">
                            仅用于读取 {siteLabel(url)} 的模型列表。监测 Key 保存在本机，更换后重新开始比较，不影响自动请求。
                          </p>
                          <Input type="password" autoComplete="new-password" label="模型 API Key" placeholder="请使用本站的模型密钥"
                            classNames={FIELD} value={keyValue} onValueChange={setKeyValue} isDisabled={busy || disabled} />
                          <div className="flex flex-wrap justify-end gap-1">
                            {source.has_custom_key && (
                              <Button size="sm" color="danger" variant="light" isDisabled={busy}
                                onPress={() => void checkNow(url, null)}>清除并恢复自动识别</Button>
                            )}
                            <Button size="sm" variant="light" onPress={() => editKey(null)}>取消</Button>
                            <Button size="sm" color="primary" isDisabled={busy || disabled || !keyValue.trim()}
                              onPress={() => void checkNow(url, keyValue.trim())}>保存并检查</Button>
                          </div>
                        </div>
                      )}
                    </section>
                  )
                })}
              </div>
            )}
          </ModalBody>
          <ModalFooter className="flex flex-wrap items-center gap-2 px-4 sm:px-6">
            <p className="mr-auto min-w-32 flex-1 text-xs leading-5 text-default-500">
              {history ? '同一来源首次成功读取时不提醒。' : '只读取目录，不发送对话。实际调用取决于分组和权限。'}
            </p>
            {history && <Button size="sm" color="primary" variant="flat" isDisabled={!snapshot.unread_count}
              onPress={() => void markRead()}>全部标为已读</Button>}
            <Button size="sm" variant="flat" onPress={() => { editKey(null); onClose() }}>关闭</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </>
  )
}
