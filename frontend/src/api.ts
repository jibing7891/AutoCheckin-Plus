export type LoginMethod = 'password' | 'access_token' | 'session' | 'linuxdo' | 'github'
export type Mechanism = 'auto' | 'visit'

export interface Account {
  id: number
  name: string
  base_url: string
  login_method: LoginMethod
  auto_recover: boolean
  mechanism: Mechanism | null
  username: string | null
  has_password: boolean
  has_access_token: boolean
  has_session: boolean
  supports_lucky_cards: boolean
  supports_luna_pot: boolean
  supports_luna_lasso: boolean
  supports_chat_request: boolean
  chat_request_site: string | null
  has_chat_request_api_key: boolean
  chat_request_enabled: boolean
  chat_request_model: string
  chat_request_prompt: string
  chat_request_next_at: string | null
  chat_request_last_attempt_at: string | null
  chat_request_last_success_at: string | null
  chat_request_status: 'idle' | 'pending' | 'success' | 'failed'
  chat_request_last_error: string | null
  chat_request_last_response_id: string | null
  chat_request_last_model: string | null
  chat_request_last_fallback: boolean
  chat_request_failures: number
  luna_pot_enabled: boolean
  luna_pot_today_result: 'open' | 'won' | 'lost' | 'not_entered' | 'unknown' | null
  luna_lasso_enabled: boolean
  luna_lasso_today_won: boolean | null
  last_lucky_cards: LuckyCardDraw[] | null
  last_lucky_cards_at: string | null
  lucky_forum_enabled: boolean
  lucky_forum_title: string | null
  lucky_forum_content: string | null
  lucky_auto_draw_enabled: boolean
  lucky_timezone: string
  api_user: string | null
  checkin_after: string | null
  enabled: boolean
  /** Palette slug, or null when nobody picked one — the frontend then hashes a default. */
  avatar_color: string | null
  avatar_shape: string | null
  last_run_at: string | null
  last_success: boolean | null
  last_checked_in: boolean | null
  last_checkin_unavailable: boolean
  last_skip_reason: string | null
  last_quota: number | null
  last_error: string | null
  created_at: string | null
  updated_at: string | null
}

export interface AccountInput {
  name: string
  base_url: string
  login_method?: LoginMethod
  auto_recover?: boolean
  mechanism?: Mechanism
  username?: string
  password?: string | null
  access_token?: string | null
  session?: string | null
  api_user?: string
  checkin_after?: string
  enabled?: boolean
  avatar_color?: string
  avatar_shape?: string
}

export type CredentialField = 'password' | 'session' | 'access_token'

/** Empty fields preserve existing secrets; only an explicit clear removes one. */
export function credentialPatch(values: Record<CredentialField, string>, clear: CredentialField[]): Partial<AccountInput> {
  const patch: Partial<Record<CredentialField, string | null>> = {}
  for (const key of ['password', 'session', 'access_token'] as const) {
    if (clear.includes(key)) patch[key] = null
    else if (values[key]) patch[key] = values[key]
  }
  return patch
}

export interface Outcome {
  success: boolean
  checkin_unavailable: boolean
  skip_reason: string | null
  checked_in: boolean | null
  before_quota: number | null
  after_quota: number | null
  delta: number | null
  /** What the site itself said it granted, when it reports it at all. */
  awarded: number | null
  /** What today's check-in was worth: `awarded` when the site named a figure,
   *  otherwise the balance movement. */
  gain: number | null
  error: string | null
  username: string | null
}

export interface LuckyCardDraw {
  card_name: string | null
  card_code: string | null
  reward: number | null
  balance: number | null
}

export interface LuckyCardResult {
  success: boolean
  draws: LuckyCardDraw[]
  balance: number | null
  draws_used: number | null
  draws_available: number | null
  daily_limit: number | null
  used_api: boolean | null
  checked_in: boolean | null
  posted_message: boolean | null
  forum_posted: boolean
  checkin_error: string | null
  error: string | null
}

export interface LunaPotRound {
  day: string
  participation: 'unknown' | 'not_joined' | 'pending' | 'joined'
  result: 'open' | 'won' | 'lost' | 'not_entered' | 'unknown'
  prize: number | null
  message: string | null
}

