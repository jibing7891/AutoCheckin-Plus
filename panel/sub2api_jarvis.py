"""Jarvis公益站的战甲补给每日签到协议。"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from panel import sub2api, sub2api_calendar
from panel.newapi import Login, Outcome

HOST = 'jarvisai.to'
PAGE_PATH = '/perks/'
STATUS_PATH = '/perks/api/status'
CLAIM_PATH = '/perks/api/checkin'


class JarvisSiteError(ValueError):
	"""A Jarvis response that cannot safely confirm a daily check-in."""


def matches_site(base_url: str) -> bool:
	if not sub2api_calendar.is_https_root(base_url):
		return False
	try:
		url = urlsplit(base_url)
		return url.hostname == HOST and url.port in (None, 443)
	except ValueError:
		return False


def paths_from_public_menu(base_url: str, public: dict) -> tuple[str, str] | None:
	"""Require this site's own advertised perks page before probing its API."""
	if not matches_site(base_url):
		return None
	items = public.get('custom_menu_items')
	if not isinstance(items, list):
		return None
	expected_url = f'https://{HOST}{PAGE_PATH}'
	if any(
		isinstance(item, dict) and item.get('id') == 'perks' and item.get('url') == expected_url
		for item in items
	):
		return STATUS_PATH, CLAIM_PATH
	return None


async def route_is_available(client: httpx.AsyncClient, status_path: str = STATUS_PATH) -> bool:
	"""Confirm the status route with its unauthenticated JSON response."""
	response = await client.get(status_path, follow_redirects=False)
	if response.status_code in (403, 408, 429) or response.is_server_error:
		raise RuntimeError(f'Sub2API 暂时无法检测签到接口 {status_path}（HTTP {response.status_code}）。')
	if response.status_code != 401 or 'json' not in response.headers.get('content-type', ''):
		return False
	try:
		body = response.json()
	except ValueError:
		return False
	error = body.get('error') if isinstance(body, dict) else None
	return isinstance(error, str) and bool(error.strip())


