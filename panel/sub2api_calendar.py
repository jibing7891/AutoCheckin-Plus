"""Standalone calendars and dashboard check-in buttons using the site's Sub2API login."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from panel import sub2api
from panel.newapi import Login, Outcome

STATUS_PATH = '/api/checkin/status'
CLAIM_PATH = '/api/checkin'
DASHBOARD_PATH = f'{sub2api.API}/user/checkin'
HIYO_PATH = f'{sub2api.API}/checkin'
REDEEM_CHECKIN_PATH = f'{sub2api.API}/redeem/checkin'
BEIJING = ZoneInfo('Asia/Shanghai')


def redeem_checkin_params() -> dict:
	"""Match the site's daily check-in page request for the current Beijing month."""
	return {'month': datetime.now(BEIJING).strftime('%Y-%m'), 'page': 1, 'page_size': 20}


class _SiteError(ValueError):
	"""An error message that can be displayed safely in the panel."""


def is_https_root(base_url: str) -> bool:
	if not isinstance(base_url, str) or any(c in base_url for c in '@?#\\%') or any(
		c.isspace() or ord(c) < 32 or ord(c) == 127 for c in base_url
	):
		return False
	try:
		url = urlsplit(base_url)
		if url.scheme != 'https' or not url.hostname or url.path not in ('', '/') or url.port == 0:
			return False
		host = url.hostname.encode('idna').decode('ascii')
		if ':' in host:
			# urlsplit validates bracketed IPv6 addresses. Disallow trailing junk after ']'.
			return re.fullmatch(r'\[[0-9a-fA-F:.]+\](?::[0-9]+)?', url.netloc) is not None
		label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
		return (not url.netloc.endswith(':') and len(host.rstrip('.')) <= 253
		        and re.fullmatch(rf'{label}(?:\.{label})*\.?', host, re.I) is not None)
	except (ValueError, UnicodeError):
		return False


def dashboard_path(base_url: str) -> str:
	if is_https_root(base_url):
		url = urlsplit(base_url)
		if url.hostname == 'free.hiyo.top' and url.port in (None, 443):
			return HIYO_PATH
	return DASHBOARD_PATH


def is_hiyo_site(base_url: str) -> bool:
	return is_https_root(base_url) and dashboard_path(base_url) == HIYO_PATH


def _hiyo_status(data: dict) -> dict:
	# Hiyo uses the same button for the daily check-in and extra spending rewards.
	# can_claim alone can still be true after the daily reward was collected.
	if not all(type(data.get(key)) is bool for key in ('daily_claimed', 'daily_available', 'can_claim')):
		raise _SiteError('Hiyo Free 未返回有效的每日签到状态')
	return {
		**data,
		'claimed_today': data['daily_claimed'],
		'can_checkin': data['can_claim'] and data['daily_available'],
	}


def _accepted(response: httpx.Response) -> dict | None:
	body = sub2api._json(response)
	code, data = body.get('code'), body.get('data')
	if response.is_success and type(code) is int and code == 0 and isinstance(data, dict):
		return data
	return None


