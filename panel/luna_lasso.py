"""Luna's timed lasso mini-game API."""
from __future__ import annotations

import asyncio
import math
from zoneinfo import ZoneInfo

import httpx

from panel import luna_cards, luna_pot, sub2api

STATUS_PATH = f'{sub2api.API}/user/community-games/lasso'
START_PATH = f'{STATUS_PATH}/start'
ROPE_PATH = f'{STATUS_PATH}/rope'
FINISH_PATH = f'{STATUS_PATH}/finish'
DEFAULT_DURATION_S = 5.0
DEFAULT_REQUIRED_TAPS = 20
CONNECT_RETRY_DELAY_S = 0.25
LASSO_TZ = ZoneInfo('Asia/Shanghai')


class LunaLassoUnauthorized(luna_cards.LunaSiteError):
	"""Luna rejected the current access token."""


def matches_site(base_url: str) -> bool:
	return luna_pot.matches_site(base_url)


def _accepted(response: httpx.Response) -> dict:
	if response.status_code == 401:
		luna_cards._guard(response)
		raise LunaLassoUnauthorized('露娜登录令牌已失效')
	return luna_cards._accepted(response)


def _require_luna(client: httpx.AsyncClient) -> None:
	if not matches_site(str(client.base_url)):
		raise luna_cards.LunaSiteError('套牛功能仅适用于露娜官网')


async def _send(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> httpx.Response:
	"""Retry once only when TCP connection setup failed before the request was sent."""
	try:
		return await client.request(method, path, **kwargs)
	except httpx.ConnectTimeout:
		await asyncio.sleep(CONNECT_RETRY_DELAY_S)
		return await client.request(method, path, **kwargs)


def _number(value, label: str, *, integer: bool = False, minimum: float = 0) -> int | float:
	valid_type = type(value) is int if integer else type(value) in (int, float)
	if not valid_type or not math.isfinite(value) or value < minimum:
		raise luna_cards.LunaSiteError(f'露娜返回的{label}无效')
	return value


def normalize_status(data: dict) -> dict:
	remaining = _number(data.get('remaining'), '套牛剩余次数', integer=True)
	used = _number(data['used'], '已用套牛次数', integer=True) if 'used' in data else None
	probability = _number(data.get('success_probability', 0), '套牛概率')
	if probability > 100:
		raise luna_cards.LunaSiteError('露娜返回的套牛概率无效')
	duration = _number(data.get('duration_seconds', DEFAULT_DURATION_S), '套牛时间', minimum=0.1)
	if duration > 30:
		raise luna_cards.LunaSiteError('露娜返回的套牛时间无效')
	taps = _number(data.get('required_taps', DEFAULT_REQUIRED_TAPS), '套牛点击次数', integer=True, minimum=1)
	return {
		'remaining': remaining,
		'used': used,
		'daily_limit': _number(data['daily_limit'], '每日套牛次数', integer=True) if 'daily_limit' in data else None,
		'success_probability': probability,
		'reward': _number(data.get('reward', 0), '套牛奖励'),
		'duration_seconds': duration,
		'required_taps': taps,
	}


async def read_status(client: httpx.AsyncClient, token: str) -> dict:
	_require_luna(client)
	response = await _send(
		client, 'GET',
		STATUS_PATH,
		headers={'Authorization': f'Bearer {token}'},
		params={'timezone': LASSO_TZ.key},
		follow_redirects=False,
	)
	return normalize_status(_accepted(response))


def _attempt_id(data: dict):
	value = data.get('id')
	if type(value) is int and value > 0:
		return value
	if isinstance(value, str) and value.strip():
		return value
	raise luna_cards.LunaSiteError('露娜未返回有效的套牛局编号')


async def start(client: httpx.AsyncClient, token: str) -> dict:
	_require_luna(client)
	response = await _send(
		client, 'POST',
		START_PATH,
		headers={'Authorization': f'Bearer {token}'},
		follow_redirects=False,
	)
	data = _accepted(response)
	return {'id': _attempt_id(data)}


async def rope(client: httpx.AsyncClient, token: str, attempt_id) -> bool:
	_require_luna(client)
	response = await _send(
		client, 'POST',
		ROPE_PATH,
		headers={'Authorization': f'Bearer {token}'},
		json={'attempt_id': attempt_id},
		follow_redirects=False,
	)
	data = _accepted(response)
	roped = data.get('roped')
	if type(roped) is not bool:
		raise luna_cards.LunaSiteError('露娜未返回有效的套牛判定')
	return roped


async def finish(client: httpx.AsyncClient, token: str, attempt_id, taps: int) -> dict:
	_require_luna(client)
	response = await _send(
		client, 'POST',
		FINISH_PATH,
		headers={'Authorization': f'Bearer {token}'},
		json={'attempt_id': attempt_id, 'taps': taps},
		follow_redirects=False,
	)
	data = _accepted(response)
	success = data.get('success')
	if type(success) is not bool:
		raise luna_cards.LunaSiteError('露娜未返回有效的套牛结果')
	return {
		'success': success,
		'reward': _number(data.get('reward', 0), '套牛奖励'),
		'balance': _number(data['balance'], '套牛后免费额度') if data.get('balance') is not None else None,
		'taps': _number(data.get('taps', taps), '套牛点击次数', integer=True),
	}
