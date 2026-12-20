from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import httpx
import pytest
from fastapi.testclient import TestClient

from panel import luna_lasso, scheduler, service, sub2api
from panel.app import create_app
from panel.service import CheckInService
from panel.store import AccountStore


@pytest.fixture
def game(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='露娜', base_url='https://freeapi.site', login_method='access_token', access_token='demo',
	)
	game = SimpleNamespace(
		store=store, account_id=account.id, service=CheckInService(store), remaining=3,
		balance=3200, starts=0, start_requests=0, start_connect_timeouts=0,
		fail_start_read_timeout=False, ropes=0, finishes=0, roped=True, sleeps=[],
		now=datetime(2026, 12, 6, 10, 0, tzinfo=luna_lasso.LASSO_TZ),
	)
	monkeypatch.setattr(service, '_pot_now', lambda: game.now)

	async def no_sleep(seconds):
		game.sleeps.append(seconds)
		return None

	monkeypatch.setattr(service.asyncio, 'sleep', no_sleep)

	def handler(request):
		assert request.url.host == 'freeapi.site'
		assert request.headers['authorization'] == 'Bearer demo'
		if request.url.path == luna_lasso.STATUS_PATH:
			assert request.method == 'GET'
			return httpx.Response(200, json={'code': 0, 'data': {
				'remaining': game.remaining, 'used': 3 - game.remaining, 'daily_limit': 3,
				'success_probability': 30, 'reward': 200,
				'duration_seconds': 5, 'required_taps': 20,
			}})
		if request.url.path == luna_lasso.START_PATH:
			assert request.method == 'POST'
			game.start_requests += 1
			if game.start_connect_timeouts:
				game.start_connect_timeouts -= 1
				raise httpx.ConnectTimeout('connect timeout', request=request)
			if game.fail_start_read_timeout:
				game.fail_start_read_timeout = False
				raise httpx.ReadTimeout('read timeout', request=request)
			game.starts += 1
			game.remaining -= 1
			return httpx.Response(200, json={'code': 0, 'data': {'id': str(game.starts)}})
		if request.url.path == luna_lasso.ROPE_PATH:
			assert request.method == 'POST'
			game.ropes += 1
			return httpx.Response(200, json={'code': 0, 'data': {'roped': game.roped}})
		assert (request.method, request.url.path) == ('POST', luna_lasso.FINISH_PATH)
		game.finishes += 1
		game.balance += 200
		return httpx.Response(200, json={'code': 0, 'data': {
			'success': True, 'reward': 200, 'balance': game.balance, 'taps': 20,
		}})

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, transport=httpx.MockTransport(handler),
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)
	return game


async def test_status_read_is_read_only_when_auto_play_is_disabled(game):
	result = await game.service.luna_lasso(game.account_id, auto_play=True)

	assert result['status']['remaining'] == 3
	assert result['enabled'] is False
	assert result['last_auto'] is None
	assert (game.starts, game.ropes, game.finishes) == (0, 0, 0)


async def test_auto_play_uses_remaining_tries_once_and_saves_the_summary(game):
	assert game.store.set_luna_lasso_enabled(game.account_id, True)

	result = await game.service.luna_lasso(game.account_id, auto_play=True)

	assert (game.starts, game.ropes, game.finishes) == (3, 3, 3)
	assert result['status']['remaining'] == 0
	assert result['last_auto']['day'] == '2026-12-06'
	assert len(result['last_auto']['result']['attempts']) == 3
	assert result['last_auto']['result']['total_reward'] == 600
	assert game.store.get(game.account_id).last_quota == 3800
	assert game.sleeps == [2.5, 5, 2.5, 5, 2.5, 5]

	await game.service.luna_lasso(game.account_id, auto_play=True)
	assert game.starts == 3


async def test_auto_play_retries_a_connection_timeout_before_start(game):
	game.store.set_luna_lasso_enabled(game.account_id, True)
	game.start_connect_timeouts = 1

	result = await game.service.luna_lasso(game.account_id, auto_play=True)

	assert result['error'] is None
	assert game.start_requests == 4
	assert game.starts == 3
	assert result['last_auto']['result']['remaining'] == 0


async def test_auto_play_names_the_failed_phase_without_replaying_read_timeout(game):
	game.store.set_luna_lasso_enabled(game.account_id, True)
	game.fail_start_read_timeout = True

	result = await game.service.luna_lasso(game.account_id, auto_play=True)

	assert '启动本局时网络请求失败（ReadTimeout）' in result['error']
	assert game.start_requests == 1
	assert game.starts == 0
	assert result['status']['remaining'] == 3
	assert result['last_auto']['result']['attempts'] == []