export interface LunaPotState {
  enabled: boolean
  round: LunaPotRound | null
  previous: LunaPotRound | null
  error: string | null
}

export interface LunaLassoStatus {
  remaining: number
  used: number | null
  daily_limit: number | null
  success_probability: number
  reward: number
  duration_seconds: number
  required_taps: number
}

export interface LunaLassoAttempt {
  success: boolean
  missed?: boolean
  reward: number
  balance?: number | null
  taps?: number
}

export interface LunaLassoAutoResult {
  attempts: LunaLassoAttempt[]
  remaining: number
  total_reward: number
  error: string | null
  retry_count?: number
}

export interface LunaLassoState {
  enabled: boolean
  status: LunaLassoStatus | null
  last_auto: { day: string; result: LunaLassoAutoResult } | null
  error: string | null
}

export interface BalanceRefreshResult {
  success: boolean
  balance: number | null
  error: string | null
}

export interface SiteInfo {
  base_url: string
  backend?: string
  login_methods: LoginMethod[]
  quota_per_unit: number
  turnstile: boolean
  turnstile_key: string | null
  checkin_path: string | null
  refresh_path: string | null
  /** Same path, GET: a status read that performs nothing. Where a fork has one it is
   *  the only unambiguous answer to "did today's bonus land". */
  status_path: string | null
  /** The generic check-in toggle. False on a fork that registered the route and turned
   *  it off, null where the site does not report it. */
  checkin_enabled: boolean | null
  mechanism: 'endpoint' | 'login_bonus' | 'unavailable'
}

export interface AnnouncementItem {
  id: number
  base_url: string
  source_name: string
  source_type: string
  title: string
  content: string
  published_at: string | null
  first_seen_at: string
  is_read: boolean
}

export interface AnnouncementSource {
  source_key: string
  base_url: string
  source_name: string
  source_type: string
  status: 'success' | 'error' | 'unsupported'
  last_checked_at: string
  last_success_at: string | null
  last_error: string | null
}

export interface AnnouncementSnapshot {
  items: AnnouncementItem[]
  unread_count: number
  sources: AnnouncementSource[]
}

export interface AnnouncementCheckResult {
  checked: number
  new: number
  failed: number
  unsupported: number
}

export interface ModelSource {
  base_url: string
  source_type: string
  status: 'pending' | 'success' | 'error' | 'unsupported' | 'disabled' | 'needs_key'
  models: string[]
  last_checked_at: string | null
  last_success_at: string | null
  last_error: string | null
  account_name: string | null
  has_custom_key: boolean
}

export interface ModelChange {
  id: number
  base_url: string
  source_type: string
  added: string[]
  removed: string[]
  detected_at: string
  is_read: boolean
}

export interface ModelSnapshot {
  sources: ModelSource[]
  items: ModelChange[]
  unread_count: number
  interval_minutes: number | null
}

export interface ModelCheckResult {
  checked: number
  new: number
  failed: number
  unsupported: number
  needs_key: number
}

export interface TwelveZXTokenStatus {
  id: number
  name: string
  status: number
  expired_time: number | null
  can_renew: boolean
  reminder_due: boolean
}

export interface TwelveZXRenewalItem {
  account_id: number
  account_name: string
  base_url: string
  status: 'pending' | 'success' | 'error'
  checked_at: string | null
  error: string | null
  balance: number | null
  nearest_expiry_at: number | null
  expiring_quota_24h: number | null
  key_renew_locked: boolean | null
  quota_renew_locked: boolean | null
  tokens: TwelveZXTokenStatus[]
  key_due_count: number
  balance_due: boolean
  reminder_due: boolean
  auto_enabled: boolean
  next_run_at: string | null
  last_attempt_at: string | null
  renewal_status: 'idle' | 'running' | 'needs_verification' | 'success' | 'partial' | 'error' | 'skipped'
  renewal_message: string | null
}

export interface TwelveZXRenewalSnapshot {
  items: TwelveZXRenewalItem[]
  interval_hours: number | null
  official_url: string
}

export interface TwelveZXRenewalCheckResult {
  checked: number
  due_count: number
  failed: number
}

/** What a pasted credential turned out to be worth, checked while the form is still open.
 *
 *  `warning` is the reason phrased for whoever pasted it, and it is set whenever `ok` is
 *  false — the account is saved either way, because a WAF can refuse a perfectly good
 *  cookie (ADR-0010) and throwing the account away over that would be wrong. */
