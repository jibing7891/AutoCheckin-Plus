"""Luna lucky-card and forum behavior, using the public site's observed routes."""
from collections import deque
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import json

import httpx
import pytest
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from panel import luna_cards, newapi, sub2api
from panel.service import CheckInService
from panel.store import AccountStore


ORIGIN = 'https://freeapi.site'
STATUS = '/api/v1/user/card-draw'
DRAW = '/api/v1/user/card-draw'
CATEGORIES = '/api/v1/community/categories'
POST = '/api/v1/community/posts'


def response(data, *, code=0, status_code=200):
	return httpx.Response(status_code, json={'code': code, 'message': 'success', 'data': data})


def state(*, used=0, available=0, balance=1000, posted=False, checked=True, limit=4):
	return response({
		'balance': balance,
		'cost': 100,
		'daily_limit': limit,
		'draws_used': used,
		'draws_available': available,
		'used_api': True,
		'checked_in': checked,
		'posted_message': posted,
	})


@pytest.fixture
def site(monkeypatch):
	queue = deque()
	requests = []

	def handler(request):
		requests.append(request)
		if not queue:
			raise AssertionError(f'Unexpected request: {request.method} {request.url.path}')
		method, path, result = queue.popleft()
		assert request.method == method
		assert request.url.path == path
		assert request.url.host == 'freeapi.site'
		if isinstance(result, Exception):
			raise result
		return result

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)

	def expect(*responses):
		queue.extend(responses)
		return requests

	yield expect
	assert not queue, 'Missing expected HTTP requests'


def test_lucky_cards_are_scoped_to_the_observed_https_site():
	assert luna_cards.matches_site(ORIGIN)
	assert not luna_cards.matches_site('https://freeapi.site.example.test')
	assert not luna_cards.matches_site('http://freeapi.site')
	assert not luna_cards.matches_site('https://other.test')


async def test_state_sends_browser_timezone_and_reads_the_exact_progress(site):
	requests = site(('GET', STATUS, state(available=3)))
	async with sub2api._client(ORIGIN, 'token') as client:
		result = await luna_cards.read_state(client, 'token', 'Asia/Shanghai')

	assert result == {
		'balance': 1000, 'cost': 100, 'daily_limit': 4, 'draws_used': 0,
		'draws_available': 3, 'used_api': True, 'checked_in': True, 'posted_message': False,
	}
	assert requests[0].url.params['timezone'] == 'Asia/Shanghai'
	assert requests[0].headers['authorization'] == 'Bearer token'


async def test_daily_draws_consume_only_already_available_tries(site, tmp_path):
	requests = site(
		('GET', STATUS, state(available=2, balance=1000)),
		('POST', DRAW, response({'card_name': '欧皇', 'card_code': 'A', 'reward': 888, 'balance': 900})),
		('GET', STATUS, state(used=1, available=1, balance=900)),
		('POST', DRAW, response({'card_name': '小丑', 'card_code': 'B', 'reward': 0, 'balance': 800})),
		('GET', STATUS, state(used=2, available=0, balance=800)),
	)
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	service = CheckInService(store)
	service.check_in = AsyncMock(return_value=newapi.Outcome(True, checked_in=False))

	result = await service.lucky_cards(account.id, timezone='Asia/Shanghai')

	assert result['success'] is True
	assert [card['card_name'] for card in result['draws']] == ['欧皇', '小丑']
	assert result['balance'] == 800 and result['draws_available'] == 0
	assert result['used_api'] is True
	assert [request.url.path for request in requests] == [STATUS, DRAW, STATUS, DRAW, STATUS]
	assert store.get(account.id).last_quota == 800
	assert store.get(account.id).last_lucky_cards == result['draws']
	service.check_in.assert_awaited_once_with(account.id)


async def test_failed_checkin_keeps_automatic_draw_attempt_retryable(site, tmp_path):
	site(('GET', STATUS, state(available=0, checked=False)))
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	service = CheckInService(store)
	service.check_in = AsyncMock(return_value=newapi.Outcome(False, error='签到接口暂时失败'))

	result = await service.lucky_cards(account.id, timezone='Asia/Shanghai')

	assert result['success'] is False
	assert result['checkin_error'] == '签到接口暂时失败'
	assert store.get(account.id).last_lucky_auto_success is False
	assert store.get(account.id).lucky_auto_failures == 1


async def test_successful_draw_is_persisted_when_a_later_draw_fails(site, tmp_path):
	site(
		('GET', STATUS, state(available=2, balance=1000)),
		('POST', DRAW, response({'card_name': '欧皇', 'card_code': 'A', 'reward': 888, 'balance': 900})),
		('GET', STATUS, state(used=1, available=1, balance=900)),
		('POST', DRAW, response({'message': '抽卡次数不足'}, code=1, status_code=400)),
	)
	db_path = tmp_path / 'accounts.db'
	store = AccountStore(db_path)
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	service = CheckInService(store)
	service.check_in = AsyncMock(return_value=newapi.Outcome(True, checked_in=False))

	result = await service.lucky_cards(account.id, timezone='Asia/Shanghai')

	assert result['success'] is False
	assert [card['card_name'] for card in result['draws']] == ['欧皇']
	assert AccountStore(db_path).get(account.id).last_lucky_cards == result['draws']


