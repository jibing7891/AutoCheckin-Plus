"""Account API used by Ninek's relay dashboard. Model requests use a separate key."""
from __future__ import annotations

import math
import re
from dataclasses import replace

import httpx

from panel import sub2api
from panel.newapi import Login, Outcome

ORIGIN = 'https://ninek.eu.cc'
LOGIN_PATH = '/api/auth/login'
CHECKIN_PATH = '/api/user/check-in'
ANNOUNCEMENTS_PATH = '/api/announcements'
PROFILE_PATH = '/api/relay/overview'
ME_PATH = '/api/user/me'
_SITE = re.compile(r'https://ninek\.eu\.cc(?::443)?(?:/relay|/api/v1)?/?', re.I | re.ASCII)


def matches_site(base_url: str) -> bool:
	return isinstance(base_url, str) and _SITE.fullmatch(base_url) is not None


class SiteError(ValueError):
	"""Safe to show in the panel without echoing request or response credentials."""


class LoginRequired(SiteError):
	pass


def _data(response: httpx.Response, action: str) -> dict:
	body = sub2api._json(response)
	code = body.get('code')
	if response.status_code == 401 or code == 401:
		raise LoginRequired('Ninek 登录已失效，请更新官网登录令牌或使用账号密码登录')
	if response.status_code == 403 or code == 403:
		message = body.get('message') or body.get('msg') or body.get('error')
		message_text = message.strip().lower() if isinstance(message, str) else ''
		auth_expired = any(marker in message_text for marker in (
			'登录状态已过期', '登录已过期', '登录失效', '请重新登录',
			'token expired', 'token is invalid', 'unauthorized',
		))
		# The official SPA treats HTTP 401 and 403 alike and sends the user to
		# sign in again. Some expired sessions return a bodyless HTTP 403 instead
		# of the JSON 401 used by other accounts. A password login can safely
		# refresh once on a read request. Explicit permission failures keep their
		# existing rejection path, and POSTs are never retried here.
		if action.startswith('查询') and (auth_expired or (response.status_code == 403 and not message_text)):
			raise LoginRequired('Ninek 登录状态可能已失效（HTTP 403），正在尝试重新登录')
		raise SiteError(f'Ninek 拒绝{action}，请在官网检查登录状态和账号权限')
	if not response.is_success or code != 200 or body.get('success') is False:
		reason = f'站点代码 {code}' if type(code) is int else f'HTTP {response.status_code}'
		raise SiteError(f'Ninek {action}失败（{reason}）')
	data = body.get('data')
	if not isinstance(data, dict):
		raise SiteError(f'Ninek {action}响应格式异常')
	return data


def _amount(value) -> float | None:
	# Ninek reports USD directly, sometimes as a six-place decimal string.
	if type(value) not in (int, float, str):
		return None
	try:
		amount = float(value)
	except (ValueError, OverflowError):
		return None
	return amount if math.isfinite(amount) else None


async def _login(client: httpx.AsyncClient, login: Login, outcome: Outcome) -> str:
	username = (login.username or '').strip()
	if login.login_method != 'password':
		raise LoginRequired('请更新 Ninek 官网登录令牌，模型 API Key 不能用于签到')
	if not username or not login.password:
		raise LoginRequired('请填写 Ninek 的用户名或邮箱和密码')
	response = await client.post(
		LOGIN_PATH, json={'account': username, 'username': username, 'password': login.password},
		follow_redirects=False,
	)
	try:
		data = _data(response, '登录')
	except LoginRequired:
		raise SiteError('Ninek 登录失败，请核对账号和密码') from None
	token = data.get('token')
	if not isinstance(token, str) or not token.strip():
		raise SiteError('Ninek 登录响应缺少账号令牌')
	outcome.access_token = token.strip()
	return outcome.access_token


async def _get(client: httpx.AsyncClient, path: str, token: str, **kwargs) -> dict:
	response = await client.get(
		path, headers={'Authorization': f'Bearer {token}', 'Cache-Control': 'no-cache'},
		follow_redirects=False, **kwargs,
	)
	return _data(response, '查询签到状态' if path == CHECKIN_PATH else '查询余额')


async def _balance(client: httpx.AsyncClient, token: str) -> float:
	# The dashboard uses the profile total (including gifts), then the account total.
	data = await _get(client, PROFILE_PATH, token, params={'section': 'profile'})
	amount = _amount(data.get('balance'))
	if amount is None:
		amount = _amount((await _get(client, ME_PATH, token)).get('balance'))
	if amount is None:
		raise SiteError('Ninek 未返回有效的账户可用余额')
	return amount


async def _status(client: httpx.AsyncClient, token: str) -> dict:
	data = await _get(client, CHECKIN_PATH, token)
	if type(data.get('enabled')) is not bool or type(data.get('checkedIn')) is not bool:
		raise SiteError('Ninek 未返回有效的签到状态')
	return data


async def _claim(client: httpx.AsyncClient, token: str, outcome: Outcome) -> Outcome:
	# Once a POST may have reached the server, only re-read status. Never replay it.
	try:
		response = await client.post(
			CHECKIN_PATH, headers={'Authorization': f'Bearer {token}'}, follow_redirects=False,
		)
		receipt = _data(response, '签到')
		if receipt.get('checkedIn') is not True:
			raise SiteError('Ninek 未确认签到成功')
	except (httpx.HTTPError, SiteError) as exc:
		if (await _status(client, token))['checkedIn']:
			return replace(outcome, success=True, checked_in=False)
		return replace(outcome, error=str(exc) if isinstance(exc, SiteError) else 'Ninek 签到连接异常，未确认入账')
	return replace(outcome, success=True, checked_in=True, awarded=_amount(receipt.get('rewardAmount')))


async def _run(login: Login, *, claim: bool) -> Outcome:
	outcome = Outcome(False)
	if not matches_site(login.base_url) or login.login_method not in ('password', 'access_token'):
		return replace(outcome, error='请使用 Ninek 官网地址及账号密码或登录令牌')
	try:
		async with sub2api._client(ORIGIN) as client:
			token = (login.access_token or '').strip()
			read = _status if claim else _balance
			try:
				result = await read(client, token) if token else None
			except LoginRequired:
				result = None
			if result is None:
				token = await _login(client, login, outcome)
				try:
					result = await read(client, token)
				except LoginRequired:
					raise SiteError(f'Ninek 重新登录后仍拒绝{"查询签到状态" if claim else "查询余额"}，请在官网确认账号权限或稍后重试') from None
			if not claim:
				return replace(outcome, success=True, after_quota=result)
			if result['checkedIn']:
				outcome = replace(outcome, success=True, checked_in=False)
			elif not result['enabled']:
				outcome = replace(outcome, success=True, checked_in=False, skip_reason='window_closed',
				                  error='Ninek 暂未开放签到，稍后会重新检测')
			else:
				outcome = await _claim(client, token, outcome)
			try:
				outcome.after_quota = await _balance(client, token)
			except (httpx.HTTPError, SiteError):
				pass  # Keep both a confirmed check-in and the last known balance.
			return outcome
	except SiteError as exc:
		return replace(outcome, error=str(exc))
	except (httpx.HTTPError, UnicodeError):
		return replace(outcome, error='无法连接 Ninek，请检查网络和登录令牌')


async def check_in(login: Login) -> Outcome:
	return await _run(login, claim=True)


async def read_balance(login: Login) -> Outcome:
	return await _run(login, claim=False)
