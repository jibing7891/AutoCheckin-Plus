import { useEffect, useState } from 'react'
import { Button, Modal, ModalBody, ModalContent, ModalFooter, ModalHeader, Switch } from '@heroui/react'
import { type Account } from './api'

interface DeleteAccountModalProps {
  accounts: Account[]
  isOpen: boolean
  onClose: () => void
  isLoading?: boolean
  /** Given the owner's choice about the profile. The caller does the deleting, so one place
   *  still owns the busy state and the toast. */
  onConfirm: (accounts: Account[], forgetProfile: boolean) => void | Promise<void>
}

const BROWSER_METHODS = ['linuxdo', 'github']

/** Confirm deleting an account, and decide what happens to its browser profile.
 *
 *  A modal rather than `window.confirm`, which cannot hold a switch — and the switch is the
 *  point. The profile is not a cache: it holds the *IdP* session, the whole github.com or
 *  linux.do login. Until this existed the profile was always kept, so a deleted account left
 *  its credential on disk with nothing on any screen naming the directory.
 *
 *  Defaulting to delete, because the two mistakes are not the same size: a profile removed by
 *  accident costs one visible login, while a profile kept by accident is a live session nobody
 *  is looking after. */
export default function DeleteAccountModal({ accounts, isOpen, onClose, isLoading = false, onConfirm }: DeleteAccountModalProps) {
  const [forget, setForget] = useState(true)
  const [confirming, setConfirming] = useState(false)
  const accountIds = accounts.map((account) => account.id).join(',')

  useEffect(() => {
    if (isOpen) {
      setForget(true)
      setConfirming(false)
    }
  }, [isOpen, accountIds])

  // Only an OAuth account has an IdP session worth naming. A password or token account may
  // still have a profile (a browser check-in leaves one), so the switch stays either way —
  // what changes is how much the sentence has to warn about.
  const singleAccount = accounts.length === 1 ? accounts[0] : null
  const oauth = singleAccount
    ? BROWSER_METHODS.includes(singleAccount.login_method)
    : accounts.some((account) => BROWSER_METHODS.includes(account.login_method))
  const busy = isLoading || confirming

  async function confirm() {
    if (!accounts.length || busy) return
    setConfirming(true)
    try {
      await onConfirm(accounts, forget)
      onClose()
    } finally {
      setConfirming(false)
    }
  }

  return (
    <Modal isOpen={isOpen} onClose={onClose} size="md" scrollBehavior="inside" isDismissable={!busy} isKeyboardDismissDisabled={busy}>
      <ModalContent>
        <ModalHeader className="flex-col items-start gap-1 pb-2">
          <span>{singleAccount ? `删除「${singleAccount.name}」？` : `删除选中的 ${accounts.length} 个账号？`}</span>
          <span className="text-tiny font-normal text-default-500">这一步不能撤销</span>
        </ModalHeader>
        <ModalBody className="gap-4 py-2">
          <p className="text-small text-default-600">
            {singleAccount ? '账号和它存着的凭据会一起删掉。' : '这些账号和它们存着的凭据会一起删掉。'}
          </p>
          {!singleAccount && (
            <ul aria-label="待删除账号" className="max-h-36 overflow-y-auto rounded-medium bg-default-100 px-3 py-2 text-tiny">
              {accounts.map((account) => (
                <li key={account.id} className="break-all py-0.5">
                  {account.name} <span className="font-mono text-default-500">· {account.base_url}</span>
                </li>
              ))}
            </ul>
          )}
          <div className="flex items-start justify-between gap-3 rounded-medium bg-default-100 px-3 py-2">
            <div className="min-w-0">
              <p className="text-small">同时删除{singleAccount ? '' : '所选账号的'}浏览器 profile</p>
              <p className="text-tiny text-default-500">
                {singleAccount && oauth
                  ? '这个 profile 里存着授权登录用的会话，等于整个账号的登录状态。不删的话，账号没了它还留在硬盘上。'
                  : singleAccount
                    ? '这个账号如果用浏览器签到过，硬盘上就有一份 profile。不删的话，账号没了它还留着。'
                    : oauth
                      ? '所选账号的 profile 可能存着授权登录会话。不删的话，账号没了这些会话仍会留在硬盘上。'
                      : '所选账号如果用浏览器签到过，硬盘上就有对应 profile。不删的话，账号没了它们还留着。'}
              </p>
            </div>
            <Switch isSelected={forget} onValueChange={setForget} isDisabled={busy} size="sm" aria-label="同时删除浏览器 profile" />
          </div>
          {!forget && (
            <p className="text-tiny text-warning">
              留下的 profile 之后没有账号认领，会出现在「清理 profile」里，可以在那儿再删。
            </p>
          )}
        </ModalBody>
        <ModalFooter className="border-t border-default-200">
          <Button variant="flat" onPress={onClose} isDisabled={busy}>
            取消
          </Button>
          <Button color="danger" isLoading={busy} isDisabled={!accounts.length} onPress={() => void confirm()}>
            {singleAccount ? '删除' : `删除选中的 ${accounts.length} 个账号`}
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}
