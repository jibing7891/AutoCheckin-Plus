import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Button, Chip, Modal, ModalBody, ModalContent, ModalFooter, ModalHeader, Tooltip, useDisclosure } from '@heroui/react'
import { api, type AnnouncementSnapshot } from './api'
import { siteLabel, siteSignature, siteStatuses } from './announcementStatuses'
import { BellIcon, RefreshIcon } from './icons'

interface AnnouncementBellProps {
  notifyNew: (count: number) => void
  sites: string[]
}

function formatTime(value: string | null): string {
  if (!value) return '时间未知'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function sourceLabel(status: string): string {
  if (status === 'success') return '正常'
  if (status === 'error') return '检测失败'
  return '暂无兼容公告接口'
}

export default function AnnouncementBell({ notifyNew, sites }: AnnouncementBellProps) {
  const [snapshot, setSnapshot] = useState<AnnouncementSnapshot>({ items: [], unread_count: 0, sources: [] })
  const [loading, setLoading] = useState(false)
  const [checking, setChecking] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const knownUnreadIds = useRef<Set<number> | null>(null)
  const notifyRef = useRef(notifyNew)
  const refreshPromise = useRef<Promise<AnnouncementSnapshot | undefined> | null>(null)
  const refreshGeneration = useRef(0)
  const { isOpen, onOpen, onClose } = useDisclosure()
  const sitesKey = siteSignature(sites)
  notifyRef.current = notifyNew

  const refresh = useCallback(async (force = false) => {
    if (!force && refreshPromise.current) return refreshPromise.current
    const generation = ++refreshGeneration.current
    setLoading(true)
    const pending = (async () => {
      try {
        const latest = await api.announcements()
        if (generation !== refreshGeneration.current) return
        const unreadIds = new Set(latest.items.filter((item) => !item.is_read).map((item) => item.id))
        const previous = knownUnreadIds.current
        if (previous) {
          const added = Array.from(unreadIds).filter((id) => !previous.has(id)).length
          if (added) notifyRef.current(added)
        }
        knownUnreadIds.current = unreadIds
        setSnapshot(latest)
        return latest
      } catch {
        // The notification panel should remain usable during a temporary API failure.
      } finally {
        if (generation === refreshGeneration.current) {
          setLoading(false)
          refreshPromise.current = null
        }
      }
    })()
    refreshPromise.current = pending
    return pending
  }, [])

  useEffect(() => {
    // A deletion can reveal older unread items below the display limit.
    // Use a fresh baseline so they don't trigger a new-announcement toast.
    knownUnreadIds.current = null
    setMessage(null)
    void refresh(true)
  }, [refresh, sitesKey])

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh()
    }, 30_000)
    const onVisible = () => {
      if (document.visibilityState === 'visible') void refresh()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [refresh])

  async function checkNow() {
    setChecking(true)
    setMessage(null)
    try {
      const result = await api.checkAnnouncements()
      const latest = await refresh()
      if (latest && siteStatuses(latest.sources).size < latest.sources.length) {
        setMessage('站点检测完成')
        return
      }
      const details = [`检查 ${result.checked} 个站点`, `新增 ${result.new} 条`]
      if (result.failed) details.push(`${result.failed} 个检测失败`)
      if (result.unsupported) details.push(`${result.unsupported} 个站点暂不支持`)
      setMessage(details.join('，'))
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error))
    } finally {
      setChecking(false)
    }
  }

  async function markRead(id: number) {
    try {
      await api.markAnnouncementRead(id)
      await refresh()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error))
    }
  }

  async function markAllRead() {
    try {
      await api.markAllAnnouncementsRead()
      await refresh()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error))
    }
  }

  const sourcesBySite = siteStatuses(snapshot.sources)

  return (
    <Fragment>
      <Tooltip content={snapshot.unread_count ? `${snapshot.unread_count} 条未读站点公告` : '站点公告通知'}>
        <Button
          color={snapshot.unread_count ? 'warning' : 'default'}
          variant="flat"
          className="shrink-0"
          onPress={() => {
            onOpen()
            void refresh()
          }}
          aria-label={`站点公告通知，${snapshot.unread_count} 条未读`}
        >
          <BellIcon />
          <span>公告</span>
          {snapshot.unread_count > 0 && (
            <Chip size="sm" color="danger" variant="solid" className="h-5 min-w-5 px-1">
              {snapshot.unread_count > 99 ? '99+' : snapshot.unread_count}
            </Chip>
          )}
        </Button>
      </Tooltip>

      <Modal isOpen={isOpen} onClose={onClose} size="2xl" scrollBehavior="inside">
        <ModalContent>
          <ModalHeader className="flex items-center justify-between gap-3">
            <span>站点公告通知</span>
            <Button
              size="sm"
              variant="flat"
              isLoading={checking}
              startContent={!checking ? <RefreshIcon /> : undefined}
              onPress={() => void checkNow()}
            >
              检查新公告
            </Button>
          </ModalHeader>
          <ModalBody className="max-h-[65vh]">
            {message && <p role="status" className="text-sm text-default-500">{message}</p>}
            {snapshot.items.length === 0 ? (
              <div className="py-8 text-center text-sm text-default-500">
                {loading ? '正在读取通知…' : '还没有收到站点公告通知'}
              </div>
            ) : (
              <div className="space-y-3">
                {snapshot.items.map((item) => (
                  <article
                    key={item.id}
                    className={`rounded-large border p-4 ${item.is_read ? 'border-default-200' : 'border-warning-300 bg-warning-50/50 dark:bg-warning-50/5'}`}
                  >
                    <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
                      <div className="min-w-0">
                        <a
                          href={item.source_type === 'apifuli_guestbook' ? `${item.base_url.replace(/\/+$/, '')}/guestbook` : item.base_url}
                          target="_blank"
                          rel="noreferrer"
                          className="break-all font-medium text-primary underline underline-offset-2"
                        >
                          {siteLabel(item.base_url)}
                        </a>
                        <p className="mt-1 text-sm font-semibold">{item.title || '站点公告'}</p>
                      </div>
                      <div className="flex shrink-0 items-center gap-2">
                        {!item.is_read && <Chip size="sm" color="warning" variant="flat">未读</Chip>}
                        <span className="text-tiny text-default-500">{formatTime(item.published_at)}</span>
                      </div>
                    </div>
                    <p className="mt-3 whitespace-pre-wrap break-words text-sm leading-6 text-default-700">{item.content}</p>
                    {!item.is_read && (
                      <div className="mt-3 flex justify-end">
                        <Button size="sm" variant="light" onPress={() => void markRead(item.id)}>标为已读</Button>
                      </div>
                    )}
                  </article>
                ))}
              </div>
            )}

            {sourcesBySite.size > 0 && (
              <section className="border-t border-default-200 pt-3">
                <h3 className="mb-2 text-sm font-medium">站点检测状态</h3>
                <div className="space-y-2">
                  {Array.from(sourcesBySite, ([site, source]) => (
                    <div key={site} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-tiny">
                      <span className="min-w-0 break-all">{site}</span>
                      <span className={source.status === 'error' ? 'text-danger' : source.status === 'unsupported' ? 'text-warning-700 dark:text-warning' : 'text-success'}>
                        {sourceLabel(source.status)}{source.last_error ? ` · ${source.last_error}` : ''}
                      </span>
                    </div>
                  ))}
                </div>
              </section>
            )}
          </ModalBody>
          <ModalFooter>
            <Button variant="flat" onPress={onClose}>关闭</Button>
            <Button color="primary" variant="flat" isDisabled={snapshot.unread_count === 0} onPress={() => void markAllRead()}>
              全部标为已读
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
    </Fragment>
  )
}