def _guard(response: httpx.Response) -> None:
	if response.is_redirect:
		raise _SiteError('站点接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise _SiteError('站点要求在官网完成人机验证')


async def _read_status(
	client: httpx.AsyncClient,
	token: str,
	dashboard: bool,
	*,
	status_path: str | None = None,
	status_params: dict | None = None,
	redeem_checkin: bool = False,
) -> dict | None:
	response = await client.get(
		status_path or (DASHBOARD_PATH if dashboard else STATUS_PATH),
		params=status_params,
		headers={'Authorization': f'Bearer {token}'},
		follow_redirects=False,
	)
	_guard(response)
	if response.status_code == 401:
		return None
	data = _accepted(response)
	if data is None:
		raise _SiteError(f'站点未返回有效的签到状态（HTTP {response.status_code}）')
	if status_path == HIYO_PATH:
		data = _hiyo_status(data)
	checked_in = data.get('checked_in') if redeem_checkin else (
		data.get('claimed_today') if dashboard else data.get('checked_in_today')
	)
	if type(checked_in) is not bool:
		checked_in = data.get('checked_in_today') if dashboard else data.get('checked_in')
	if type(checked_in) is not bool:
		raise _SiteError('站点返回的签到状态缺少签到标记')
	if dashboard or redeem_checkin:
		data = {
			**data,
			'checked_in': checked_in,
			'can_checkin': data.get('can_checkin', not checked_in),
		}
		if redeem_checkin:
			data['period_key'] = data.get('date')
			# 大肥鱼的兑换页没有单独的开关，未签到时仅在今日奖励大于零时开放。
			if 'enabled' not in data and response.url.copy_with(query=None) == f'https://apikey.casa{REDEEM_CHECKIN_PATH}':
				reward = data.get('reward')
				if type(reward) not in (int, float) or not math.isfinite(reward):
					raise _SiteError('大肥鱼返回的每日签到奖励无效')
				data['enabled'] = reward > 0
	else:
		# Some custom calendars have no separate feature toggle. A valid authenticated
		# status response means the calendar is active unless the site explicitly says
		# otherwise.
		data = {**data, 'enabled': data.get('enabled', True), 'checked_in': checked_in}
	if type(data.get('enabled')) is not bool:
		raise _SiteError('站点返回的签到状态包含无效的启用标记')
	if not all(type(data.get(key)) is bool for key in ('enabled', 'checked_in', 'can_checkin')):
		raise _SiteError('站点返回的签到状态缺少签到标记')
	if (not dashboard or 'period_key' in data) and not (isinstance(data.get('period_key'), str) and data['period_key']):
		raise _SiteError('站点返回的签到状态缺少当天日期或签到标记')
	if redeem_checkin and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', data['period_key']):
		raise _SiteError('站点返回的签到日期格式无效')
	return data


async def verify_access_token(base_url: str, token: str, *, dashboard: bool = False) -> bool:
	if not is_https_root(base_url) or not isinstance(token, str) or not token.strip():
		return False
	try:
		async with sub2api._client(base_url) as client:
			path = dashboard_path(base_url) if dashboard else None
			return await _read_status(client, token, dashboard, status_path=path) is not None
	except (httpx.HTTPError, ValueError):
		return False


async def _read_balance(client: httpx.AsyncClient, token: str) -> float | None:
	profile = await _read_profile(client, token)
	if profile is None:
		return None
	balance = profile.get('balance')
	return float(balance) if type(balance) in (int, float) and math.isfinite(balance) else None


async def _read_profile(client: httpx.AsyncClient, token: str) -> dict | None:
	"""Read the authenticated identity and balance payload without performing a claim."""
	try:
		response = await client.get(
			f'{sub2api.API}/auth/me', headers={'Authorization': f'Bearer {token}'}, follow_redirects=False,
		)
		_guard(response)
		return _accepted(response)
	except (httpx.HTTPError, ValueError):
		return None


async def read_identity(base_url: str, token: str) -> dict | None:
	if not is_https_root(base_url) or not isinstance(token, str) or not token.strip():
		return None
	try:
		async with sub2api._client(base_url) as client:
			return await _read_profile(client, token)
	except (httpx.HTTPError, ValueError):
		return None


def identity_error(login: Login, profile: dict | None) -> str | None:
	"""Reject a Hiyo token that does not identify the account saved in the panel."""
	if not isinstance(profile, dict):
		return 'Hiyo Free 未能读取登录账号身份，请重新完成 GitHub 授权'
	user = profile.get('user') if isinstance(profile.get('user'), dict) else profile
	user_id = user.get('id') or profile.get('user_id')
	if user_id is not None:
		user_id = str(user_id)
	if not user_id:
		identity_match = sub2api._login_identity_match(login.username, profile)
		if identity_match is not True:
			return 'Hiyo Free 未返回可核对的账号 ID 或邮箱，请重新完成 GitHub 授权'
	if login.api_user and (not user_id or str(login.api_user) != user_id):
		identity_match = sub2api._login_identity_match(login.username, profile)
		if identity_match is not True:
			return 'Hiyo Free 当前授权账号与已保存账号不一致，请重新核对 GitHub 授权'
	if login.username:
		identity_match = sub2api._login_identity_match(login.username, profile)
		if identity_match is False:
			return 'Hiyo Free 当前授权邮箱或用户名与已保存账号不一致'
		if identity_match is None and not (login.api_user and user_id and str(login.api_user) == user_id):
			return 'Hiyo Free 未返回可核对的邮箱或用户名，请清空可选身份字段后重试'
	return None


async def account_balance(base_url: str, token: str | None) -> float | None:
	if not is_https_root(base_url) or not token:
		return None
	async with sub2api._client(base_url) as client:
		return await _read_balance(client, token)


async def read_balance(login: Login) -> Outcome:
	"""Read `/auth/me`, refreshing saved credentials when needed, without claiming check-in."""
	credentials = Outcome(False, access_token=login.access_token, session=login.session, api_user=login.api_user)
	if not is_https_root(login.base_url):
		return replace(credentials, error='余额查询需要网站的 HTTPS 根地址')
	is_hiyo = dashboard_path(login.base_url) == HIYO_PATH
	try:
		async with sub2api._client(login.base_url) as client:
			if credentials.access_token:
				profile = await _read_profile(client, credentials.access_token) if is_hiyo else None
				if is_hiyo:
					identity = identity_error(login, profile)
					if identity:
						return replace(credentials, error=identity)
					user = profile.get('user') if isinstance(profile.get('user'), dict) else profile
					user_id = user.get('id') or profile.get('user_id')
					if user_id is not None:
						credentials.api_user = str(user_id)
					credentials.username = user.get('username') or user.get('email')
					balance = profile.get('balance')
					quota = float(balance) if type(balance) in (int, float) and math.isfinite(balance) else None
				else:
					quota = await _read_balance(client, credentials.access_token)
				if quota is not None:
					return replace(credentials, success=True, after_quota=quota)

			if credentials.session:
				response = await client.post(
					f'{sub2api.API}/auth/refresh',
					json={'refresh_token': credentials.session},
					follow_redirects=False,
				)
				_guard(response)
				if response.status_code != 401:
					fresh = _accepted(response)
					if fresh is None:
						return replace(credentials, error=f'站点刷新登录状态失败（HTTP {response.status_code}）')
					if is_hiyo:
						try:
							sub2api._validate_login_identity(login.username, fresh)
						except ValueError as exc:
							return replace(credentials, error=str(exc))
					_adopt(
						credentials, fresh,
						expected_username=login.username if is_hiyo else None,
					)
					profile = await _read_profile(client, credentials.access_token) if is_hiyo else None
					if is_hiyo:
						identity = identity_error(login, profile)
						if identity:
							return replace(credentials, error=identity)
						user = profile.get('user') if isinstance(profile.get('user'), dict) else profile
						user_id = user.get('id') or profile.get('user_id')
						if user_id is not None:
							credentials.api_user = str(user_id)
						credentials.username = user.get('username') or user.get('email')
						balance = profile.get('balance')
						quota = float(balance) if type(balance) in (int, float) and math.isfinite(balance) else None
					else:
						quota = await _read_balance(client, credentials.access_token)
					if quota is not None:
						return replace(credentials, success=True, after_quota=quota)

			if (login.login_method == 'password' or (login.login_method == 'access_token' and login.auto_recover)) and login.username and login.password:
				try:
					fresh = await sub2api.login_with_password(login, browser_fallback=login.auto_recover)
				except ValueError as exc:
					return replace(credentials, error=str(exc))
				except Exception as exc:
					return replace(credentials, error=f'自动恢复登录失败：{exc}')
				_adopt(
					credentials, fresh, clear_missing_refresh=True,
					expected_username=login.username,
				)
				quota = await _read_balance(client, credentials.access_token)
				if quota is not None:
					return replace(credentials, success=True, after_quota=quota)
	except httpx.HTTPError:
		return replace(credentials, error='无法连接站点，请稍后再试')
	except _SiteError as exc:
		return replace(credentials, error=str(exc))
	return replace(credentials, error='站点未能返回账户余额，请检查登录令牌')


def _adopt(
	credentials: Outcome,
	data: dict,
	*,
	clear_missing_refresh: bool = False,
	expected_username: Optional[str] = None,
) -> None:
	try:
		sub2api.adopt_login_credentials(
			credentials, data, clear_missing_refresh=clear_missing_refresh,
			expected_username=expected_username,
		)
	except ValueError as exc:
		raise _SiteError(str(exc)) from exc



async def _authenticated_status(
	client: httpx.AsyncClient,
	login: Login,
	credentials: Outcome,
	dashboard: bool,
	*,
	status_path: str | None = None,
	status_params: dict | None = None,
	redeem_checkin: bool = False,
) -> dict:
	if credentials.access_token:
		status = await _read_status(
			client, credentials.access_token, dashboard, status_path=status_path,
			status_params=status_params, redeem_checkin=redeem_checkin,
		)
		if status is not None:
			return status
	if credentials.session:
		response = await client.post(
			f'{sub2api.API}/auth/refresh', json={'refresh_token': credentials.session}, follow_redirects=False,
		)
		_guard(response)
		if response.status_code != 401:
			fresh = _accepted(response)
			if fresh is None:
				raise _SiteError(f'站点刷新登录状态失败（HTTP {response.status_code}）')
			if status_path == HIYO_PATH:
				try:
					sub2api._validate_login_identity(login.username, fresh)
				except ValueError as exc:
					raise _SiteError(str(exc)) from exc
			_adopt(
				credentials, fresh,
				expected_username=login.username if status_path == HIYO_PATH else None,
			)
			status = await _read_status(
				client, credentials.access_token, dashboard, status_path=status_path,
				status_params=status_params, redeem_checkin=redeem_checkin,
			)
			if status is not None:
				return status
	can_relogin = login.login_method == 'password' or (
		login.login_method == 'access_token' and login.auto_recover
	)
	if not can_relogin or not (login.username and login.password):
		raise _SiteError('站点登录状态已过期，请更新登录凭据')
	try:
		fresh = await sub2api.login_with_password(login, browser_fallback=login.auto_recover)
	except ValueError as exc:
		if 'HTTP 401' in str(exc):
			raise _SiteError('站点拒绝了登录凭据，请核对邮箱和密码（HTTP 401）') from exc
		raise _SiteError('站点未允许本次密码登录，请在官网确认是否需要额外验证') from exc
	except Exception as exc:
		raise _SiteError(f'自动恢复登录失败：{exc}') from exc
	_adopt(
		credentials, fresh, clear_missing_refresh=True, expected_username=login.username,
	)
	status = await _read_status(
		client, credentials.access_token, dashboard, status_path=status_path,
		status_params=status_params, redeem_checkin=redeem_checkin,
	)
	if status is None:
		raise _SiteError('站点拒绝了新登录令牌，请到官网确认账号状态')
	return status


async def _claim(
	client: httpx.AsyncClient,
	status: dict,
	credentials: Outcome,
	dashboard: bool,
	*,
	status_path: str | None = None,
	claim_path: str | None = None,
	status_params: dict | None = None,
	redeem_checkin: bool = False,
) -> Outcome:
	# A timeout after a POST can mean the credit was granted. Only reread the calendar.
	granted = None
	try:
		response = await client.post(
			claim_path or (DASHBOARD_PATH if dashboard else CLAIM_PATH),
			json={} if claim_path == HIYO_PATH else None,
			headers={'Authorization': f'Bearer {credentials.access_token}'},
			follow_redirects=False,
		)
		_guard(response)
		already_claimed = dashboard and sub2api._json(response).get('reason') == 'CHECKIN_ALREADY_CLAIMED'
		if response.is_client_error and response.status_code not in (408, 409) and not already_claimed:
			raise _SiteError(f'站点拒绝了本次签到（HTTP {response.status_code}）')
		granted = _accepted(response)
	except httpx.RequestError:
		pass
	try:
		confirmed = await _read_status(
			client, credentials.access_token, dashboard, status_path=status_path,
			status_params=status_params, redeem_checkin=redeem_checkin,
		)
	except (httpx.HTTPError, ValueError):
		confirmed = None
	if not confirmed or not confirmed['checked_in'] or confirmed.get('period_key') != status.get('period_key'):
		return replace(credentials, error='已尝试提交签到，官网尚未确认当天的签到记录')
	# An existing record confirms today's check-in even if we cannot attribute it to this run.
	receipt_status = granted.get('status') if granted is not None and dashboard else None
	if dashboard and isinstance(receipt_status, dict):
		receipt_checked = receipt_status.get('daily_claimed' if claim_path == HIYO_PATH else 'claimed_today')
		if type(receipt_checked) is not bool:
			receipt_checked = receipt_status.get('checked_in_today')
		if type(receipt_checked) is bool:
			granted = granted if receipt_checked else None
	if granted is None:
		return replace(credentials, success=True, checked_in=False)
	amount = granted.get('amount')
	if type(amount) not in (int, float):
		amount = granted.get('reward')
	reward = amount if type(amount) in (int, float) and math.isfinite(amount) and amount >= 0 else None
	return replace(credentials, success=True, checked_in=True, awarded=reward)


async def check_in(
	login: Login,
	*,
	dashboard: bool = False,
	redeem_checkin: bool = False,
	turnstile_enabled: bool = False,
) -> Outcome:
	if not is_https_root(login.base_url):
		return Outcome(False, error='签到日历需要网站的 HTTPS 根地址')
	credentials = Outcome(False, access_token=login.access_token, session=login.session, api_user=login.api_user)
	status_path = dashboard_path(login.base_url) if dashboard else None
	if redeem_checkin:
		status_path = REDEEM_CHECKIN_PATH
	status_params = redeem_checkin_params() if redeem_checkin else None
	uses_dashboard_status = dashboard or redeem_checkin
	try:
		async with sub2api._client(login.base_url) as client:
			status = await _authenticated_status(
				client, login, credentials, uses_dashboard_status,
				status_path=status_path, status_params=status_params,
				redeem_checkin=redeem_checkin,
			)
			if status_path == HIYO_PATH:
				profile = await _read_profile(client, credentials.access_token or '')
				identity = identity_error(login, profile)
				if identity:
					return replace(credentials, error=identity)
				user = profile.get('user') if isinstance(profile.get('user'), dict) else profile
				user_id = user.get('id') or profile.get('user_id')
				if user_id is not None:
					credentials.api_user = str(user_id)
					credentials.username = user.get('username') or user.get('email')
			before = status.get('free_balance')
			if before is None:
				before = status.get('balance')
			credentials.before_quota = (
				round(float(before), 2) if type(before) in (int, float) and math.isfinite(before) else None
			)
			if status['checked_in']:
				result = replace(credentials, success=True, checked_in=False)
			elif not status['enabled']:
				if redeem_checkin:
					result = replace(
						credentials, success=True, checked_in=False,
						skip_reason='window_closed',
						error='该站签到暂未开放，面板会继续自动检测。',
					)
				else:
					result = replace(credentials, error='站点已暂停每日签到')
			elif (status_path == HIYO_PATH and turnstile_enabled) or any(
				status.get(key, False) is not False for key in ('turnstile_required', 'captcha_required')
			):
				result = replace(credentials, error='签到需要人机验证，请在官网完成')
			elif status_path == HIYO_PATH and not status['can_checkin']:
				min_tokens = status.get('min_tokens')
				message = 'Hiyo Free 暂未开放每日签到'
				if (not status['can_claim'] and status.get('tokens_met') is False
						and type(min_tokens) in (int, float) and min_tokens > 0):
					message = 'Hiyo Free 今日活跃度不足，暂时无法签到'
				result = replace(credentials, error=message)
			elif not status['can_checkin']:
				result = replace(credentials, error='站点当前不允许该账号签到')
			else:
				result = await _claim(
					client, status, credentials, uses_dashboard_status,
					status_path=status_path, claim_path=status_path,
					status_params=status_params, redeem_checkin=redeem_checkin,
				)
			result.after_quota = await _read_balance(client, credentials.access_token)
			return result
	except httpx.HTTPError:
		return replace(credentials, error='无法连接站点，请稍后再试')
	except _SiteError as exc:
		return replace(credentials, error=str(exc))
	except ValueError:
		return replace(credentials, error='站点请求配置或凭据格式无效')
