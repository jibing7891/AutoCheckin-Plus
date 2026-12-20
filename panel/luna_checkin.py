"""Daily check-in and profile balance requests for Luna's current Sub2API site."""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Optional

import httpx

from panel import luna_cards, luna_lasso, newapi, sub2api

STATUS_PATH = f'{sub2api.API}/user/checkin'
CLAIM_PATH = STATUS_PATH
PROFILE_PATH = f'{sub2api.API}/user/profile'
ME_PATH = f'{sub2api.API}/auth/me'


class LunaCheckinUnauthorized(luna_cards.LunaSiteError):
	"""Luna rejected the current access token."""


def matches_site(base_url: str) -> bool:
	return luna_lasso.matches_site(base_url)


def _accepted(response: httpx.Response) -> dict:
	if response.status_code == 401:
		luna_cards._guard(response)
		raise LunaCheckinUnauthorized('露娜登录令牌已失效')
	return luna_cards._accepted(response)


def _number(data: dict, keys: tuple[str, ...]) -> Optional[float]:
	for key in keys:
		value = data.get(key)
		if type(value) in (int, float) and math.isfinite(value) and value >= 0:
			return round(float(value), 2)
	return None


def normalize_status(data: dict) -> dict:
	enabled = data.get('enabled')
	checked_in = data.get('checked_in_today')
	if type(enabled) is not bool or type(checked_in) is not bool:
		raise luna_cards.LunaSiteError('露娜未返回有效的签到状态')
	return {
		'enabled': enabled,
		'checked_in_today': checked_in,
		'balance': _number(data, ('free_balance', 'balance')),
		'amount': _number(data, ('amount', 'today_amount', 'reward_amount')),
		'min_amount': _number(data, ('min_amount',)),
		'max_amount': _number(data, ('max_amount',)),
	}


async def read_status(client: httpx.AsyncClient, token: str) -> dict:
	if not matches_site(str(client.base_url)):
		raise luna_cards.LunaSiteError('签到功能仅适用于露娜官网')
	response = await client.get(
		STATUS_PATH,
		headers={'Authorization': f'Bearer {token}'},
		params={'timezone': luna_lasso.LASSO_TZ.key},
		follow_redirects=False,
	)
	return normalize_status(_accepted(response))


def _profile_balance(data: dict) -> Optional[float]:
	for key in ('user', 'profile', 'account'):
		nested = data.get(key)
		if isinstance(nested, dict):
			balance = _number(nested, ('free_balance', 'free_quota', 'balance'))
			if balance is not None:
				return balance
	return _number(data, ('free_balance', 'free_quota', 'balance'))


async def _balance_from(client: httpx.AsyncClient, token: str) -> Optional[float]:
	for path in (PROFILE_PATH, ME_PATH):
		response = await client.get(
			path,
			headers={'Authorization': f'Bearer {token}'},
			follow_redirects=False,
		)
		data = _accepted(response)
		balance = _profile_balance(data)
		if balance is not None:
			return balance
	return None


async def _password_login(login: newapi.Login) -> dict:
	try:
		return await sub2api.login_with_password(
			login,
			browser_fallback=login.login_method != 'access_token' or login.auto_recover,
		)
	except Exception as exc:
		raise luna_cards.LunaSiteError(f'露娜自动登录失败：{exc}') from exc


async def _status_with_login(client: httpx.AsyncClient, login: newapi.Login) -> tuple[dict, str, Optional[str]]:
	token = login.access_token
	refresh = newapi.parse_session(login.session)
	if token:
		try:
			return await read_status(client, token), token, refresh
		except LunaCheckinUnauthorized:
			if not refresh and not (login.username and login.password):
				raise
	if refresh:
		fresh = await sub2api._refresh(login.base_url, refresh)
		if fresh.get('access_token'):
			token = fresh['access_token']
			refresh = fresh.get('refresh_token') or refresh
			return await read_status(client, token), token, refresh
	if not (login.username and login.password):
		raise LunaCheckinUnauthorized('露娜登录凭据已失效，请更新访问令牌或刷新令牌')
	fresh = await _password_login(login)
	token = fresh.get('access_token')
	if not isinstance(token, str) or not token:
		raise luna_cards.LunaSiteError('露娜登录后未返回访问令牌')
	refresh = fresh.get('refresh_token') or refresh
	return await read_status(client, token), token, refresh


