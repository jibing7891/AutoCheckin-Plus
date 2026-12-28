import { useState, type ReactNode } from 'react'
import { Button, Checkbox } from '@heroui/react'
import type { Account } from './api'
import { money } from './checkinDisplay'
import { ChevronDownIcon, loginMethodMeta } from './icons'

interface Props {
  account: Account
  selected: boolean
  onSelect: (on: boolean) => void
  avatar: ReactNode
  dragHandle: ReactNode
  status: ReactNode
  lastRun: string
  note: string | null
  passwordHint: string | false
  primaryActions: ReactNode
  moreActions: ReactNode
  actionHints: string[]
}

export default function MobileAccountCard({
  account, selected, onSelect, avatar, dragHandle, status, lastRun, note,
  passwordHint, primaryActions, moreActions, actionHints,
}: Props) {
  const [expanded, setExpanded] = useState(false)
  const method = loginMethodMeta(account.login_method)
  const detailsId = `account-details-${account.id}`
  return (
    <article
      data-account-row={account.id}
      aria-label={account.name}
      className={`rounded-2xl border bg-content1 px-3.5 py-3 shadow-sm [overflow-wrap:anywhere] ${
        selected ? 'border-primary ring-1 ring-primary/20' : 'border-default-200/80'
      }`}
    >
      <div className="flex items-center gap-2.5">
        {avatar}
        <div className="min-w-0 flex-1">
          <h2 className={`text-base font-semibold ${expanded ? '' : 'truncate'}`}>{account.name}</h2>
          <a href={account.base_url} target="_blank" rel="noreferrer"
            className={`block py-0.5 text-xs text-primary ${expanded ? '' : 'truncate'}`}>
            {account.base_url.replace(/^https?:\/\//, '')}
          </a>
        </div>
        {dragHandle}
        <Checkbox aria-label={`选择「${account.name}」`} isSelected={selected} onValueChange={onSelect}
          className="m-0 -mr-2 min-h-10 min-w-10 justify-center" classNames={{ wrapper: 'mr-0' }} />
      </div>
      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1.5">
        {status}
        <span className="text-xs text-default-500">余额
          <strong className="ml-1.5 font-mono text-base font-semibold tabular-nums text-foreground">
            {money(account.last_quota, account)}
          </strong>
        </span>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-xs text-default-500">
        <span className="inline-flex items-center gap-1">
          <method.Icon />{method.label}
          {passwordHint && <span className="text-success" aria-label="已保存密码">✓</span>}
        </span>
        <span className="tabular-nums">最近运行 {lastRun}</span>
      </div>
      {note && <p className={`mt-2 text-xs leading-5 ${account.last_success === false ? 'text-danger' : 'text-default-600'} ${expanded ? '' : 'line-clamp-2'}`}>{note}</p>}
      <div className="mt-3 grid grid-cols-3 gap-2">
        {primaryActions}
        <Button variant="light" className="min-w-0 gap-1 px-1 text-default-600"
          aria-expanded={expanded} aria-controls={expanded ? detailsId : undefined}
          onPress={() => setExpanded(!expanded)}>
          {expanded ? '收起' : '更多'}
          <ChevronDownIcon className={expanded ? 'rotate-180' : ''} />
        </Button>
      </div>
      {expanded && (
        <div id={detailsId} className="mt-3 border-t border-divider pt-3">
          <div className="space-y-1 text-xs leading-5 text-default-600">
            <p>签到方式 · {account.mechanism === 'visit' ? '打开页面即签到' : '自动检测'}
              {account.checkin_after && ` · ${account.checkin_after} 起`}</p>
            {passwordHint && <p>{passwordHint}</p>}
            {actionHints.map((hint) => <p key={hint}>{hint}</p>)}
          </div>
          <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3">{moreActions}</div>
        </div>
      )}
    </article>
  )
}