export interface CredentialCheck {
  ok: boolean
  /** Which cookie authenticated: `session`, or `new_api_refresh` on a JWT fork. */
  kind: string | null
  api_user: string | null
  username: string | null
  quota: number | null
  /** The credential is live but this fork also wants the account id as `new-api-user`. */
  needs_api_user: boolean
  reason: string | null
  warning: string | null
}

/** A saved account, plus the verdict on any credential the same request carried. */
export interface AccountSaved {
  account: Account
  credential: CredentialCheck | null
}

/** What one IdP-cookie injection did. `verified` is three-valued: true means a headless
 *  OAuth hop just completed with these cookies, false means it did not, null means nobody
 *  asked. Only true is evidence. The site session it won is deliberately not returned. */
export interface IdpInjection {
  injected: number
  hosts: string[]
  verified: boolean | null
  api_user: string | null
  reason: string | null
  warning: string | null
}

/** A promo card, as `panel/promo.py` decided to show it. Text only, by design: the
 *  manifest is remote input, so nothing in here becomes markup, CSS or a class name. */
export interface Promo {
  id: string
  /** Which sticker the card wears. Derived from this install's display state, never declared in
   *  the manifest: whether a site is new is a fact about how long we have been offering it. */
  sticker: 'new' | 'unregistered'
  /** A palette *name*, matched against PromoCard's own table. The manifest never sends CSS. */
  theme: string | null
  hero: { title: string | null; subtitle: string | null; brand: string | null; badge: string | null }
  title: string
  body: string
  cta: { label: string; url: string }
}

/** A browser profile on disk that no account claims. `provider` is null for one left by an
 *  older layout, which is also why `key` is what gets sent back: it is the path relative to
 *  the profile root either way, so one string addresses both shapes. */
export interface OrphanProfile {
  key: string
  name: string
  provider: string | null
  bytes: number
  old_layout: boolean
}

export interface OrphanProfiles {
  profiles: OrphanProfile[]
  bytes: number
}

// 挂在 /checkin/ 子路径下：从当前页面路径推导 API 前缀，
// 使同一份构建既能跑在域名根（'/'→'/api'）也能挂子路径（'/checkin/'→'/checkin/api'）。
// 依赖 vite base 以斜杠结尾（'/' 或 '/checkin/'）。
const API_BASE = `${import.meta.env.BASE_URL.replace(/\/$/, '')}/api`

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  if (!resp.ok) {
    const text = await resp.text()
    let detail = text
    try {
      detail = JSON.parse(text).detail ?? text
    } catch {
      /* not JSON — show the raw body */
    }
    throw new Error(detail || `HTTP ${resp.status}`)
  }
  if (resp.status === 204) return null as T
  return resp.json()
}

const post = <T>(url: string, body?: unknown) =>
  request<T>(url, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })

