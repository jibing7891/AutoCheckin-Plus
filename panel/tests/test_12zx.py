"""12ZX grants main-site points separately from the relay's quota ledger."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from panel import newapi
from panel.service import CheckInService
from panel.store import AccountStore


SITE = 'https://api.12zx.net'
CHECKIN = '/api/user/checkin'


@pytest.fixture
def status_reply(monkeypatch):
	def wire(data):
		requests = []

		def handler(request):
			requests.append((request.method, request.url.path))
			if request.url.path == '/api/log/self':
				return httpx.Response(200, json={'success': True, 'data': [
					{'type': 4, 'content': '用户签到，获得额度', 'created_at': 1},
				]})
			return httpx.Response(200, json={'success': True, 'data': data})

		def client(base_url, **_):
			return httpx.AsyncClient(base_url=base_url, transport=httpx.MockTransport(handler))

		monkeypatch.setattr(newapi, '_client', client)
		return requests

	return wire


@pytest.mark.parametrize('fields,expected', [
	({'today_checked_in': True}, True),
	({'today_checked_in': False}, False),
	({'today_checked_in': 'false'}, None),
	({'checked_in_today': False}, False),
])
async def test_daily_flag_requires_a_boolean_and_points_do_not_price_quota(status_reply, fields, expected):
	requests = status_reply({'enabled': True, 'reward_points': 64, **fields})
	status = await newapi.checkin_status(SITE, CHECKIN)

	assert requests == [('GET', CHECKIN)]
	assert status.today is expected
	assert status.awarded_today is None and status.reward is None


@pytest.mark.parametrize('checked', [True, False])
async def test_main_site_status_decides_the_saved_result_without_reading_quota_logs(
	tmp_path, monkeypatch, status_reply, checked,
):
	today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
	records = [{'checkin_date': (today - timedelta(days=1)).isoformat()}]
	if checked:
		records.append({'checkin_date': today.isoformat()})
	requests = status_reply({
		'today_checked_in': checked, 'enabled': True, 'date': today.isoformat(),
		'records': records, 'continuous_days': len(records), 'total_days': len(records),
		'reward_points': 64 if checked else 0,
	})
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='Example', base_url=SITE)
	service = CheckInService(store)
	site = newapi.SiteInfo(base_url=SITE, status_path=CHECKIN, checkin_path=CHECKIN)
	receipt = newapi.Outcome(True, checked_in=True, after_quota=518.52)
	monkeypatch.setattr(service, '_attempt', AsyncMock(return_value=(receipt, site)))

	result = await service.check_in(account.id)
	saved = store.get(account.id)

	assert requests == [('GET', CHECKIN)]
	assert result.success is saved.last_success is checked
	assert (saved.last_error is None) is checked
	assert saved.last_quota == 518.52 and result.awarded is None


@pytest.mark.parametrize('checked', [True, False])
async def test_check_in_never_posts_when_12zx_confirms_today_was_already_claimed(monkeypatch, checked):
	requests = []
	state = {'checked': checked}

	def handler(request):
		requests.append((request.method, request.url.path))
		if request.url.path == '/api/user/self':
			return httpx.Response(200, json={'success': True, 'data': {'quota': 259_260_000}})
		if request.url.path == CHECKIN and request.method == 'GET':
			return httpx.Response(200, json={'success': True, 'data': {'today_checked_in': state['checked']}})
		if request.url.path == CHECKIN and request.method == 'POST':
			state['checked'] = True
			return httpx.Response(200, json={'success': True})
		raise AssertionError(f'unexpected request {request.method} {request.url.path}')

	def client(base_url, **_):
		return httpx.AsyncClient(base_url=base_url, transport=httpx.MockTransport(handler), cookies={'session': 'session'})

	monkeypatch.setattr(newapi, '_client', client)
	site = newapi.SiteInfo(base_url=SITE, checkin_path=CHECKIN, status_path=CHECKIN)
	result = await newapi.check_in(newapi.Login(base_url=SITE, session='session'), site)

	assert requests.count(('POST', CHECKIN)) == (0 if checked else 1)
	if checked:
		assert result.success and result.checked_in is False and result.after_quota == 518.52
	else:
		assert result.success and result.checked_in is True and result.after_quota == 518.52
		assert requests == [('GET', '/api/user/self'), ('GET', CHECKIN), ('POST', CHECKIN), ('GET', '/api/user/self')]


async def test_check_in_fails_closed_when_12zx_today_status_is_unavailable(monkeypatch):
	requests = []

	def handler(request):
		requests.append((request.method, request.url.path))
		if request.url.path == '/api/user/self':
			return httpx.Response(200, json={'success': True, 'data': {'quota': 259_260_000}})
		if request.url.path == CHECKIN and request.method == 'GET':
			return httpx.Response(200, json={'success': True, 'data': {}})
		raise AssertionError(f'unexpected request {request.method} {request.url.path}')

	def client(base_url, **_):
		return httpx.AsyncClient(base_url=base_url, transport=httpx.MockTransport(handler), cookies={'session': 'session'})

	monkeypatch.setattr(newapi, '_client', client)
	site = newapi.SiteInfo(base_url=SITE, checkin_path=CHECKIN, status_path=CHECKIN)
	result = await newapi.check_in(newapi.Login(base_url=SITE, session='session'), site)

	assert not result.success
	assert result.error == '未能确认 12ZX 主站今日签到状态，暂未提交签到'
	assert requests == [('GET', '/api/user/self'), ('GET', CHECKIN)]
