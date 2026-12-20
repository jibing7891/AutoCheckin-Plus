"""Luna's daily pool on the card-draw page, with one request per explicit call."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from panel import luna_cards, sub2api

POT_PATH = f'{sub2api.API}/user/community-games/pot'
POT_TZ = ZoneInfo('Asia/Shanghai')
ENTRY_COST = 1000


class LunaPotUnauthorized(luna_cards.LunaSiteError):
	"""Luna rejected the current access token."""


def matches_site(base_url: str) -> bool:
	return luna_cards.matches_site(base_url) and httpx.URL(base_url).port in (None, 443)


def _draw_time(value) -> datetime:
	# A timestamp without an offset is a site-local wall time. Never let the
	# machine running the panel determine the drawing day.
	try:
		if type(value) in (int, float):
			# The official page passes draw_at to JavaScript's Date constructor.
			return datetime.fromtimestamp(value / 1000, tz=POT_TZ)
		if not isinstance(value, str) or len(value) <= 10:
			raise ValueError
		parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
		return parsed.astimezone(POT_TZ) if parsed.tzinfo else parsed.replace(tzinfo=POT_TZ)
	except (ValueError, OSError, OverflowError):
		raise luna_cards.LunaSiteError('露娜未返回有效的聚宝盆开奖时间') from None


def normalize_pot(data: dict) -> dict:
	status = data.get('status')
	if status not in ('open', 'closed', 'drawn'):
		raise luna_cards.LunaSiteError('露娜未返回有效的聚宝盆轮次状态')
	draw_at = _draw_time(data.get('draw_at'))
	count = data.get('my_entry_count')
	if count is not None:
		count = luna_cards._number(count, '个人参与次数', integer=True)
	participation = 'unknown' if count is None else ('joined' if count else 'not_joined')
	result, prize, message = 'open', None, None
	if status == 'drawn':
		if data.get('i_won') is True:
			participation, result = 'joined', 'won'
			if data.get('total_amount') is not None:
				prize = luna_cards._number(data['total_amount'], '中奖额度')
		elif count == 0:
			result = 'not_entered'
		elif data.get('i_won') is False and participation == 'joined':
			result = 'lost'
		else:
			result, message = 'unknown', '官网尚未确认本账号的开奖结果'
	elif status == 'closed':
		message = '本轮已停止接受投入，等待开奖'
	elif count is None:
		message = '官网尚未返回本账号的参与次数'
	return {
		'day': draw_at.date().isoformat(), 'draw_at': draw_at, 'status': status,
		'my_entry_count': count, 'participation': participation, 'result': result,
		'prize': prize, 'message': message,
	}


async def _request_pot(client: httpx.AsyncClient, token: str, method: str) -> dict:
	if not matches_site(str(client.base_url)):
		raise luna_cards.LunaSiteError('该聚宝盆仅适用于露娜官网')
	response = await client.request(
		method, POT_PATH, headers={'Authorization': f'Bearer {token}'}, follow_redirects=False,
	)
	if response.status_code == 401:
		luna_cards._guard(response)
		raise LunaPotUnauthorized('露娜登录令牌已失效')
	return normalize_pot(luna_cards._accepted(response))


async def read_pot_state(client: httpx.AsyncClient, token: str) -> dict:
	return await _request_pot(client, token, 'GET')


async def submit_entry(client: httpx.AsyncClient, token: str) -> dict:
	"""Submit one bodyless entry. The caller durably reserves the round first."""
	return await _request_pot(client, token, 'POST')
