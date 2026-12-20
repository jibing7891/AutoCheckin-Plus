import type { AccountInput, LoginMethod } from './api'

export interface BatchAccountRow {
  key: string
  lineNumber: number
  input: AccountInput
}

export interface BatchAccountParseResult {
  rows: BatchAccountRow[]
  errors: string[]
}

export interface BatchAccountDefaults {
  namePrefix?: string
  sharedPassword?: string
  appendUsernameSuffix?: boolean
}

export function normalizeBatchBaseUrl(raw: string): string | null {
  const text = raw.trim().replace(/^\uFEFF/, '')
  if (!text) return null

  const scheme = text.match(/^(https?:\/\/)(.*)$/i)
  const url = scheme
    ? `${scheme[1].toLowerCase()}${scheme[2]}`
    : `https://${text.replace(/^\/+/, '')}`

  try {
    const parsed = new URL(url)
    if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) return null
  } catch {
    return null
  }

  return url.replace(/\/+$/, '')
}

function expectedColumns(method: LoginMethod, sharedPassword: boolean): { min: number; max: number; label: string } {
  if (method === 'password' && sharedPassword) return { min: 1, max: 3, label: '1、2 或 3' }
  if (method === 'password') return { min: 2, max: 3, label: '2 或 3' }
  if (method === 'access_token') return { min: 2, max: 3, label: '2 或 3' }
  if (method === 'session') return { min: 2, max: 2, label: '2' }
  return { min: 1, max: 1, label: '1' }
}

export function insertTabAtSelection(
  value: string,
  selectionStart: number,
  selectionEnd: number,
): { value: string; caret: number } {
  const next = value.slice(0, selectionStart) + '\t' + value.slice(selectionEnd)
  return { value: next, caret: selectionStart + 1 }
}

export function parseBatchAccounts(
  pasted: string,
  baseUrl: string,
  method: LoginMethod,
  defaults: BatchAccountDefaults = {},
): BatchAccountParseResult {
  const normalizedBaseUrl = normalizeBatchBaseUrl(baseUrl)
  if (!normalizedBaseUrl) return { rows: [], errors: ['请输入有效的网站地址'] }

  const rows: BatchAccountRow[] = []
  const errors: string[] = []
  const seenNames = new Set<string>()
  const namePrefix = defaults.namePrefix?.trim() ?? ''
  const sharedPassword = defaults.sharedPassword ?? ''
  const appendUsernameSuffix = defaults.appendUsernameSuffix === true
  const usesSharedPassword = method === 'password' && sharedPassword.trim().length > 0
  const columns = expectedColumns(method, usesSharedPassword)
  const lines = pasted.replace(/\r\n?/g, '\n').split('\n')

  lines.forEach((rawLine, index) => {
    const line = index === 0 ? rawLine.replace(/^\uFEFF/, '') : rawLine
    if (!line.trim()) return

    const fields = line.split('\t')
    if (fields.length < columns.min || fields.length > columns.max) {
      errors.push(`第 ${index + 1} 行需要 ${columns.label} 列`)
      return
    }

    const namePart = fields[0].trim()
    if (!namePart) {
      const expectsUsername = method === 'password'
        && usesSharedPassword
        && appendUsernameSuffix
        && fields.length === 1
      errors.push(`第 ${index + 1} 行缺少${expectsUsername ? '登录用户名' : '账号名称'}`)
      return
    }

    let username: string | undefined
    let password: string | undefined
    const usesUsernameOnlyRow = method === 'password'
      && usesSharedPassword
      && appendUsernameSuffix
      && fields.length === 1
    if (method === 'password') {
      if (usesSharedPassword && fields.length === 1) {
        username = namePart
        password = sharedPassword
      } else if (usesSharedPassword && fields.length === 2) {
        username = fields[1].trim()
        password = sharedPassword
      } else if (fields.length === 2) {
        username = namePart
        password = fields[1]
      } else {
        username = fields[1].trim()
        password = fields[2].trim() ? fields[2] : sharedPassword
      }
    }

    const name = usesUsernameOnlyRow
      ? namePrefix
      : namePrefix && !namePart.startsWith(namePrefix)
        ? `${namePrefix}${namePart}`
        : namePart
    const usernameSuffix = appendUsernameSuffix && username
      ? Array.from(username).slice(0, 3).join('')
      : ''
    const displayName = `${name}${usernameSuffix}`
    if (seenNames.has(displayName)) {
      errors.push(`第 ${index + 1} 行的账号名称「${displayName}」重复`)
      return
    }
    seenNames.add(displayName)

    const input: AccountInput = {
      name: displayName,
      base_url: normalizedBaseUrl,
      login_method: method,
      mechanism: 'auto',
      enabled: true,
    }

    if (method === 'password') {
      if (!username || !password?.trim()) {
        errors.push(`第 ${index + 1} 行需要填写账号和密码`)
        return
      }
      input.username = username
      input.password = password
    } else if (method === 'access_token') {
      if (!fields[1].trim()) {
        errors.push(`第 ${index + 1} 行缺少访问令牌`)
        return
      }
      input.access_token = fields[1].trim()
      if (fields[2]?.trim()) input.session = fields[2].trim()
    } else if (method === 'session') {
      if (!fields[1].trim()) {
        errors.push(`第 ${index + 1} 行缺少会话凭据`)
        return
      }
      input.session = fields[1].trim()
    }

    rows.push({
      key: JSON.stringify([method, normalizedBaseUrl, index + 1, input.name]),
      lineNumber: index + 1,
      input,
    })
  })

  if (rows.length === 0 && errors.length === 0) errors.push('请至少粘贴一个账号')
  return { rows, errors }
}
