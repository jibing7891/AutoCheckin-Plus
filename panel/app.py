"""FastAPI application for the Check-in Panel.

Serves the API and built frontend. Credentials are write-only. Loopback Host and
same-origin browser checks protect the default local deployment. This is still a
single-user application without authentication: remote use requires an authenticated
reverse proxy/private network and explicitly configured PANEL_ALLOWED_ORIGINS.
"""
import asyncio
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool

from panel import announcements, chatflows, luna_lasso, luna_pot, model_monitor, newapi, ninek, promo, scheduler, stellaisle, twelvezx_renewal
from panel.service import CheckInService, CredentialCheck
from panel.store import LOGIN_METHODS, MECHANISMS, AccountStore
from panel.vendor.utils.browser import ProfileBusyError


class AccountIn(BaseModel):
	name: str
	base_url: str
	login_method: str = 'password'
	auto_recover: Optional[bool] = None
	mechanism: Optional[str] = None
	username: Optional[str] = None
	password: Optional[str] = None
	access_token: Optional[str] = None
	session: Optional[str] = None
	api_user: Optional[str] = None
	checkin_after: Optional[str] = None
	avatar_color: Optional[str] = None
	avatar_shape: Optional[str] = None
	enabled: Optional[bool] = None


class AccountPatch(AccountIn):
	name: Optional[str] = None
	base_url: Optional[str] = None
	login_method: Optional[str] = None


class AccountOut(BaseModel):
	"""Public account fields only; storage additions are not implicitly exposed."""
	id: int
	name: str
	base_url: str
	login_method: str
	auto_recover: bool
	mechanism: Optional[str]
	username: Optional[str]
	api_user: Optional[str]
	checkin_after: Optional[str]
	avatar_color: Optional[str]
	avatar_shape: Optional[str]
	lucky_forum_enabled: bool
	lucky_forum_title: str
	lucky_forum_content: str
	lucky_auto_draw_enabled: bool
	lucky_timezone: str
	luna_pot_enabled: bool
	luna_pot_today_result: Optional[str]
	luna_lasso_enabled: bool
	luna_lasso_today_won: Optional[bool]
	chat_request_enabled: bool
	chat_request_model: str
	chat_request_prompt: str
	chat_request_next_at: Optional[str]
	chat_request_last_attempt_at: Optional[str]
	chat_request_last_success_at: Optional[str]
	chat_request_status: str
	chat_request_last_error: Optional[str]
	chat_request_last_response_id: Optional[str]
	chat_request_last_model: Optional[str]
	chat_request_last_fallback: bool
	chat_request_failures: int
	has_chat_request_api_key: bool
	supports_chat_request: bool
	chat_request_site: Optional[str]
	enabled: bool
	last_run_at: Optional[str]
	last_success: Optional[bool]
	last_checked_in: Optional[bool]
	last_checkin_unavailable: bool
	last_skip_reason: Optional[str]
	last_quota: Optional[float]
	last_lucky_cards: Optional[list[dict]]
	last_lucky_cards_at: Optional[str]
	last_error: Optional[str]
	failures: int
	created_at: Optional[str]
	updated_at: Optional[str]
	has_password: bool
	has_session: bool
	has_access_token: bool
	supports_lucky_cards: bool
	supports_luna_pot: bool
	supports_luna_lasso: bool


class AccountSavedOut(BaseModel):
	account: AccountOut
	credential: Optional[dict]


class IdsIn(BaseModel):
	account_ids: list[int]


class LuckyCardsIn(BaseModel):
	timezone: str = 'UTC'
	forum_title: Optional[str] = None
	forum_content: Optional[str] = None


class LunaPotSettingsIn(BaseModel):
	enabled: StrictBool


class LunaLassoSettingsIn(BaseModel):
	enabled: StrictBool
	retry_failed: StrictBool = False


class LuckyCardSettingsIn(BaseModel):
	enabled: bool
	title: str = ''
	content: str = ''
	auto_draw_enabled: Optional[bool] = None
	timezone: Optional[str] = None


class ChatRequestModelsIn(BaseModel):
	api_key: Optional[str] = None
	expected_base_url: Optional[str] = None


class ModelCheckIn(BaseModel):
	base_url: Optional[str] = None


class TwelveZXRenewalSettingsIn(BaseModel):
	enabled: StrictBool


class TwelveZXRenewalRunIn(BaseModel):
	interactive: StrictBool = False


class ModelKeyIn(BaseModel):
	base_url: str
	api_key: Optional[str]


class ChatRequestSettingsIn(BaseModel):
	enabled: bool
	expected_base_url: Optional[str] = None
	model: str = ''
	prompt: Optional[str] = None
	api_key: Optional[str] = None
	clear_api_key: bool = False


class ProbeIn(BaseModel):
	base_url: str


class BrowserLoginIn(BaseModel):
	headless: bool = False
	set_password: bool = True