export const api = {
  listAccounts: () => request<Account[]>('/accounts'),
  announcements: () => request<AnnouncementSnapshot>('/announcements'),
  checkAnnouncements: () => post<AnnouncementCheckResult>('/announcements/check'),
  markAnnouncementRead: (id: number) => post<{ marked_read: boolean }>(`/announcements/${id}/read`),
  markAllAnnouncementsRead: () => post<{ marked_read: number }>('/announcements/read-all'),
  modelMonitor: () => request<ModelSnapshot>('/model-monitor'),
  checkModels: (baseUrl?: string) => post<ModelCheckResult>('/model-monitor/check', { base_url: baseUrl }),
  setModelKey: (baseUrl: string, key: string | null) =>
    request<{ saved: boolean }>('/model-monitor/key', {
      method: 'PUT',
      body: JSON.stringify({ base_url: baseUrl, api_key: key }),
    }),
  markModelRead: (id: number) => post<{ marked_read: boolean }>(`/model-monitor/${id}/read`),
  markAllModelsRead: () => post<{ marked_read: number }>('/model-monitor/read-all'),
  twelveZXRenewal: () => request<TwelveZXRenewalSnapshot>('/12zx-renewal'),
  checkTwelveZXRenewal: () => post<TwelveZXRenewalCheckResult>('/12zx-renewal/check'),
  saveTwelveZXRenewalSettings: (id: number, enabled: boolean) =>
    request<{ enabled: boolean }>(`/12zx-renewal/${id}/settings`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  runTwelveZXRenewal: (id: number) => post<{ started: true }>(`/12zx-renewal/${id}/run`, { interactive: false }),
  createAccount: (input: AccountInput) => post<AccountSaved>('/accounts', input),
  updateAccount: (id: number, fields: Partial<AccountInput>) =>
    request<AccountSaved>(`/accounts/${id}`, { method: 'PUT', body: JSON.stringify(fields) }),
  /** `forgetProfile` defaults to true server-side too: the profile holds the IdP session,
   *  so keeping it is the choice that needs asking for, not the other way round. */
  deleteAccount: (id: number, forgetProfile = true) =>
    request<{ profile_removed: boolean }>(`/accounts/${id}?forget_profile=${forgetProfile}`, { method: 'DELETE' }),

  orphanProfiles: () => request<OrphanProfiles>('/profiles/orphans'),
  deleteOrphanProfiles: (keys: string[]) => post<{ removed: number }>('/profiles/orphans/delete', { keys }),

  checkIn: (id: number) => post<Outcome>(`/accounts/${id}/check-in`),
  refreshBalance: (id: number) => post<BalanceRefreshResult>(`/accounts/${id}/refresh-balance`),
  luckyCards: (id: number, values: {
    timezone: string
    forum_title?: string
    forum_content?: string
  }) => post<LuckyCardResult>(`/accounts/${id}/lucky-cards`, values),
  lunaPot: (id: number) => request<LunaPotState>(`/accounts/${id}/luna-pot`),
  saveLunaPotSettings: (id: number, enabled: boolean) =>
    request<LunaPotState | { enabled: boolean }>(`/accounts/${id}/luna-pot`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  lunaLasso: (id: number) => request<LunaLassoState>(`/accounts/${id}/luna-lasso`),
  saveLunaLassoSettings: (id: number, enabled: boolean, retryFailed = false) =>
    request<LunaLassoState | { enabled: boolean }>(`/accounts/${id}/luna-lasso`, {
      method: 'PUT',
      body: JSON.stringify(retryFailed ? { enabled, retry_failed: true } : { enabled }),
    }),
  saveLuckyCardSettings: (id: number, settings: {
    enabled: boolean
    title: string
    content: string
    auto_draw_enabled?: boolean
    timezone?: string
  }) => request<Account>(`/accounts/${id}/lucky-card-settings`, {
    method: 'PUT',
    body: JSON.stringify(settings),
  }),
  chatRequestModels: (id: number, baseUrl: string, apiKey?: string) =>
    post<{ models: string[] }>(`/accounts/${id}/chat-request-models`, { expected_base_url: baseUrl, api_key: apiKey }),
  saveChatRequestSettings: (id: number, settings: {
    expected_base_url: string
    enabled: boolean
    model: string
    prompt: string
    api_key?: string
    clear_api_key?: boolean
  }) => request<Account>(`/accounts/${id}/chat-request-settings`, {
    method: 'PUT',
    body: JSON.stringify(settings),
  }),
  retryChatRequest: (id: number) => post<Account>(`/accounts/${id}/chat-request-retry`),
  checkInMany: (accountIds: number[]) => post<Record<string, Outcome>>('/check-in', { account_ids: accountIds }),
  probe: (baseUrl: string) => post<SiteInfo>('/probe', { base_url: baseUrl }),
  bootstrap: (id: number) => post<{ username: string }>(`/accounts/${id}/bootstrap`),
  browserLogin: (id: number, headless = false, setPassword = true) =>
    post<{ session_stored: boolean; username: string | null; warning?: string }>(
      `/accounts/${id}/browser-login`,
      { headless, set_password: setPassword },
    ),

  /** Load an exported IdP session into an OAuth account's browser profile — the
   *  server-deployment path for a box with no desktop to open a login window on. */
  injectIdpCookies: (id: number, cookies: string, verify = true) =>
    post<IdpInjection>(`/accounts/${id}/idp-cookies`, { cookies, verify }),

  promo: () => request<{ card: Promo | null }>('/promos'),
  dismissPromo: (id: string) => post<void>(`/promos/${encodeURIComponent(id)}/dismiss`),
}
