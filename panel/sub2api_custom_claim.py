"""Daily custom claims hosted below a Sub2API custom menu page."""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from panel import sub2api, sub2api_calendar
from panel.newapi import Login, Outcome

CLAIM_TIMEZONE = ZoneInfo('Asia/Shanghai')
DAILY_BALANCE_CAP_USD = 200.0


class ClaimError(ValueError):
	"""An OpenMinds claim response that can be reported in the panel."""


def paths_from_public_menu(base_url: str, public: dict) -> tuple[str, str] | None:
	"""Find the site's advertised claim page and derive its relative API paths."""
	if not sub2api_calendar.is_https_root(base_url):
		return None
	items = public.get('custom_menu_items')
	if not isinstance(items, list):
		return None
	for item in items:
		if not isinstance(item, dict) or item.get('id') != 'claim' or item.get('url') != base_url.rstrip('/') + '/claim/':
			continue
		return '/claim/api/status', '/claim/api/daily'
	return None


async def route_is_available(client: httpx.AsyncClient, status_path: str) -> bool:
	"""A public 401 JSON response confirms the route without using account credentials."""
	response = await client.get(status_path, follow_redirects=False)
	if response.status_code != 401 or 'json' not in response.headers.get('content-type', ''):
		return False
	try:
		body = response.json()
	except ValueError:
		return False
	return isinstance(body, dict) and isinstance(body.get('error'), str)


