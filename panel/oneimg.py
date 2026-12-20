"""OneImg's public portal login and check-in API."""

from __future__ import annotations

import math
from dataclasses import replace
from urllib.parse import quote

import httpx

from panel import sub2api
from panel.newapi import Login, Outcome
from panel.sub2api_calendar import is_https_root

API = '/api/backend/api'
ANNOUNCEMENTS_PATH = f'{API}/announcements/public'
LOGIN_PATH = f'{API}/users/login'
STATUS_PATH = f'{API}/checkins/status'
CLAIM_PATH = f'{API}/checkins'
PROFILE_PATH = f'{API}/users/{{user_id}}/profile'


def matches_site(base_url: str) -> bool:
	return is_https_root(base_url)


def _data(response: httpx.Response) -> dict | None:
	body = sub2api._json(response)
	data = body.get('data')
	return data if response.is_success and isinstance(data, dict) else None


def _guard(response: httpx.Response) -> None:
	if response.is_redirect:
		raise ValueError('OneImg 接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise ValueError('OneImg 要求在官网完成人机验证')


async def _read_status(client: httpx.AsyncClient, token: str) -> dict | None:
	response = await client.get(STATUS_PATH, headers={'Authorization': f'Bearer {token}'}, follow_redirects=False)
	_guard(response)
	if response.status_code == 401:
		return None
	data = _data(response)
	if data is None:
		body = sub2api._json(response)
		message = body.get('message')
		raise ValueError(str(message) if isinstance(message, str) and message else f'OneImg 签到状态接口异常（HTTP {response.status_code}）')
	if type(data.get('enabled')) is not bool or type(data.get('checkedIn')) is not bool:
		raise ValueError('OneImg 未返回有效的签到状态')
	return data


async def _read_credits(client: httpx.AsyncClient, token: str, user_id: str | int | None) -> float | None:
	if type(user_id) not in (str, int) or not str(user_id):
		return None
	try:
		path = PROFILE_PATH.format(user_id=quote(str(user_id), safe=''))
		response = await client.get(path, headers={'Authorization': f'Bearer {token}'}, follow_redirects=False)
		_guard(response)
		return _amount(_data(response), 'credits')
	except (httpx.HTTPError, ValueError):
		return None


async def verify_access_token(base_url: str, token: str) -> bool:
	if not matches_site(base_url) or not isinstance(token, str) or not token.strip():
		return False
	try:
		async with sub2api._client(base_url) as client:
			return await _read_status(client, token) is not None
	except (httpx.HTTPError, ValueError):
		return False


async def _login(client: httpx.AsyncClient, login: Login, credentials: Outcome) -> str:
	if not login.username or not login.password:
		raise ValueError('OneImg 登录令牌已失效，请更新令牌或填写官网邮箱和密码')
	response = await client.post(
		LOGIN_PATH, json={'email': login.username, 'password': login.password}, follow_redirects=False,
	)
	_guard(response)
	data = _data(response)
	if data is None:
		body = sub2api._json(response)
		verification = body.get('data')
		if response.status_code == 403 and isinstance(verification, dict) and verification.get('verificationRequired') is True:
			raise ValueError('OneImg 要求先完成邮箱验证，再用官网邮箱和密码登录')
		message = body.get('message') or f'HTTP {response.status_code}'
		raise ValueError(f'OneImg 登录失败：{message}')
	token = data.get('token')
	if not isinstance(token, str) or not token:
		raise ValueError('OneImg 登录响应缺少会话令牌')
	credentials.access_token = token
	user_id = data.get('id')
	if type(user_id) in (int, str) and str(user_id):
		credentials.api_user = str(user_id)
	credentials.after_quota = _amount(data, 'credits')
	return token


def _amount(data: dict | None, key: str) -> float | None:
	if not isinstance(data, dict):
		return None
	value = data.get(key)
	return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


async def read_balance(login: Login) -> Outcome:
	"""Read the account's credits without submitting the daily claim."""
	credentials = Outcome(False, session=login.session, access_token=login.access_token, api_user=login.api_user)
	if not matches_site(login.base_url):
		return replace(credentials, error='OneImg 需要使用 HTTPS 根地址')
	try:
		async with sub2api._client(login.base_url) as client:
			token = login.access_token.strip() if login.access_token else ''
			refresh_identity = bool(
				token and login.login_method == 'password' and login.username and login.password and not login.api_user
			)
			status = await _read_status(client, token) if token and not refresh_identity else None
			if status is None:
				token = await _login(client, login, credentials)
				status = await _read_status(client, token)
			if status is None:
				return replace(credentials, error='OneImg 未接受登录会话令牌')
			user_id = credentials.api_user or login.api_user
			if not user_id:
				return replace(credentials, error='OneImg 未返回用户 ID，无法读取余额')
			quota = await _read_credits(client, token, user_id)
			if quota is None:
				return replace(credentials, error='OneImg 未能读取账户余额')
			return replace(credentials, success=True, after_quota=quota)
	except httpx.HTTPError:
		return replace(credentials, error='无法连接 OneImg，请稍后再试')
	except ValueError as exc:
		return replace(credentials, error=str(exc))


async def check_in(login: Login) -> Outcome:
	if not matches_site(login.base_url):
		return Outcome(False, error='OneImg 需要使用 HTTPS 根地址')
	credentials = Outcome(False, access_token=login.access_token)
	try:
		async with sub2api._client(login.base_url) as client:
			token = login.access_token.strip() if login.access_token else ''
			refresh_identity = bool(
				token and login.login_method == 'password' and login.username and login.password and not login.api_user
			)
			status = await _read_status(client, token) if token and not refresh_identity else None
			if status is None:
				token = await _login(client, login, credentials)
				status = await _read_status(client, token)
			if status is None:
				return replace(credentials, error='OneImg 未接受登录会话令牌')
			if status['checkedIn']:
				credits = await _read_credits(client, token, credentials.api_user or login.api_user)
				if credits is not None:
					credentials.after_quota = credits
				return replace(credentials, success=True, checked_in=False)
			if not status['enabled']:
				return replace(credentials, error='OneImg 暂未开启签到')

			claim = None
			try:
				response = await client.post(
					CLAIM_PATH, headers={'Authorization': f'Bearer {token}'}, json={}, follow_redirects=False,
				)
				_guard(response)
				claim = _data(response)
			except httpx.RequestError:
				pass
			claim_credits = _amount(claim, 'credits')
			if claim_credits is not None:
				credentials.after_quota = claim_credits

			confirmed = await _read_status(client, token)
			if not confirmed or not confirmed['checkedIn']:
				if claim and claim.get('alreadyClaimed') is True:
					return replace(credentials, success=True, checked_in=False)
				return replace(credentials, error='OneImg 尚未确认当天签到，请稍后查看官网记录')
			if claim is None or claim.get('alreadyClaimed') is True:
				if claim_credits is None:
					credits = await _read_credits(client, token, credentials.api_user or login.api_user)
					if credits is not None:
						credentials.after_quota = credits
				return replace(credentials, success=True, checked_in=False)
			record = claim.get('record')
			return replace(
				credentials, success=True, checked_in=True, awarded=_amount(record, 'rewardCredits'),
			)
	except httpx.HTTPError:
		return replace(credentials, error='无法连接 OneImg，请稍后再试')
	except ValueError as exc:
		return replace(credentials, error=str(exc))