class IdpCookiesIn(BaseModel):
	cookies: str
	verify: bool = True


class ProfileKeysIn(BaseModel):
	"""Which orphaned profiles to delete, as `<provider>/<name>` or a bare `<name>` for one
	from the old layout — the path relative to the profile root, either way."""

	keys: list[str]


WINDOW = re.compile(r'([01]?\d|2[0-3]):[0-5]\d')
# Avatar colour/shape are slugs whose meaning lives in frontend/src/avatar.ts. Checking
# only the shape keeps the palette in one place; an unknown slug falls back there, so the
# backend never has to learn a colour name to accept one.
AVATAR_SLUG = re.compile(r'[a-z]{2,16}')
DUPLICATE = '这个网站下已经有同名账号了；换个名称（名称也决定浏览器 profile，重名会共用同一个身份）'


def _check(payload: AccountIn) -> dict:
	fields = payload.model_dump(exclude_none=True)
	# PATCH semantics: omission preserves; explicit null clears a credential.
	if isinstance(payload, AccountPatch):
		for key in ('password', 'session', 'access_token'):
			if key in payload.model_fields_set:
				fields[key] = getattr(payload, key) or ''
	url = fields.get('base_url')
	if url is not None and not str(url).startswith(('http://', 'https://')):
		raise HTTPException(status_code=422, detail='base_url 必须以 http:// 或 https:// 开头')
	method = fields.get('login_method')
	if method is not None and method not in LOGIN_METHODS:
		raise HTTPException(status_code=422, detail=f'login_method 必须是 {LOGIN_METHODS} 之一')
	mechanism = fields.get('mechanism')
	if mechanism is not None and mechanism not in MECHANISMS:
		raise HTTPException(status_code=422, detail=f'签到方式必须是 {MECHANISMS} 之一')
	window = fields.get('checkin_after')
	if window and not WINDOW.fullmatch(str(window)):
		raise HTTPException(status_code=422, detail='每日开放时间要写成 HH:MM，例如 08:30')
	for key, label in (('avatar_color', '头像颜色'), ('avatar_shape', '头像样式')):
		value = fields.get(key)
		if value is not None and not AVATAR_SLUG.fullmatch(str(value)):
			raise HTTPException(status_code=422, detail=f'{label}要写成 2-16 位小写英文，例如 blue')
	return fields


def _check_login_settings(fields: dict, account=None) -> None:
	"""Apply site-specific login rules and validate optional password recovery."""
	login_method = fields.get('login_method', account.login_method if account else 'password')
	base_url = fields.get('base_url', account.base_url if account else '')
	if ninek.matches_site(base_url):
		if login_method not in ('password', 'access_token'):
			raise HTTPException(status_code=422, detail='NineK 仅支持账号密码或官网登录令牌')
		fields['auto_recover'] = False
		fields['mechanism'] = 'auto'
		return
	is_stellaisle = stellaisle.matches_site(base_url.rstrip('/'))
	if account and is_stellaisle != stellaisle.matches_site(account.base_url):
		# A site change discards the other site's credentials in AccountStore.update.
		account = None
	if is_stellaisle:
		if not fields.get('auto_recover'):
			return
		if login_method != 'password':
			raise HTTPException(status_code=422, detail='飓星自动恢复登录仅支持账号密码方式')
		username = fields.get('username', account.username if account else None)
		password = fields.get('password', account.password if account else None)
		if not (username or '').strip() or not password:
			raise HTTPException(status_code=422, detail='启用飓星自动恢复登录需要保存用户名或邮箱和密码')
		return
	enabled = fields.get('auto_recover', account.auto_recover if account else False)
	if not enabled:
		return
	if login_method != 'access_token':
		raise HTTPException(status_code=422, detail='自动恢复登录仅适用于访问令牌登录方式')
	username = fields.get('username', account.username if account else None)
	password = fields.get('password', account.password if account else None)
	if not username or not password:
		raise HTTPException(status_code=422, detail='启用自动恢复登录需要保存账号和密码')


def _pasted(fields: dict) -> Optional[list[newapi.PastedCredential]]:
	"""Read the `session` field as something a human pasted, and normalise it in place.

	Whatever shape it arrived in — a bare value, a `session=…` header, a whole exported cookie
	jar — the column stores the credential itself. Storing the JSON document instead is how a
	paste-format mistake ended up wearing the site's error message: it authenticates against
	nothing, and the site answers 凭据无效, which reads as an expired session.

	A paste with no credential in it is a 422 and nothing is written; a credential that turns
	out not to authenticate is not (that is `verify_credential`'s business, and ADR-0010 is the
	reason it cannot be an error — a WAF refuses good credentials too).
	"""
	raw = fields.get('session')
	if not raw:
		return None
	try:
		candidates = newapi.credentials_from_paste(raw)
	except ValueError as e:
		raise HTTPException(status_code=422, detail=str(e)) from None
	fields['session'] = candidates[0].value
	return candidates