async def test_failed_empty_auto_run_can_be_retried_once_when_site_reports_no_attempt_used(game):
	game.store.set_luna_lasso_enabled(game.account_id, True)
	game.fail_start_read_timeout = True
	failed = await game.service.luna_lasso(game.account_id, auto_play=True)
	assert '启动本局时网络请求失败（ReadTimeout）' in failed['error']
	assert failed['last_auto']['result']['attempts'] == []
	assert failed['status']['used'] == 0

	app = create_app(store=game.store, service=game.service)
	url = f'/api/accounts/{game.account_id}/luna-lasso'

	with TestClient(app, base_url='http://127.0.0.1') as client:
		unchanged = client.get(url).json()
		assert unchanged['last_auto']['result']['attempts'] == []
		assert game.starts == 0

		retried = client.put(url, json={'enabled': True, 'retry_failed': True}).json()
		assert retried['error'] is None
		assert retried['last_auto']['result']['retry_count'] == 1
		assert len(retried['last_auto']['result']['attempts']) == 3
		assert game.starts == 3

		rejected = client.put(url, json={'enabled': True, 'retry_failed': True}).json()
		assert '不满足重试条件' in rejected['error']
		assert game.starts == 3


async def test_failed_rope_consumes_one_try_then_refreshes_status(game):
	game.store.set_luna_lasso_enabled(game.account_id, True)
	game.roped = False

	result = await game.service.luna_lasso(game.account_id, auto_play=True)

	assert game.starts == 3
	assert game.ropes == 3
	assert game.finishes == 0
	assert game.sleeps == [2.5, 2.5, 2.5]
	assert result['last_auto']['result']['attempts'][0]['missed'] is True


def test_settings_route_enables_auto_play_and_status_reads_stay_read_only(game):
	app = create_app(store=game.store, service=game.service)
	with TestClient(app, base_url='http://127.0.0.1') as client:
		url = f'/api/accounts/{game.account_id}/luna-lasso'
		account = client.get('/api/accounts').json()[0]
		assert account['supports_luna_lasso'] is True
		assert account['luna_lasso_enabled'] is False
		assert client.get(url).json()['status']['remaining'] == 3
		assert game.starts == 0
		response = client.put(url, json={'enabled': True})
		assert response.status_code == 200
		assert response.json()['enabled'] is True
		assert game.starts == 3
		assert client.put(url, json={'enabled': False}).json()['enabled'] is False
		assert game.starts == 3


def test_lasso_settings_are_scoped_to_the_luna_origin(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	luna = store.create(name='露娜', base_url='https://freeapi.site')
	other = store.create(name='Other', base_url='https://other.example')

	assert luna.luna_lasso_enabled is False
	assert store.set_luna_lasso_enabled(luna.id, True)
	assert not store.set_luna_lasso_enabled(other.id, True)
	store.update(luna.id, base_url='https://other.example')
	assert store.get(luna.id).luna_lasso_enabled is False
	assert store.reserve_luna_lasso_auto(luna.id, '2026-12-06') is False


def test_lasso_auto_run_reservation_is_serialized_and_persists_its_result(tmp_path):
	db_path = tmp_path / 'accounts.db'
	store = AccountStore(db_path)
	account = store.create(name='露娜', base_url='https://freeapi.site')
	store.set_luna_lasso_enabled(account.id, True)

	def reserve(_index):
		return AccountStore(db_path).reserve_luna_lasso_auto(account.id, '2026-12-06')

	with ThreadPoolExecutor(max_workers=8) as executor:
		reservations = list(executor.map(reserve, range(16)))
	assert reservations.count(True) == 1

	result = {'attempts': [], 'remaining': 0, 'total_reward': 0, 'error': None}
	assert store.save_luna_lasso_auto_result(account.id, '2026-12-06', result)
	assert AccountStore(db_path).luna_lasso_auto_result(account.id) == ('2026-12-06', result)


async def test_scheduler_runs_auto_lasso_once_per_china_day(game, monkeypatch):
	class Clock(datetime):
		@classmethod
		def now(cls, tz=None):
			return game.now.astimezone(tz)

	monkeypatch.setattr(scheduler, 'datetime', Clock)
	monkeypatch.setattr(scheduler, 'due', lambda account: False)
	monkeypatch.setattr(scheduler, 'lucky_cards_due', lambda account: False)
	game.store.set_luna_lasso_enabled(game.account_id, True)

	await scheduler.run_once(game.store, game.service)
	await scheduler.run_once(game.store, game.service)

	assert game.starts == 3
	assert scheduler.luna_lasso_due(game.store.get(game.account_id), game.now) is False


async def test_scheduler_due_requires_opt_in_and_saved_credentials(game):
	account = game.store.get(game.account_id)
	assert scheduler.luna_lasso_due(account, game.now) is False
	assert not scheduler.luna_lasso_due(account.__class__(**{
		**account.__dict__, 'luna_lasso_enabled': True, 'access_token': None, 'session': None,
	}), game.now)
