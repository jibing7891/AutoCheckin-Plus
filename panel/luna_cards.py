"""Lucky-card and forum routes used by the Luna Sub2API site."""

from __future__ import annotations

import math
import re
from urllib.parse import urlsplit

import httpx

from panel import sub2api
from panel.sub2api_calendar import is_https_root

STATUS_PATH = f'{sub2api.API}/user/card-draw'
DRAW_PATH = f'{sub2api.API}/user/card-draw'
CATEGORIES_PATH = f'{sub2api.API}/community/categories'
POST_PATH = f'{sub2api.API}/community/posts'
FORUM_POST_INTERVAL = 60.0


class LunaSiteError(ValueError):
	"""A site response that can be shown safely in the panel."""


def matches_site(base_url: str) -> bool:
	if not is_https_root(base_url):
		return False
	try:
		return urlsplit(base_url).hostname.lower().rstrip('.') == 'freeapi.site'
	except (AttributeError, ValueError):
		return False
def _guard(response: httpx.Response) -> None:
	if response.is_redirect:
		raise LunaSiteError('露娜接口发生重定向，请核对网站地址')
	if response.headers.get('cf-mitigated') == 'challenge':
		raise LunaSiteError('露娜网站要求在官网完成人机验证')


def _accepted(response: httpx.Response) -> dict:
	_guard(response)
	body = sub2api._json(response)
	data = body.get('data')
	if response.status_code == 401:
		raise LunaSiteError('露娜登录令牌已失效，请更新访问令牌后重试')
	if not response.is_success or type(body.get('code')) is not int or body['code'] != 0 or not isinstance(data, dict):
		message = body.get('message')
		raise LunaSiteError(str(message) if isinstance(message, str) and message else f'露娜接口异常（HTTP {response.status_code}）')
	return data


def _number(value, label: str, *, integer: bool = False, minimum: float = 0) -> int | float:
	valid_type = type(value) is int if integer else type(value) in (int, float)
	if not valid_type or not math.isfinite(value) or value < minimum:
		raise LunaSiteError(f'露娜返回的{label}无效')
	return value


async def read_state(client: httpx.AsyncClient, token: str, timezone: str) -> dict:
	response = await client.get(
		STATUS_PATH,
		headers={'Authorization': f'Bearer {token}'},
		params={'timezone': timezone},
		follow_redirects=False,
	)
	data = _accepted(response)
	state = {
		'balance': _number(data.get('balance'), '免费额度'),
		'cost': _number(data.get('cost'), '抽卡消耗'),
		'daily_limit': _number(data.get('daily_limit'), '每日抽卡次数', integer=True),
		'draws_used': _number(data.get('draws_used'), '已用抽卡次数', integer=True),
		'draws_available': _number(data.get('draws_available'), '可用抽卡次数', integer=True),
	}
	for key in ('used_api', 'checked_in', 'posted_message'):
		value = data.get(key)
		if type(value) is not bool:
			raise LunaSiteError(f'露娜未返回有效的{key}状态')
		state[key] = value
	return state


async def draw(client: httpx.AsyncClient, token: str) -> dict:
	response = await client.post(
		DRAW_PATH, headers={'Authorization': f'Bearer {token}'}, follow_redirects=False,
	)
	data = _accepted(response)
	name = data.get('card_name')
	code = data.get('card_code')
	reward = data.get('reward')
	balance = data.get('balance')
	return {
		'card_name': name if isinstance(name, str) else None,
		'card_code': code if isinstance(code, str) else None,
		'reward': _number(reward, '卡牌奖励') if type(reward) in (int, float) else None,
		'balance': _number(balance, '抽卡后免费额度') if type(balance) in (int, float) else None,
	}


async def first_active_category(client: httpx.AsyncClient) -> int:
	response = await client.get(CATEGORIES_PATH, follow_redirects=False)
	data = _accepted(response)
	items = data.get('items')
	if not isinstance(items, list):
		raise LunaSiteError('露娜论坛未返回可用分区')
	for item in items:
		if isinstance(item, dict) and item.get('is_active') is True and type(item.get('id')) is int:
			return item['id']
	raise LunaSiteError('露娜论坛目前没有可发帖的分区')


async def publish_forum_post(
	client: httpx.AsyncClient,
	*,
	category_id: int,
	title: str,
	content: str,
) -> None:
	response = await client.post(
		POST_PATH,
		json={'category_id': category_id, 'title': title, 'content': content},
		follow_redirects=False,
	)
	_accepted(response)


def validate_forum_text(title: str | None, content: str | None) -> tuple[str, str] | None:
	if title is None and content is None:
		return None
	if not isinstance(title, str) or not isinstance(content, str):
		raise LunaSiteError('发帖需要同时填写标题和正文')
	title, content = title.strip(), content.strip()
	if not title or not content:
		raise LunaSiteError('发帖需要同时填写标题和正文')
	if len(title) > 150 or len(content) > 20000:
		raise LunaSiteError('论坛标题最多 150 字，正文最多 20000 字')
	if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', title + content):
		raise LunaSiteError('论坛内容包含不支持的控制字符')
	return title, content