def _account(account, store: AccountStore) -> dict:
	"""Only credential presence crosses the API; omitted edit fields preserve stored values."""
	body = asdict(account)
	for key in ('password', 'session', 'access_token'):
		body[f'has_{key}'] = bool(body.pop(key, None))
	body['has_chat_request_api_key'] = bool(body.pop('chat_request_api_key', None))
	from panel import luna_cards
	body['supports_lucky_cards'] = luna_cards.matches_site(account.base_url)
	body['supports_luna_pot'] = luna_pot.matches_site(account.base_url)
	body['supports_luna_lasso'] = luna_lasso.matches_site(account.base_url)
	gateway = chatflows.gateway_for(account.base_url)
	body['supports_chat_request'] = gateway is not None
	body['chat_request_site'] = gateway.name if gateway else None
	body['luna_pot_today_result'] = None
	body['luna_lasso_today_won'] = None
	if body['supports_luna_pot']:
		day = datetime.now(luna_pot.POT_TZ).date().isoformat()
		current, _ = store.luna_pot_rounds(account.id, day)
		body['luna_pot_today_result'] = current['result'] if current and current['day'] == day else None
		lasso_day, lasso_result = store.luna_lasso_auto_result(account.id)
		attempts = lasso_result.get('attempts') if lasso_result else None
		if lasso_day == day and isinstance(attempts, list) and attempts:
			body['luna_lasso_today_won'] = any(
				isinstance(attempt, dict) and attempt.get('success') is True
				for attempt in attempts
			)
	return AccountOut.model_validate(body).model_dump()


def _outcome(outcome: newapi.Outcome) -> dict:
	body = asdict(outcome)
	body.pop('session', None)  # never hand a session back to the browser
	body.pop('access_token', None)
	body['delta'] = outcome.delta
	body['gain'] = outcome.gain  # the site's own figure where it gave one, else the delta
	return body