def test_lucky_results_accumulate_for_local_day_and_empty_draw_keeps_history(tmp_path):
	db_path = tmp_path / 'accounts.db'
	store = AccountStore(db_path)
	account = store.create(name='Luna', base_url=ORIGIN)
	first = {'card_name': '第一张', 'card_code': 'A', 'reward': 5, 'balance': 900}
	second = {'card_name': '第二张', 'card_code': 'B', 'reward': 0, 'balance': 800}

	store.record_lucky_cards(account.id, [first], timezone_name='Asia/Shanghai')
	store.record_lucky_cards(account.id, [], timezone_name='Asia/Shanghai')
	store.record_lucky_cards(account.id, [second], timezone_name='Asia/Shanghai')

	saved = AccountStore(db_path).get(account.id)
	assert saved.last_lucky_cards == [first, second]
	assert saved.last_lucky_cards_at


def test_lucky_results_from_a_previous_local_day_are_replaced(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(name='Luna', base_url=ORIGIN)
	previous = {'card_name': '昨天', 'card_code': 'OLD', 'reward': 1, 'balance': 990}
	today = {'card_name': '今天', 'card_code': 'NEW', 'reward': 2, 'balance': 980}
	store.record_lucky_cards(account.id, [previous], timezone_name='Asia/Shanghai')
	previous_day = (datetime.now(ZoneInfo('Asia/Shanghai')) - timedelta(days=1)).isoformat()
	with store._conn() as connection:
		connection.execute(
			'UPDATE accounts SET last_lucky_cards_at = ? WHERE id = ?',
			(previous_day, account.id),
		)

	store.record_lucky_cards(account.id, [today], timezone_name='Asia/Shanghai')

	assert store.get(account.id).last_lucky_cards == [today]


async def test_draws_follow_site_available_count_beyond_base_daily_limit(site, tmp_path):
	site(
		('GET', STATUS, state(available=3, limit=1)),
		('POST', DRAW, response({'card_name': '第一张', 'card_code': 'A', 'reward': 5, 'balance': 900})),
		('GET', STATUS, state(used=1, available=2, balance=900, limit=1)),
		('POST', DRAW, response({'card_name': '第二张', 'card_code': 'B', 'reward': 10, 'balance': 800})),
		('GET', STATUS, state(used=2, available=1, balance=800, limit=1)),
		('POST', DRAW, response({'card_name': '第三张', 'card_code': 'C', 'reward': 15, 'balance': 700})),
		('GET', STATUS, state(used=3, available=0, balance=700, limit=1)),
	)
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	service = CheckInService(store)
	service.check_in = AsyncMock(return_value=newapi.Outcome(True, checked_in=False))

	result = await service.lucky_cards(account.id, timezone='Asia/Shanghai')

	assert result['success'] is True
	assert [card['card_name'] for card in result['draws']] == ['第一张', '第二张', '第三张']
	assert store.get(account.id).last_lucky_cards == result['draws']


async def test_concurrent_lucky_card_request_for_same_account_is_rejected(site, tmp_path):
	site(('GET', STATUS, state(available=0)))
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	service = CheckInService(store)
	entered_checkin = asyncio.Event()
	continue_checkin = asyncio.Event()

	async def wait_for_checkin(_account_id):
		entered_checkin.set()
		await continue_checkin.wait()
		return newapi.Outcome(True, checked_in=False)

	service.check_in = AsyncMock(side_effect=wait_for_checkin)
	first = asyncio.create_task(service.lucky_cards(account.id, timezone='Asia/Shanghai'))
	await entered_checkin.wait()
	second = await service.lucky_cards(account.id, timezone='Asia/Shanghai')
	continue_checkin.set()
	result = await first

	assert second['success'] is False and '正在抽取' in second['error']
	assert result['success'] is True and result['draws'] == []
	service.check_in.assert_awaited_once_with(account.id)


async def test_optional_forum_post_uses_active_category_and_unlocks_a_draw(site, tmp_path):
	requests = site(
		('GET', STATUS, state(available=1)),
		('POST', DRAW, response({'card_name': '欧皇', 'card_code': 'A', 'reward': 888, 'balance': 900})),
		('GET', STATUS, state(used=1, balance=900)),
		('GET', CATEGORIES, response({'items': [
			{'id': 7, 'is_active': False}, {'id': 3, 'is_active': True},
		]})),
		('GET', STATUS, state(used=1, balance=900)),
		('POST', POST, response({'item': {'id': 9}})),
		('GET', STATUS, state(used=1, available=1, balance=900, posted=True)),
		('POST', DRAW, response({'card_name': '小丑', 'card_code': 'B', 'reward': 0, 'balance': 800})),
		('GET', STATUS, state(used=2, balance=800, posted=True)),
	)
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='Luna', base_url=ORIGIN, login_method='access_token', access_token='token',
	)
	store.update_lucky_card_settings(
		account.id, enabled=True, title='每日打卡', content='祝大家好运',
	)
	service = CheckInService(store)
	service.check_in = AsyncMock(return_value=newapi.Outcome(True, checked_in=False))

	result = await service.lucky_cards(account.id, timezone='Asia/Shanghai')

	assert result['success'] is True and result['forum_posted'] is True
	assert [card['card_name'] for card in result['draws']] == ['欧皇', '小丑']
	assert json.loads(requests[5].content) == {
		'category_id': 3, 'title': '每日打卡', 'content': '祝大家好运',
	}
	assert all(request.headers['authorization'] == 'Bearer token' for request in requests if request.url.path != CATEGORIES)
	assert store.get(account.id).last_quota == 800


def test_forum_post_requires_both_fields_and_checks_site_limits():
	assert luna_cards.validate_forum_text(None, None) is None
	with pytest.raises(ValueError, match='同时填写'):
		luna_cards.validate_forum_text('title', None)
	with pytest.raises(ValueError, match='150'):
		luna_cards.validate_forum_text('x' * 151, 'body')