async def check_in(login: newapi.Login) -> newapi.Outcome:
	if not matches_site(login.base_url):
		return newapi.Outcome(False, error='新版签到接口仅适用于露娜官网账号')
	result = newapi.Outcome(False, session=login.session, access_token=login.access_token)
	try:
		async with sub2api._client(login.base_url) as client:
			status, token, refresh = await _status_with_login(client, login)
			result.access_token = token
			result.session = refresh or login.session
			result.api_user = login.api_user
			before = status['balance']
			if before is None:
				try:
					before = await _balance_from(client, token)
				except (LunaCheckinUnauthorized, httpx.HTTPError, ValueError):
					before = None
			result.before_quota = before
			if status['checked_in_today']:
				return replace(result, success=True, checked_in=False, after_quota=before)
			if not status['enabled']:
				return replace(result, error='露娜暂未开放每日签到', after_quota=before)

			claim_error = None
			try:
				response = await client.post(
					CLAIM_PATH,
					headers={'Authorization': f'Bearer {token}'},
					follow_redirects=False,
				)
				receipt = _accepted(response)
			except (luna_cards.LunaSiteError, httpx.RequestError) as exc:
				receipt = None
				claim_error = str(exc) if isinstance(exc, luna_cards.LunaSiteError) else None

			try:
				confirmed = await read_status(client, token)
			except (LunaCheckinUnauthorized, httpx.HTTPError, ValueError):
				confirmed = None
			after = confirmed.get('balance') if confirmed else None
			if after is None:
				try:
					after = await _balance_from(client, token)
				except (LunaCheckinUnauthorized, httpx.HTTPError, ValueError):
					pass
			result.after_quota = after
			if confirmed and confirmed['checked_in_today']:
				amount = receipt.get('amount') if receipt else None
				if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
					amount = None
				return replace(result, success=True, checked_in=True, awarded=amount)
			if receipt is not None:
				amount = receipt.get('amount')
				if type(amount) in (int, float) and math.isfinite(amount) and amount >= 0:
					return replace(result, success=True, checked_in=True, awarded=amount)
			return replace(
				result,
				error=claim_error or '已尝试提交签到，露娜尚未确认今天的签到记录',
			)
	except LunaCheckinUnauthorized as exc:
		return replace(result, error=str(exc))
	except luna_cards.LunaSiteError as exc:
		return replace(result, error=str(exc))
	except httpx.HTTPError:
		return replace(result, error='暂时无法连接露娜，请稍后重试')


async def read_balance(login: newapi.Login) -> newapi.Outcome:
	"""Refresh Luna's displayed balance without triggering its daily check-in."""
	result = newapi.Outcome(False, session=login.session, access_token=login.access_token)
	try:
		async with sub2api._client(login.base_url) as client:
			token = login.access_token
			refresh = newapi.parse_session(login.session)
			balance = None
			if token:
				try:
					balance = await _balance_from(client, token)
					if balance is not None:
						return replace(result, success=True, after_quota=balance)
				except LunaCheckinUnauthorized:
					if not refresh and not (login.username and login.password):
						raise
			if refresh:
				fresh = await sub2api._refresh(login.base_url, refresh)
				if fresh.get('access_token'):
					token = fresh['access_token']
					result.session = fresh.get('refresh_token') or refresh
					result.access_token = token
					try:
						balance = await _balance_from(client, token)
					except LunaCheckinUnauthorized:
						balance = None
			if balance is None:
				if not (login.username and login.password):
					raise LunaCheckinUnauthorized('露娜登录凭据已失效，请更新访问令牌或刷新令牌')
				fresh = await _password_login(login)
				token = fresh.get('access_token')
				if not isinstance(token, str) or not token:
					raise luna_cards.LunaSiteError('露娜登录后未返回访问令牌')
				result.access_token = token
				result.session = fresh.get('refresh_token') or result.session
				balance = await _balance_from(client, token)
			if balance is None:
				return replace(result, error='露娜未返回可用的免费额度')
			return replace(result, success=True, after_quota=balance, access_token=token)
	except (luna_cards.LunaSiteError, httpx.HTTPError) as exc:
		return replace(result, error=str(exc) or '暂时无法读取露娜免费额度')
