import { useEffect, useState } from 'react'
import { Button, Checkbox, Input, Modal, ModalBody, ModalContent, ModalFooter, ModalHeader, Select, SelectItem, Textarea } from '@heroui/react'
import { api, type Account } from './api'
import { FIELD } from './AccountForm'
import { EyeIcon, EyeOffIcon } from './icons'

interface Props {
  account: Account | null
  isOpen: boolean
  onClose: () => void
  onSaved: (account: Account) => void
}

const localTime = (value: string | null) =>
  value ? new Date(value).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai' }) : '—'

export default function ChatRequestSettingsModal({ account, isOpen, onClose, onSaved }: Props) {
  const [enabled, setEnabled] = useState(false)
  const [apiKey, setApiKey] = useState('')
  const [showApiKey, setShowApiKey] = useState(true)
  const [clearApiKey, setClearApiKey] = useState(false)
  const [model, setModel] = useState('')
  const [models, setModels] = useState<string[]>([])
  const [modelsLoaded, setModelsLoaded] = useState(false)
  const [prompt, setPrompt] = useState('')
  const [loadingModels, setLoadingModels] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    if (!isOpen || !account) return
    setEnabled(account.chat_request_enabled)
    setApiKey('')
    setShowApiKey(true)
    setClearApiKey(false)
    setModel(account.chat_request_model || '')
    setModels(account.chat_request_model ? [account.chat_request_model] : [])
    setModelsLoaded(Boolean(account.has_chat_request_api_key && account.chat_request_model))
    setPrompt(account.chat_request_prompt)
    setError(null)
    setNotice(null)
    setRetrying(false)
  }, [isOpen, account?.id, account?.base_url])

  async function loadModels() {
    if (!account || loadingModels || !keyAvailable) return
    setLoadingModels(true)
    setError(null)
    setNotice(null)
    try {
      const result = await api.chatRequestModels(account.id, account.base_url, apiKey.trim() || undefined)
      setModels(result.models)
      setModelsLoaded(true)
      if (model && !result.models.includes(model)) setModel('')
      setNotice(`已读取 ${result.models.length} 个可用模型，请选择定时请求使用的模型。`)
    } catch (e) {
      setModelsLoaded(false)
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoadingModels(false)
    }
  }

  async function saveSettings() {
    if (!account || saving) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await api.saveChatRequestSettings(account.id, {
        expected_base_url: account.base_url,
        enabled,
        model,
        prompt: prompt.trim(),
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        ...(clearApiKey && !apiKey.trim() ? { clear_api_key: true } : {}),
      })
      onSaved(updated)
      setNotice(!enabled ? '设置已保存，自动请求已关闭。' : !updated.enabled
        ? '设置已保存。账号停用期间不会发送请求。'
        : `设置已保存。下次计划在 ${localTime(updated.chat_request_next_at)} 发送。`)
      setApiKey('')
      setClearApiKey(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  async function retryRequest() {
    if (!account || retrying || saving) return
    setRetrying(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await api.retryChatRequest(account.id)
      onSaved(updated)
      setNotice(updated.chat_request_status === 'success'
        ? '手动请求已成功。'
        : `手动请求仍未成功：${updated.chat_request_last_error ?? '站点没有返回有效回答'}，已按退避规则安排后续重试。`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setRetrying(false)
    }
  }

  if (!account?.supports_chat_request) return null

  const siteName = account.chat_request_site ?? '中转站'
  const active = account.enabled && account.chat_request_enabled
  const busy = saving || loadingModels || retrying
  const keyAvailable = Boolean(apiKey.trim() || (account.has_chat_request_api_key && !clearApiKey))
  const validModel = modelsLoaded && models.includes(model)
  const canSave = !busy && prompt.trim() && (!enabled || (keyAvailable && validModel))
  const lastStatus = account.chat_request_status

  return (
    <Modal isOpen={isOpen} onClose={onClose} size="lg" scrollBehavior="inside" isDismissable={!busy} isKeyboardDismissDisabled={busy} hideCloseButton={busy}>
      <ModalContent>
        <ModalHeader>{siteName} 自动请求 · {account.name}</ModalHeader>
        <ModalBody className="gap-3">
          <p className="text-sm text-default-600">
            账号启用且面板运行时，每 3 天在北京时间零点通过 Responses API 发送一次。
            {siteName === 'NineK' ? '启用后从下一个计划日开始。' : '若计划已过期，启用后会补发一次。'}
            调用可能消耗额度。主模型失败时最多尝试一个备用模型，密钥或权限错误时跳过备用模型。未收到有效回答会延后重试。
          </p>
          <Checkbox isSelected={enabled} onValueChange={setEnabled} isDisabled={saving}>
            启用此账号的自动请求
          </Checkbox>
          {!account.enabled && <p className="text-xs text-warning-600">该账号已停用。请先在编辑账号里启用自动签到，定时请求才会执行。</p>}
          <Input
            label="模型 API Key"
            labelPlacement="outside"
            type={showApiKey ? 'text' : 'password'}
            name="relay-api-key"
            autoComplete="new-password"
            value={apiKey}
            onValueChange={(value) => {
              setApiKey(value)
              setModelsLoaded(false)
              setModels([])
              setModel('')
              setNotice(null)
              if (value.trim()) setClearApiKey(false)
            }}
            placeholder={account.has_chat_request_api_key ? '留空沿用已保存的 Key，输入新值可替换' : `粘贴 ${siteName} API Key`}
            description={`请使用 ${siteName} 的模型调用密钥。它与官网登录令牌分开保存在本机，保存后不回显。`}
            endContent={(
              <Button
                type="button"
                isIconOnly
                size="sm"
                variant="light"
                aria-label={showApiKey ? '隐藏 API Key' : '显示 API Key'}
                aria-pressed={showApiKey}
                isDisabled={saving}
                onPress={() => setShowApiKey((visible) => !visible)}
              >
                {showApiKey ? <EyeOffIcon /> : <EyeIcon />}
              </Button>
            )}
            classNames={FIELD}
            isDisabled={busy}
          />
          {account.has_chat_request_api_key && (
            <Checkbox
              isSelected={clearApiKey}
              isDisabled={busy || Boolean(apiKey.trim())}
              onValueChange={(selected) => {
                setClearApiKey(selected)
                setModelsLoaded(false)
                if (selected) {
                  setEnabled(false)
                  setModels([])
                  setModel('')
                  setNotice(null)
                }
              }}
              size="sm"
            >
              清除已保存的 API Key
            </Checkbox>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <Select
              label="默认模型"
              labelPlacement="outside"
              selectedKeys={model ? [model] : []}
              onChange={(event) => setModel(event.target.value)}
              placeholder="读取模型后选择"
              className="min-w-0 flex-1"
              classNames={{ trigger: FIELD.inputWrapper }}
              isDisabled={busy || !modelsLoaded || models.length === 0}
            >
              {models.map((item) => <SelectItem key={item}>{item}</SelectItem>)}
            </Select>
            <Button variant="flat" isLoading={loadingModels} isDisabled={busy || !keyAvailable} onPress={() => void loadModels()}>
              读取可用模型
            </Button>
          </div>
          <p className="text-xs text-default-500">读取模型列表只验证 Key 并获取可选模型，不会生成回答。首次加载后选择一个模型，该选择会作为后续自动请求的默认模型。</p>
          <Textarea
            label="请求内容"
            labelPlacement="outside"
            value={prompt}
            onValueChange={setPrompt}
            minRows={3}
            maxLength={20000}
            classNames={FIELD}
            isDisabled={saving}
          />
          {enabled && !keyAvailable && <p className="text-xs text-warning-600">请先填写模型 API Key。</p>}
          {enabled && !model && <p className="text-xs text-warning-600">请读取模型列表并选择默认模型。</p>}
          {enabled && model && !validModel && <p className="text-xs text-warning-600">请使用当前 API Key 读取模型列表，确认模型可用。</p>}
          {lastStatus === 'success' && (
            <p role="status" className="break-words text-sm text-success">
              上次请求已确认成功 · {localTime(account.chat_request_last_success_at)}
              {account.chat_request_last_model ? ` · 模型 ${account.chat_request_last_model}` : ''}
              {account.chat_request_last_fallback ? ' · 备用模型接管' : ''}
              {active && account.chat_request_next_at ? ` · 下次计划 ${localTime(account.chat_request_next_at)}` : ''}
              {account.chat_request_last_response_id ? ` · ${account.chat_request_last_response_id}` : ''}
            </p>
          )}
          {lastStatus === 'pending' && (
            <p role="status" className="text-sm text-primary">最近一次请求正在等待站点回执 · {localTime(account.chat_request_last_attempt_at)}</p>
          )}
          {lastStatus === 'failed' && (
            <div role="alert" className="space-y-1 text-sm text-danger">
              <p>最近一次请求未确认成功 · {localTime(account.chat_request_last_attempt_at)}</p>
              {account.chat_request_last_model && <p>最后尝试模型：{account.chat_request_last_model}{account.chat_request_last_fallback ? '（备用模型）' : ''}</p>}
              <p className="break-words">{account.chat_request_last_error}</p>
              {active && <p>计划重试时间为 {localTime(account.chat_request_next_at)}</p>}
              {active && (
                <Button
                  size="sm"
                  color="danger"
                  variant="flat"
                  isLoading={retrying}
                  isDisabled={busy}
                  onPress={() => void retryRequest()}
                >
                  立即重试
                </Button>
              )}
            </div>
          )}
          {active && lastStatus === 'idle' && <p className="text-xs text-default-500">首次计划时间为 {localTime(account.chat_request_next_at)}</p>}
          {notice && <p role="status" className="text-sm text-success">{notice}</p>}
          {error && <p role="alert" className="break-words text-sm text-danger">{error}</p>}
        </ModalBody>
        <ModalFooter>
          <Button variant="light" onPress={onClose} isDisabled={busy}>关闭</Button>
          <Button color="primary" onPress={() => void saveSettings()} isLoading={saving} isDisabled={!canSave}>
            保存设置
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}