def _guard(response: httpx.Response) -> None:
	if response.is_redirect:
		raise JarvisSiteError('贾维斯签到接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise JarvisSiteError('贾维斯要求在官网完成人机验证')


def _json(response: httpx.Response) -> dict:
	try:
		body = response.json()
	except ValueError:
		return {}
	return body if isinstance(body, dict) else {}


def _finite_nonnegative(value) -> bool:
	return type(value) in (int, float) and math.isfinite(value) and value >= 0


def normalize_status(body: dict) -> dict:
	user = body.get('user')
	checkin = body.get('checkin')
	if not isinstance(user, dict) or type(user.get('banned')) is not bool:
		raise JarvisSiteError('贾维斯未返回有效的账号状态')
	if not isinstance(checkin, dict) or type(checkin.get('done')) is not bool:
		raise JarvisSiteError('贾维斯未返回有效的签到状态')
	today = checkin.get('today')
	if not isinstance(today, str) or not re.fullmatch(r'\d{8}', today):
		raise JarvisSiteError('贾维斯未返回有效的签到日期')
	try:
		datetime.strptime(today, '%Y%m%d')
	except ValueError:
		raise JarvisSiteError('贾维斯返回的签到日期无效') from None
	amount = checkin.get('amount')
	streak = checkin.get('streak')
	if not _finite_nonnegative(amount) or type(streak) is not int or streak < 0:
		raise JarvisSiteError('贾维斯返回的每日签到奖励无效')
	user_id = user.get('id')
	if not isinstance(user_id, (str, int)) or isinstance(user_id, bool):
		user_id = None
	return {
		'banned': user['banned'],
		'checked_in': checkin['done'],
		'today': today,
		'amount': float(amount),
		'streak': streak,
		'user_id': str(user_id) if user_id is not None else None,
	}


async def _read_status(client: httpx.AsyncClient, token: str) -> dict | None:
	response = await client.get(
		STATUS_PATH,
		headers={'Authorization': f'Bearer {token}'},
		follow_redirects=False,
	)
	_guard(response)
	if response.status_code == 401:
		return None
	body = _json(response)
	if not response.is_success:
		message = body.get('error')
		raise JarvisSiteError(
			message if isinstance(message, str) else f'贾维斯签到状态异常（HTTP {response.status_code}）'
		)
	return normalize_status(body)


def _adopt(credentials: Outcome, data: dict, *, clear_missing_refresh: bool = False,
		   expected_username: str | None = None) -> None:
	try:
		sub2api.adopt_login_credentials(
			credentials,
			data,
			clear_missing_refresh=clear_missing_refresh,
			expected_username=expected_username,
		)
	except ValueError as exc:
		raise JarvisSiteError(str(exc)) from exc


async def _authenticated_status(client: httpx.AsyncClient, login: Login, credentials: Outcome) -> dict:
	if credentials.access_token:
		status = await _read_status(client, credentials.access_token)
		if status is not None:
			return status
	if credentials.session:
		fresh = await sub2api._refresh(login.base_url, credentials.session)
		if fresh.get('access_token'):
			_adopt(credentials, fresh, expected_username=login.username)
			status = await _read_status(client, credentials.access_token)
			if status is not None:
				return status
	can_relogin = login.login_method == 'password' or (
		login.login_method == 'access_token' and login.auto_recover
	)
	if can_relogin and login.username and login.password:
		try:
			fresh = await sub2api.login_with_password(
				login,
				browser_fallback=login.login_method != 'access_token' or login.auto_recover,
			)
		except ValueError as exc:
			if 'HTTP 401' in str(exc):
				raise JarvisSiteError('贾维斯拒绝了登录凭据，请核对邮箱和密码（HTTP 401）') from exc
			raise JarvisSiteError('贾维斯未允许本次密码登录，请在官网确认是否需要额外验证') from exc
		except Exception as exc:
			raise JarvisSiteError(f'贾维斯自动登录失败：{exc}') from exc
		_adopt(credentials, fresh, clear_missing_refresh=True, expected_username=login.username)
		status = await _read_status(client, credentials.access_token)
		if status is not None:
			return status
	raise JarvisSiteError('贾维斯登录状态已过期，请更新登录凭据')


def _number(value) -> float | None:
	return round(float(value), 2) if _finite_nonnegative(value) else None


async def check_in(login: Login) -> Outcome:
	if not matches_site(login.base_url):
		return Outcome(False, error='贾维斯每日签到仅适用于 https://jarvisai.to/')
	credentials = Outcome(False, access_token=login.access_token, session=login.session, api_user=login.api_user)
	try:
		async with sub2api._client(login.base_url) as client:
			status = await _authenticated_status(client, login, credentials)
			if status['user_id'] and credentials.api_user and status['user_id'] != str(credentials.api_user):
				return replace(credentials, error='贾维斯登录令牌与当前保存的账号不一致')
			if status['user_id'] and not credentials.api_user:
				credentials.api_user = status['user_id']
			before = await sub2api_calendar.account_balance(login.base_url, credentials.access_token)
			credentials.before_quota = before
			if status['banned']:
				return replace(credentials, error='贾维斯账号已停用，无法签到', after_quota=before)
			if status['checked_in']:
				return replace(credentials, success=True, checked_in=False, after_quota=before)

			claim_error = None
			receipt = None
			try:
				response = await client.post(
					CLAIM_PATH,
					headers={'Authorization': f'Bearer {credentials.access_token}'},
					follow_redirects=False,
				)
				_guard(response)
				body = _json(response)
				if response.is_success and not body.get('error'):
					receipt = body
				else:
					claim_error = body.get('error')
					if not isinstance(claim_error, str):
						claim_error = f'贾维斯签到失败（HTTP {response.status_code}）'
			except httpx.RequestError:
				# A timed-out POST may already have changed the account. Read status before
				# deciding whether to report failure, and never submit the claim a second time.
				pass

			try:
				confirmed = await _read_status(client, credentials.access_token)
			except (httpx.HTTPError, JarvisSiteError):
				confirmed = None
			after = await sub2api_calendar.account_balance(login.base_url, credentials.access_token)
			if not confirmed or not confirmed['checked_in'] or confirmed['today'] != status['today']:
				return replace(
					credentials,
					error=claim_error or '已尝试提交签到，贾维斯尚未确认今天的签到记录',
					after_quota=after,
				)
			amount = _number(receipt.get('amount')) if receipt is not None else None
			return replace(
				credentials,
				success=True,
				checked_in=receipt is not None,
				after_quota=after,
				awarded=amount,
			)
	except httpx.HTTPError:
		return replace(credentials, error='无法连接贾维斯，请稍后重试')
	except JarvisSiteError as exc:
		return replace(credentials, error=str(exc))
	except ValueError:
		return replace(credentials, error='贾维斯请求配置或凭据格式无效')