def create_app(
	*,
	store: AccountStore,
	service: CheckInService,
	enable_scheduler: bool = False,
	dist_dir: Optional[Path] = None,
) -> FastAPI:
	"""Build the app. `dist_dir` serves the built SPA when given; API only when None.

	Every entry point passes a `dist_dir` that already exists (`sandbox.prepare()` returns
	None when the frontend was never built), so a missing directory is a caller bug rather
	than something to paper over here.
	"""

	@asynccontextmanager
	async def lifespan(_app: FastAPI):
		tasks = [
			asyncio.create_task(scheduler.loop(store, service)),
			asyncio.create_task(scheduler.chat_request_loop(store, service)),
			asyncio.create_task(announcements.loop(announcement_monitor)),
			asyncio.create_task(model_monitor.loop(models)),
			asyncio.create_task(twelvezx_renewal.loop(renewal_monitor)),
		] if enable_scheduler else []
		try:
			yield
		finally:
			for task in tasks:
				task.cancel()
			await asyncio.gather(*tasks, return_exceptions=True)
			await renewal_monitor.close()

	app = FastAPI(title='Check-in Panel', lifespan=lifespan)
	announcement_monitor = announcements.AnnouncementMonitor(store, service)
	models = model_monitor.ModelMonitor(store)
	renewal_monitor = twelvezx_renewal.RenewalMonitor(store)
	# Exact public origins explicitly configured by the operator also authorize their Host.
	# A proxy can preserve Host or forward to loopback; no forwarded header grants trust.
	allowed_origins = {item.strip().rstrip('/') for item in os.getenv('PANEL_ALLOWED_ORIGINS', '').split(',') if item.strip()}
	trusted_hosts = {'localhost', '127.0.0.1', '::1'}
	for origin in allowed_origins:
		parsed = urlsplit(origin)
		if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment or '*' in origin:
			raise ValueError('PANEL_ALLOWED_ORIGINS must contain exact http(s) origins')
		trusted_hosts.add(parsed.hostname)

	@app.middleware('http')
	async def browser_boundary(request: Request, call_next):
		try:
			host = urlsplit('//' + request.headers.get('host', ''))
			valid_host = host.hostname in trusted_hosts and not host.username and not host.password and not host.path and not host.query and not host.fragment
			_ = host.port  # Reject malformed ports as well.
		except ValueError:
			valid_host = False
		if not valid_host:
			return JSONResponse({'detail': 'Untrusted Host'}, status_code=400)
		if request.method not in ('GET', 'HEAD', 'OPTIONS'):
			origin = request.headers.get('origin')
			local_origin = f'{request.url.scheme}://{request.headers["host"]}'
			if request.headers.get('sec-fetch-site') == 'cross-site' or (origin is not None and origin not in allowed_origins and origin != local_origin):
				return JSONResponse({'detail': 'Cross-origin request refused'}, status_code=403)
		response = await call_next(request)
		if request.url.path.startswith('/api/'):
			response.headers['Cache-Control'] = 'no-store'
		return response

	def _require(account_id: int):
		account = store.get(account_id)
		if account is None:
			raise HTTPException(status_code=404, detail='Account not found')
		return account

	async def _with_credential(account_id: int, candidates, fields: dict) -> dict:
		"""The saved account, plus what its credential turned out to be worth.

		`credential` is null when this request carried none, so a caller that only sets a name
		sees the same thing it always did. When there is one it is checked here rather than in
		a route of its own: a JWT fork's refresh cookie is *spent* by the check and replaced,
		so the verification has to happen where the replacement can be stored in the same
		breath (`service.verify_credential`). A separate stateless route would either hand the
		rotated value back to the browser — which this API never does for a credential — or
		burn the credential and drop it.

		An **access token** counts as a pasted credential too, and it arrives in its own field
		rather than as a jar `_pasted` can read. Leaving it out meant the one credential a
		headless deployment is most likely to use was the only one saved unverified — wrong
		until tomorrow's failed run.
		"""
		account = _require(account_id)
		verify_ninek_password = (
			ninek.matches_site(account.base_url) and account.login_method == 'password'
			and bool(fields.get('password') or fields.get('username')) and account.has_password
		)
		if not candidates and not fields.get('access_token') and not verify_ninek_password:
			return {'account': _account(account, store), 'credential': None}
		try:
			check = await service.verify_credential(account_id, candidates)
		except Exception as e:  # a probe that failed must not lose the account that was saved
			check = CredentialCheck(False, reason=f'凭据没能验证：{newapi.why(e)}')
		body = asdict(check)
		body['warning'] = None if check.ok else check.reason
		return {'account': _account(_require(account_id), store), 'credential': body}

	@app.get('/api/accounts', response_model=list[AccountOut])
	def list_accounts():
		return [_account(a, store) for a in store.list()]

	@app.get('/api/model-monitor')
	def model_snapshot():
		return {**store.model_snapshot(), 'interval_minutes': model_monitor.TICK_S // 60 if enable_scheduler else None}

	@app.post('/api/model-monitor/check')
	async def check_models(payload: Optional[ModelCheckIn] = None):
		try:
			return await models.check_once(payload.base_url if payload else None)
		except LookupError:
			raise HTTPException(status_code=404, detail='站点已变更或删除') from None

	@app.put('/api/model-monitor/key')
	def set_model_key(payload: ModelKeyIn):
		try:
			if not store.set_model_key(payload.base_url, payload.api_key):
				raise HTTPException(status_code=404, detail='站点已变更或删除')
		except ValueError as exc:
			raise HTTPException(status_code=422, detail=str(exc)) from None
		return {'saved': True}

	@app.post('/api/model-monitor/read-all')
	def mark_all_models_read():
		return {'marked_read': store.mark_model_changes_read()}

	@app.get('/api/12zx-renewal')
	def twelvezx_renewal_snapshot():
		return renewal_monitor.snapshot(enabled=enable_scheduler)

	@app.post('/api/12zx-renewal/check')
	async def check_twelvezx_renewal():
		return await renewal_monitor.check_once()

	def _renewal_account(account_id: int):
		account = _require(account_id)
		if not account.enabled or not twelvezx_renewal.matches_site(account.base_url):
			raise HTTPException(status_code=400, detail='仅支持已启用的 12ZX 官方站点账号')
		return account

	@app.put('/api/12zx-renewal/{account_id}/settings')
	async def set_twelvezx_renewal(account_id: int, payload: TwelveZXRenewalSettingsIn):
		account = _renewal_account(account_id)
		if payload.enabled and not enable_scheduler:
			raise HTTPException(status_code=409, detail='面板调度已关闭，无法开启自动续期')
		if not store.set_renewal_enabled(account, payload.enabled):
			raise HTTPException(status_code=409, detail='账号已变更，请刷新重试')
		if payload.enabled:
			renewal_monitor.start(account, manual=False)
		else:
			await renewal_monitor.cancel_if_inactive(account_id)
		return {'enabled': payload.enabled}

	@app.post('/api/12zx-renewal/{account_id}/run')
	async def run_twelvezx_renewal(account_id: int, payload: Optional[TwelveZXRenewalRunIn] = None):
		if not renewal_monitor.start(
			_renewal_account(account_id), manual=True,
			interactive=payload.interactive if payload is not None else True,
		):
			raise HTTPException(status_code=409, detail='续期任务正在运行或账号已变更，请刷新查看')
		return {'started': True}

	@app.post('/api/model-monitor/{change_id}/read')
	def mark_model_read(change_id: int):
		if not store.mark_model_changes_read(change_id):
			raise HTTPException(status_code=404, detail='未找到模型变更记录')
		return {'marked_read': True}

	@app.get('/api/announcements')
	def list_announcements():
		return store.announcement_snapshot()

	@app.post('/api/announcements/check')
	async def check_announcements():
		return await announcement_monitor.check_once()

	@app.post('/api/announcements/read-all')
	def mark_all_announcements_read():
		return {'marked_read': store.mark_all_announcements_read()}

	@app.post('/api/announcements/{announcement_id}/read')
	def mark_announcement_read(announcement_id: int):
		if not store.mark_announcement_read(announcement_id):
			raise HTTPException(status_code=404, detail='Announcement not found')
		return {'marked_read': True}

	@app.post('/api/accounts', status_code=201, response_model=AccountSavedOut)
	async def create_account(payload: AccountIn):
		fields = _check(payload)
		_check_login_settings(fields)
		candidates = _pasted(fields)
		try:
			account = store.create(**fields)
		except sqlite3.IntegrityError:
			raise HTTPException(status_code=409, detail=DUPLICATE) from None
		return await _with_credential(account.id, candidates, fields)

	@app.get('/api/accounts/{account_id}', response_model=AccountOut)
	def get_account(account_id: int):
		return _account(_require(account_id), store)

	@app.put('/api/accounts/{account_id}', response_model=AccountSavedOut)
	async def update_account(account_id: int, payload: AccountPatch):
		before = _require(account_id)
		fields = _check(payload)
		_check_login_settings(fields, before)
		candidates = _pasted(fields)
		# Verifying costs something on a JWT fork: the check *spends* the refresh cookie and
		# rotates it, which logs out everyone else holding that value — including the owner's
		# own browser. The UI now omits unchanged credentials, but older clients and CLI callers
		# can still explicitly resubmit the same value. Do not burn a rotation for that rename.
		# Only a changed credential is worth checking; `checkable` therefore
		# carries what this request *changed*, while `fields` still carries everything to store.
		checkable = dict(fields)
		if candidates and fields.get('session') == before.session:
			candidates = None
		if checkable.get('access_token') == before.access_token:
			checkable.pop('access_token', None)
		if checkable.get('username') == before.username:
			checkable.pop('username', None)
		try:
			store.update(account_id, **fields)
		except sqlite3.IntegrityError:
			raise HTTPException(status_code=409, detail=DUPLICATE) from None
		return await _with_credential(account_id, candidates, checkable)

	@app.delete('/api/accounts/{account_id}')
	def delete_account(account_id: int, forget_profile: bool = True):
		"""Delete an account, and by default its browser profile.

		A query flag rather than a body, because DELETE bodies are not reliably carried, and
		defaulting to true rather than false because of what the profile holds: the IdP
		session, i.e. the whole forum or GitHub login. Leaving it behind is how a deleted
		account's credential stayed on disk with nothing naming the directory.

		No longer 204: the answer says whether a profile was really removed, which is the one
		thing the caller cannot work out for itself.
		"""
		_require(account_id)
		return {'profile_removed': service.delete(account_id, forget_profile=forget_profile)}

	@app.get('/api/profiles/orphans')
	def orphan_profiles():
		"""Browser profiles on disk that no account claims — a rename or an old layout leaves
		these behind, and each one may still hold a live IdP session."""
		found = service.orphan_profiles()
		return {
			'profiles': [
				{'key': o.key, 'name': o.name, 'provider': o.provider, 'bytes': o.bytes, 'old_layout': o.old_layout}
				for o in found
			],
			'bytes': sum(o.bytes for o in found),
		}

	@app.post('/api/profiles/orphans/delete')
	def delete_orphan_profiles(payload: ProfileKeysIn):
		"""Delete the listed orphans. Takes keys from the listing above rather than deleting
		everything unclaimed, so the owner's decision is what runs and not a re-derivation of
		it; anything that stopped being an orphan meanwhile is skipped."""
		return {'removed': service.delete_orphan_profiles(payload.keys)}

	@app.post('/api/accounts/{account_id}/check-in')
	async def check_in(account_id: int):
		_require(account_id)
		return _outcome(await service.check_in(account_id, interactive=True))

	@app.post('/api/accounts/{account_id}/refresh-balance')
	async def refresh_balance(account_id: int):
		_require(account_id)
		return asdict(await service.refresh_balance(account_id))

	@app.post('/api/accounts/{account_id}/lucky-cards')
	async def lucky_cards(account_id: int, payload: LuckyCardsIn):
		_require(account_id)
		if not re.fullmatch(r'[A-Za-z0-9_+./-]{1,64}', payload.timezone):
			raise HTTPException(status_code=422, detail='timezone 格式无效')
		return await service.lucky_cards(
			account_id,
			timezone=payload.timezone,
			forum_title=payload.forum_title,
			forum_content=payload.forum_content,
		)

	def _pot_account(account_id: int):
		account = _require(account_id)
		if not luna_pot.matches_site(account.base_url):
			raise HTTPException(status_code=422, detail='聚宝盆仅适用于露娜官网账号')
		return account

	@app.get('/api/accounts/{account_id}/luna-pot')
	async def luna_pot_status(account_id: int):
		_pot_account(account_id)
		return await service.luna_pot(account_id)

	@app.put('/api/accounts/{account_id}/luna-pot')
	async def luna_pot_settings(account_id: int, payload: LunaPotSettingsIn):
		account = _pot_account(account_id)
		if not store.set_luna_pot_enabled(account_id, payload.enabled):
			raise HTTPException(status_code=409, detail='账号已变更，请重新打开聚宝盆')
		if payload.enabled and account.enabled and not account.luna_pot_enabled:
			return await service.luna_pot(account_id, auto_enter=True)
		return {'enabled': payload.enabled}

	def _luna_lasso_account(account_id: int):
		account = _require(account_id)
		if not luna_lasso.matches_site(account.base_url):
			raise HTTPException(status_code=422, detail='套牛功能仅适用于露娜官网账号')
		return account

	@app.get('/api/accounts/{account_id}/luna-lasso')
	async def luna_lasso_status(account_id: int):
		_luna_lasso_account(account_id)
		return await service.luna_lasso(account_id)

	@app.put('/api/accounts/{account_id}/luna-lasso')
	async def luna_lasso_settings(account_id: int, payload: LunaLassoSettingsIn):
		account = _luna_lasso_account(account_id)
		if payload.retry_failed:
			if not payload.enabled or not account.enabled or not account.luna_lasso_enabled:
				raise HTTPException(status_code=409, detail='账号或每日自动套牛已关闭，未启动新局')
			return await service.luna_lasso(account_id, auto_play=True, retry_failed=True)
		if not store.set_luna_lasso_enabled(account_id, payload.enabled):
			raise HTTPException(status_code=409, detail='账号已变更，请重新打开套牛设置')
		if payload.enabled and account.enabled and not account.luna_lasso_enabled:
			return await service.luna_lasso(account_id, auto_play=True)
		return {'enabled': payload.enabled}

	@app.put('/api/accounts/{account_id}/lucky-card-settings', response_model=AccountOut)
	def lucky_card_settings(account_id: int, payload: LuckyCardSettingsIn):
		account = _require(account_id)
		from panel import luna_cards
		if not luna_cards.matches_site(account.base_url):
			raise HTTPException(status_code=422, detail='留言设置目前仅适用于 freeapi.site')
		title, content = payload.title.strip(), payload.content.strip()
		if payload.enabled or title or content:
			try:
				validated = luna_cards.validate_forum_text(title, content)
			except ValueError as exc:
				raise HTTPException(status_code=422, detail=str(exc)) from None
			if validated is None and payload.enabled:
				raise HTTPException(status_code=422, detail='启用论坛留言需要填写标题和正文')
			if validated is not None:
				title, content = validated
		auto_draw_enabled = (
			account.lucky_auto_draw_enabled
			if payload.auto_draw_enabled is None
			else payload.auto_draw_enabled
		)
		timezone = account.lucky_timezone if payload.timezone is None else payload.timezone.strip()
		if len(timezone) > 128:
			raise HTTPException(status_code=422, detail='时区名称无效')
		try:
			ZoneInfo(timezone)
		except (ZoneInfoNotFoundError, ValueError):
			raise HTTPException(status_code=422, detail='请使用有效的 IANA 时区名称') from None
		store.update_lucky_card_settings(
			account_id,
			enabled=payload.enabled,
			title=title,
			content=content,
			auto_draw_enabled=auto_draw_enabled,
			timezone=timezone,
		)
		return _account(_require(account_id), store)

	@app.post('/api/accounts/{account_id}/chat-request-models')
	async def chat_request_models(account_id: int, payload: ChatRequestModelsIn):
		account = _require(account_id)
		if payload.expected_base_url is not None and payload.expected_base_url != account.base_url:
			raise HTTPException(status_code=409, detail='站点已变更，请重新打开自动请求设置')
		gateway = chatflows.gateway_for(account.base_url)
		if gateway is None:
			raise HTTPException(status_code=422, detail=chatflows.UNSUPPORTED_SITE)
		api_key = (payload.api_key or account.chat_request_api_key or '').strip()
		if not api_key:
			raise HTTPException(status_code=422, detail=f'请先填写 {gateway.name} 模型 API Key')
		if api_key == (account.access_token or '').strip():
			raise HTTPException(status_code=422, detail='请使用中转站的模型 API Key，官网登录令牌仅用于账号操作')
		try:
			return {'models': await chatflows.list_models(account.base_url, api_key)}
		except ValueError as exc:
			raise HTTPException(status_code=422, detail=str(exc)) from None
		except RuntimeError as exc:
			raise HTTPException(status_code=502, detail=str(exc)) from None
		except Exception as exc:
			raise HTTPException(status_code=502, detail=f'无法读取模型列表（{type(exc).__name__}）') from None

	@app.put('/api/accounts/{account_id}/chat-request-settings', response_model=AccountOut)
	def chat_request_settings(account_id: int, payload: ChatRequestSettingsIn):
		account = _require(account_id)
		if payload.expected_base_url is not None and payload.expected_base_url != account.base_url:
			raise HTTPException(status_code=409, detail='站点已变更，请重新打开自动请求设置')
		if not chatflows.matches_site(account.base_url):
			raise HTTPException(status_code=422, detail=chatflows.UNSUPPORTED_SITE)
		model = payload.model.strip()
		prompt = (account.chat_request_prompt if payload.prompt is None else payload.prompt).strip()
		if len(model) > 256 or any(ord(char) < 32 for char in model):
			raise HTTPException(status_code=422, detail='模型名称无效')
		if not prompt or len(prompt) > 20000:
			raise HTTPException(status_code=422, detail='请求内容需要填写，且不能超过 20000 个字符')
		try:
			updated = store.update_chat_request_settings(
				account_id,
				expected_base_url=account.base_url,
				enabled=payload.enabled,
				model=model,
				prompt=prompt,
				api_key=payload.api_key,
				clear_api_key=payload.clear_api_key,
			)
		except ValueError as exc:
			raise HTTPException(status_code=422, detail=str(exc)) from None
		if not updated:
			raise HTTPException(status_code=404, detail='账号已删除或站点已变更')
		return _account(_require(account_id), store)

	@app.post('/api/accounts/{account_id}/chat-request-retry', response_model=AccountOut)
	async def chat_request_retry(account_id: int):
		"""Run one failed automatic request immediately, bypassing its backoff timer."""
		account = _require(account_id)
		if not chatflows.matches_site(account.base_url):
			raise HTTPException(status_code=422, detail=chatflows.UNSUPPORTED_SITE)
		reserved = store.reserve_chat_request_retry(account_id)
		if reserved is None:
			latest = _require(account_id)
			if latest.chat_request_status == 'pending':
				raise HTTPException(status_code=409, detail='最近一次请求仍在执行，请稍后刷新结果')
			if latest.chat_request_status != 'failed':
				raise HTTPException(status_code=409, detail='只有最近一次请求失败时才能手动重试')
			if not latest.enabled or not latest.chat_request_enabled:
				raise HTTPException(status_code=409, detail='请先启用账号和自动请求')
			raise HTTPException(status_code=409, detail='请求当前无法重试，请刷新后再试')
		try:
			result = await service.chat_request(reserved)
		except Exception as exc:
			result = chatflows.ChatCompletionResult(False, error=f'手动请求异常（{type(exc).__name__}）')
		store.record_chat_request_result(
			account_id,
			expected_attempt_at=reserved.chat_request_last_attempt_at,
			success=result.success,
			error=result.error,
			response_id=result.response_id,
			model=result.model,
			fallback_used=result.fallback_used,
		)
		return _account(_require(account_id), store)

	@app.post('/api/check-in')
	async def check_in_many(payload: IdsIn):
		results = await service.check_in_many(payload.account_ids)
		return {str(k): _outcome(v) for k, v in results.items()}

	@app.post('/api/probe')
	async def probe(payload: ProbeIn):
		_check(AccountIn(name='probe', base_url=payload.base_url))
		try:
			info = await service.probe(payload.base_url)
		except Exception as e:
			raise HTTPException(status_code=502, detail=newapi.why(e)) from e
		return {**asdict(info), 'mechanism': info.mechanism}

	@app.post('/api/accounts/{account_id}/bootstrap')
	async def bootstrap(account_id: int):
		_require(account_id)
		try:
			username = await service.bootstrap(account_id)
		except Exception as e:
			raise HTTPException(status_code=400, detail=str(e)) from e
		return {'username': username}

	@app.post('/api/accounts/{account_id}/browser-login')
	async def browser_login(account_id: int, payload: BrowserLoginIn):
		"""Drive a real browser through the account's OAuth provider and keep the
		session. With `set_password` it also tries to trade that session for a
		password, which retires the browser for good — forks that verify
		`original_password` refuse, and the account stays on the browser path
		(ADR-0009)."""
		account = _require(account_id)
		from panel import penguin
		if penguin.matches_site(account.base_url):
			result = await service.penguin_browser_login(account_id, headless=payload.headless)
			if not result.ok:
				raise HTTPException(status_code=400, detail=result.reason or '企鹅站浏览器登录未完成。')
			return {'session_stored': True, 'username': result.username, 'warning': None}
		from panel import sub2api_calendar
		if account.login_method == 'github' and sub2api_calendar.is_hiyo_site(account.base_url):
			result = await service.hiyo_browser_login(account_id)
			if not result.ok:
				raise HTTPException(status_code=400, detail=result.reason or 'Hiyo Free GitHub 授权未完成。')
			return {'session_stored': True, 'username': result.username, 'warning': None}
		try:
			# Imported inside the try because it is not always importable: the container
			# image and a browser-less install have no cloakbrowser, and an ImportError out
			# here is a 500 that says nothing. Inside, it is a 400 that names the cause.
			from panel.browser_login import browser_login as run_browser_login

			result = await run_browser_login(
				base_url=account.base_url,
				provider=account.login_method,
				account_name=account.name,
				headless=payload.headless,
			)
		except Exception as e:
			raise HTTPException(status_code=409 if isinstance(e, ProfileBusyError) else 400, detail=newapi.why(e)) from e
		store.update(account_id, session=result.credential, api_user=result.user.get('id'), access_token=result.access_token or '')
		# The credential just changed, so the stored result describes a run made with the old
		# one — leaving it makes the list show 「refresh 凭据已失效」 beside an account that has
		# since logged in fine. Back to unknown, not to success: no check-in happened here, and
		# only a real run may claim one.
		store.reset_result(account_id)
		username = None
		if payload.set_password:
			try:
				username = await service.bootstrap(account_id)
			except Exception as e:
				return {'session_stored': True, 'username': None, 'warning': str(e)}
		return {'session_stored': True, 'username': username}

	@app.post('/api/accounts/{account_id}/idp-cookies')
	async def idp_cookies(account_id: int, payload: IdpCookiesIn):
		"""Load an exported IdP session into this account's browser profile.

		The server-deployment path for an OAuth-only account. Its site session is renewed
		every day by a headless OAuth hop, but the IdP session that hop renews *from*
		normally arrives through one visible window (ADR-0009) — which a headless box cannot
		offer. This supplies it as cookie values instead, and `verify` proves on the spot that
		the hop now completes, rather than leaving it to be discovered tomorrow.

		Note what crosses this API: an IdP session cookie is the whole account at
		linux.do or github.com, and the panel has no auth layer (ADR-0003). The cookies
		are written into the profile and **not** stored by the panel — the profile is where
		that secret already lives after any ordinary browser login.
		"""
		_require(account_id)
		try:
			# Imported inside the try for the same reason as browser-login above: a
			# browser-less install has no cloakbrowser, and an ImportError out here is a 500
			# that says nothing.
			result = await service.inject_idp_cookies(account_id, payload.cookies, verify=payload.verify)
		except ValueError as e:  # not a cookie jar, or the wrong provider — nothing was touched
			raise HTTPException(status_code=422, detail=str(e)) from None
		except Exception as e:
			raise HTTPException(status_code=409 if isinstance(e, ProfileBusyError) else 400, detail=newapi.why(e)) from e
		# The site session the verification won is already stored; it must not travel back.
		# This API never hands a credential to the browser, and the caller has no use for it.
		return {k: v for k, v in asdict(result).items() if k not in ('credential', 'access_token')}

	@app.get('/api/promos')
	async def promos():
		"""The one promo card to show right now, or none.

		A promotion is never worth a failure: an unreachable manifest, a broken one, or a
		state write that did not land all answer 200 with `card: null` rather than making
		the panel look broken. Targeting happens here, from the local database — the manifest
		fetch itself learns nothing about this install (panel/promo.py)."""
		try:
			cards = await promo.cards()
			if not cards:
				return {'card': None}
			accounts = store.list()
			state = store.promo_state()
			card = promo.pick(
				cards,
				hosts=promo.hosts_of(accounts),
				panel_age_h=promo.panel_age_h(accounts),
				account_count=len(accounts),
				state=state,
			)
			if card is None:
				return {'card': None}
			# The sticker is read before the impression is written: promo_seen() creates the row
			# whose first_seen_at decides whether this card is still new.
			seen = state.get(card.id)
			if promo.due_for_impression(seen):
				store.promo_seen(card.id)
			return {'card': card.payload(sticker=promo.sticker_for(seen))}
		except Exception as e:
			print(f'[PROMO] /api/promos 失败：{type(e).__name__}: {e}')
			return {'card': None}

	@app.post('/api/promos/{promo_id}/dismiss', status_code=204)
	def dismiss_promo(promo_id: str):
		"""Closed for good, until the card's own cooldown expires. The id is capped because
		it comes back from the browser and each distinct value is a row."""
		store.promo_dismiss(promo_id[:64])

	@app.get('/api/health')
	def health():
		"""Liveness for a container healthcheck. Static on purpose.

		A healthcheck runs unauthenticated every few seconds and its URL ends up in
		`docker inspect`, image metadata and logs, so this route must never read an
		account — `/api/accounts` returns credentials in the clear (ADR-0003).
		"""
		return {'status': 'ok', 'scheduler': enable_scheduler}

	if dist_dir is not None:
		app.mount('/assets', StaticFiles(directory=dist_dir / 'assets'), name='assets')

		@app.get('/')
		def index():
			return FileResponse(dist_dir / 'index.html')

		@app.get('/accounts/{path:path}')
		def spa_fallback(path: str):
			return FileResponse(dist_dir / 'index.html')

	return app