def _status_body(response: httpx.Response) -> dict | None:
	if response.is_redirect:
		raise ClaimError('OpenMinds 领取状态接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise ClaimError('OpenMinds 要求在官网完成人机验证')
	if response.status_code == 401:
		return None
	try:
		data = response.json()
	except ValueError:
		raise ClaimError(f'OpenMinds 返回了无效的领取状态（HTTP {response.status_code}）') from None
	if not response.is_success or not isinstance(data, dict):
		message = data.get('error') if isinstance(data, dict) else None
		raise ClaimError(message if isinstance(message, str) else f'OpenMinds 领取状态异常（HTTP {response.status_code}）')
	return data


def normalize_status(data: dict) -> dict:
	enabled = data.get('enabled')
	claimed_today = data.get('claimed_today')
	balance = data.get('balance')
	available = data.get('available')
	target_usd = data.get('target_usd', DAILY_BALANCE_CAP_USD)
	claimed_amount = data.get('claimed_amount')
	if type(enabled) is not bool or type(claimed_today) is not bool:
		raise ClaimError('OpenMinds 未返回有效的领取状态标记')
	for value, label in ((balance, '余额'), (available, '可领取额度')):
		if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
			raise ClaimError(f'OpenMinds 返回的{label}无效')
	if type(target_usd) not in (int, float) or not math.isfinite(target_usd) or target_usd <= 0:
		raise ClaimError('OpenMinds 返回的每日余额上限无效')
	if claimed_amount is not None and (
		type(claimed_amount) not in (int, float) or not math.isfinite(claimed_amount) or claimed_amount < 0
	):
		raise ClaimError('OpenMinds 返回的已领取额度无效')
	period_key = data.get('period_key')
	if period_key is not None and not isinstance(period_key, str):
		raise ClaimError('OpenMinds 返回的周期标记无效')
	return {
		'enabled': enabled,
		'checked_in': claimed_today,
		'can_checkin': enabled and not claimed_today and available >= 0.01,
		'period_key': period_key or datetime.now(CLAIM_TIMEZONE).date().isoformat(),
		'balance': round(float(balance), 2),
		'available': round(float(available), 2),
		'target_usd': round(float(target_usd), 2),
		'claimed_amount': round(float(claimed_amount), 2) if claimed_amount is not None else None,
	}


async def _read_status(client: httpx.AsyncClient, status_path: str, token: str) -> dict | None:
	response = await client.get(
		status_path,
		headers={'Authorization': f'Bearer {token}'},
		follow_redirects=False,
	)
	data = _status_body(response)
	return normalize_status(data) if data is not None else None


async def _authenticated_status(
	client: httpx.AsyncClient,
	login: Login,
	credentials: Outcome,
	status_path: str,
) -> dict:
	if credentials.access_token:
		status = await _read_status(client, status_path, credentials.access_token)
		if status is not None:
			return status
	if credentials.session:
		fresh = await sub2api._refresh(login.base_url, credentials.session)
		if fresh.get('access_token'):
			try:
				sub2api.adopt_login_credentials(credentials, fresh)
			except ValueError as exc:
				raise ClaimError(str(exc)) from exc
			status = await _read_status(client, status_path, credentials.access_token)
			if status is not None:
				return status
	if (login.login_method == 'password' or (login.login_method == 'access_token' and login.auto_recover)) and login.username and login.password:
		try:
			fresh = await sub2api.login_with_password(login, browser_fallback=login.auto_recover)
		except ValueError as exc:
			if 'HTTP 401' in str(exc):
				raise ClaimError('站点拒绝了登录凭据，请核对邮箱和密码（HTTP 401）') from exc
			raise ClaimError('站点未允许本次密码登录，请在官网确认是否需要额外验证') from exc
		except Exception as exc:
			raise ClaimError(f'自动恢复登录失败：{exc}') from exc
		try:
			sub2api.adopt_login_credentials(
				credentials, fresh, clear_missing_refresh=True, expected_username=login.username,
			)
		except ValueError as exc:
			raise ClaimError(str(exc)) from exc
		status = await _read_status(client, status_path, credentials.access_token)
		if status is not None:
			return status
	raise ClaimError('站点登录状态已过期，请更新登录凭据')


async def _claim_once(client: httpx.AsyncClient, claim_path: str, token: str) -> float | None:
	try:
		response = await client.post(
			claim_path,
			headers={'Authorization': f'Bearer {token}'},
			follow_redirects=False,
		)
	except httpx.RequestError:
		return None
	if response.is_redirect:
		raise ClaimError('OpenMinds 领取接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise ClaimError('OpenMinds 要求在官网完成人机验证')
	try:
		body = response.json()
	except ValueError:
		body = {}
	if not response.is_success or not isinstance(body, dict):
		message = body.get('error') if isinstance(body, dict) else None
		raise ClaimError(message if isinstance(message, str) else f'OpenMinds 领取失败（HTTP {response.status_code}）')
	amount = body.get('amount')
	if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
		raise ClaimError('OpenMinds 未返回有效的领取额度')
	return round(float(amount), 2)


async def check_in(login: Login, status_path: str, claim_path: str) -> Outcome:
	"""Read status, claim once if eligible, then confirm with a GET read."""
	if not sub2api_calendar.is_https_root(login.base_url):
		return Outcome(False, error='OpenMinds 每日领取需要网站的 HTTPS 根地址')
	credentials = Outcome(False, access_token=login.access_token, session=login.session, api_user=login.api_user)
	try:
		async with sub2api._client(login.base_url) as client:
			status = await _authenticated_status(client, login, credentials, status_path)
			credentials.before_quota = status['balance']
			if status['checked_in']:
				return replace(credentials, success=True, checked_in=False,
				               after_quota=status['balance'])
			if not status['enabled']:
				return replace(credentials, error='OpenMinds 已暂停每日领取', after_quota=status['balance'])
			if status['available'] < 0.01:
				if status['balance'] + 0.005 >= status['target_usd']:
					message = (
						f"余额已满（${status['balance']:.2f}/${status['target_usd']:.2f}）。"
						'OpenMinds 每日领取会把余额补足至上限，当前无需领取。'
					)
					return replace(
						credentials, success=True, checked_in=False, skip_reason='balance_full',
						error=message, after_quota=status['balance'],
					)
				return replace(credentials, error='OpenMinds 当前没有可领取额度', after_quota=status['balance'])

			amount = await _claim_once(client, claim_path, credentials.access_token)
			confirmed = await _read_status(client, status_path, credentials.access_token)
			if not confirmed or not confirmed['checked_in'] or confirmed['period_key'] != status['period_key']:
				return replace(credentials, error='已尝试领取，官网尚未确认今天的领取记录')
			claimed_now = amount is not None
			awarded = amount if amount is not None else confirmed['claimed_amount']
			return replace(
				credentials,
				success=True,
				checked_in=claimed_now,
				before_quota=status['balance'],
				after_quota=confirmed['balance'],
				awarded=awarded,
			)
	except httpx.HTTPError:
		return replace(credentials, error='无法连接 OpenMinds，请稍后重试')
	except ClaimError as exc:
		return replace(credentials, error=str(exc))
