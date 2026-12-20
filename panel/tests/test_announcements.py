import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import announcements
from panel.app import create_app
from panel.service import CheckInService
from panel.store import AccountStore


def test_newapi_announcements_and_notice_are_normalized():
	items = announcements._newapi_announcements({
		'success': True,
		'data': {
			'announcements_enabled': True,
			'announcements': [
				{'id': 17, 'type': 'warning', 'content': '维护通知', 'extra': '今晚维护', 'publishDate': '2026-12-08'},
				{'id': 18, 'content': '   '},
				None,
			],
		},
	})

	assert len(items) == 1
	assert items[0].external_id == 'newapi:id:17'
	assert items[0].title == 'warning'
	assert items[0].content == '维护通知\n\n今晚维护'
	assert items[0].published_at == '2026-12-08'

	notice = announcements._notice_announcement({'success': True, 'data': '站点运行通知'})
	assert notice is not None and notice.title == '站点公告'
	assert notice.content == '站点运行通知'
	assert announcements._notice_announcement({'success': True, 'data': '  '}) is None
	assert announcements._is_recent((datetime.now(timezone.utc) - timedelta(days=8)).isoformat()) is False
	assert announcements._is_recent((datetime.now(timezone.utc) - timedelta(days=1)).isoformat()) is True
	assert announcements._is_recent(None) is True


def test_apifuli_source_uses_only_pinned_guestbook_messages(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='福利站', base_url='https://apifuli.com')
	requested = []

	def handler(request: httpx.Request) -> httpx.Response:
		requested.append((request.url.path, dict(request.url.params)))
		return httpx.Response(200, json={
			'code': 0,
			'data': {'items': [
				{'id': 102, 'content': '站长新通知', 'created_at': '2026-12-08T08:00:00+08:00', 'is_pinned': True},
				{'id': 121, 'content': '普通留言', 'created_at': '2026-12-08T08:10:00+08:00', 'is_pinned': False},
			]},
		})

	monkeypatch.setattr(
		announcements.sub2api,
		'_client',
		lambda base_url, access_token=None: httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
		),
	)
	result = asyncio.run(announcements._fetch_apifuli(account))

	assert result.status == 'success'
	assert result.source_type == 'apifuli_guestbook'
	assert [item.external_id for item in result.announcements] == ['guestbook:id:102']
	assert result.announcements[0].content == '站长新通知'
	assert requested == [('/api/v1/guestbook', {'page': '1', 'page_size': '50'})]


@pytest.mark.asyncio
async def test_newapi_fetch_uses_the_public_announcement_endpoints(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='New API', base_url='https://newapi.test')
	requested = []

	def handler(request: httpx.Request) -> httpx.Response:
		requested.append(request.url.path)
		if request.url.path == '/api/status':
			return httpx.Response(200, json={
				'success': True,
				'data': {'announcements': [{'id': 3, 'content': '结构化公告'}]},
			})
		return httpx.Response(200, json={'success': True, 'data': '站点通知'})

	monkeypatch.setattr(
		announcements.newapi,
		'_client',
		lambda base_url, **kwargs: httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
		),
	)
	result = await announcements._fetch_newapi(account)

	assert result is not None and result.status == 'success'
	assert [item.content for item in result.announcements] == ['结构化公告', '站点通知']
	assert requested == ['/api/status', '/api/notice']


@pytest.mark.asyncio
async def test_standalone_notice_is_used_when_status_route_is_absent(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='Notice-only', base_url='https://notice.test')

	def handler(request: httpx.Request) -> httpx.Response:
		if request.url.path == '/api/status':
			return httpx.Response(404, json={'detail': 'Not Found'})
		return httpx.Response(200, json={'success': True, 'data': '当前站点通知'})

	monkeypatch.setattr(
		announcements.newapi,
		'_client',
		lambda base_url, **kwargs: httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
		),
	)
	result = await announcements._fetch_newapi(account)

	assert result is not None and result.source_type == 'newapi_notice'
	assert [item.content for item in result.announcements] == ['当前站点通知']


@pytest.mark.asyncio
async def test_sub2api_fetch_uses_saved_token_and_keeps_upstream_read_state_local(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='Sub2API', base_url='https://sub2api.test', access_token='saved-token')
	requested = []
	client_arguments = []

	def handler(request: httpx.Request) -> httpx.Response:
		requested.append((request.url.path, dict(request.url.params), request.headers.get('Authorization')))
		return httpx.Response(200, json={'code': 0, 'data': {'items': [{
			'id': 5, 'title': '账号公告', 'content': '已读但仍保留在公告列表', 'read_at': '2026-12-08T00:00:00+08:00',
		}]}})

	def mock_client(base_url, access_token=None):
		client_arguments.append((base_url, access_token))
		return httpx.AsyncClient(
			base_url=base_url,
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
			transport=httpx.MockTransport(handler),
		)

	monkeypatch.setattr(announcements.sub2api, '_client', mock_client)
	result = await announcements._fetch_sub2api(account)

	assert result is not None and result.status == 'success'
	assert result.announcements[0].content == '已读但仍保留在公告列表'
	assert client_arguments == [('https://sub2api.test', 'saved-token')]
	assert requested == [('/api/v1/announcements', {}, 'Bearer saved-token')]


def test_sub2api_announcements_support_common_payload_shapes():
	items = announcements._sub2api_announcements({
		'code': 0,
		'data': {'items': [{'id': 7, 'title': '更新', 'message': '新功能已经上线'}]},
	})
	assert items is not None and len(items) == 1
	assert items[0].external_id == 'sub2api:id:7'
	assert items[0].content == '新功能已经上线'
	assert announcements._sub2api_announcements({'code': 0, 'data': []}) == []
	assert announcements._sub2api_announcements({'code': 1, 'message': 'failed'}) is None


def test_first_announcement_scan_is_a_baseline_and_later_items_deduplicate(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	base_url = 'https://site.test'
	store.create(name='A', base_url=base_url)
	old = {'external_id': 'api:id:1', 'title': '旧公告', 'content': '当前公告'}
	new = {'external_id': 'api:id:2', 'title': '新公告', 'content': '刚发布'}

	assert store.save_announcement_scan(base_url, '站点 A', 'newapi', [old]) == 0
	first = store.announcement_snapshot()
	assert first['unread_count'] == 0
	assert first['items'][0]['is_read'] is True

	assert store.save_announcement_scan(base_url, '站点 A', 'newapi', [old, new]) == 1
	assert store.save_announcement_scan(base_url, '站点 A', 'newapi', [old, new]) == 0
	second = store.announcement_snapshot()
	assert second['unread_count'] == 1
	new_item = next(item for item in second['items'] if item['external_id'] == 'api:id:2')
	assert new_item['is_read'] is False
	assert store.mark_announcement_read(new_item['id']) is True
	assert store.announcement_snapshot()['unread_count'] == 0
	assert store.mark_all_announcements_read() == 0


def test_old_announcement_is_saved_as_read_instead_of_notifying(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	base_url = 'https://site.test'
	store.create(name='A', base_url=base_url)
	assert store.save_announcement_scan(base_url, '站点 A', 'newapi', []) == 0
	assert store.save_announcement_scan(
		base_url, '站点 A', 'newapi',
		[{'external_id': 'api:id:old', 'title': '旧公告', 'content': '历史内容', 'notify': False}],
	) == 0
	snapshot = store.announcement_snapshot()
	assert snapshot['unread_count'] == 0
	assert snapshot['items'][0]['is_read'] is True


def test_site_announcements_are_kept_until_its_last_account_is_deleted(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	first = store.create(name='A', base_url='https://freeapi.site')
	second = store.create(name='B', base_url='https://freeapi.site/', enabled=False)
	other = store.create(name='C', base_url='https://other.test')
	store.save_announcement_scan('https://freeapi.site', 'Free API', 'newapi', [
		{'external_id': 'notice:1', 'title': '已读公告', 'content': '保留已读状态'},
	])
	store.save_announcement_scan(first.base_url, 'Free API', 'newapi', [
		{'external_id': 'notice:2', 'title': '未读公告', 'content': '新消息'},
	])
	store.record_announcement_source(first.base_url, 'Free API', 'sub2api', 'error', 'HTTP 522')
	store.save_announcement_scan('https://other.test', 'Other', 'newapi', [
		{'external_id': 'notice:2', 'title': '其他站点', 'content': '不受影响'},
	])
	client = TestClient(create_app(store=store, service=CheckInService(store)), base_url='http://127.0.0.1')
	before = client.get('/api/announcements').json()
	assert before['unread_count'] == 1 and len(before['items']) == 3
	assert client.delete(f'/api/accounts/{first.id}?forget_profile=false').status_code == 200
	assert client.get('/api/announcements').json() == before
	assert client.delete(f'/api/accounts/{second.id}?forget_profile=false').status_code == 200
	snapshot = client.get('/api/announcements').json()
	assert [item['base_url'] for item in snapshot['items']] == ['https://other.test']
	assert [source['base_url'] for source in snapshot['sources']] == ['https://other.test']
	assert snapshot['unread_count'] == 0
	assert store.get(other.id) is not None
	store.create(name='Back', base_url=first.base_url)
	assert store.save_announcement_scan(first.base_url, 'Free API', 'newapi', [
		{'external_id': 'notice:3', 'content': '重新添加后的首次检查'},
	]) == 0


def test_site_change_prunes_old_site_after_its_last_account_moves(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	first = store.create(name='A', base_url='https://old.test')
	second = store.create(name='B', base_url='https://old.test')
	store.save_announcement_scan('https://old.test', 'Old', 'newapi', [
		{'external_id': 'notice:1', 'title': '旧站公告', 'content': '应在最后账号迁出后清理'},
	])

	store.update(first.id, base_url='https://new.test')
	assert len(store.announcement_snapshot()['items']) == 1
	store.update(second.id, base_url='https://new.test')

	assert store.announcement_snapshot()['items'] == []
	assert store.announcement_snapshot()['sources'] == []


def test_startup_reconciles_sites_whose_accounts_were_already_deleted(tmp_path: Path):
	db_path = tmp_path / 'test.db'
	store = AccountStore(db_path)
	store.create(name='A', base_url='https://freeapi.site')
	store.save_announcement_scan('https://freeapi.site', 'Free API', 'newapi', [
		{'external_id': 'notice:1', 'title': '旧公告', 'content': '历史缓存'},
	])
	store.record_announcement_source('https://offline.test', 'Offline', 'newapi', 'error', 'HTTP 522')
	with sqlite3.connect(db_path) as conn:
		conn.execute('DELETE FROM accounts')

	snapshot = AccountStore(db_path).announcement_snapshot()
	assert snapshot == {'items': [], 'unread_count': 0, 'sources': []}


def test_announcement_cleanup_respects_shared_ninek_site_aliases(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	relay = 'https://ninek.eu.cc/relay'
	first = store.create(name='A', base_url=relay)
	last = store.create(name='B', base_url='https://ninek.eu.cc/api/v1')
	store.save_announcement_scan(relay, relay, 'ninek', [{'external_id': '1', 'content': '共享消息'}])
	snapshot = store.announcement_snapshot()
	store.delete(first.id)
	store.update(last.id, base_url='https://ninek.eu.cc')
	assert AccountStore(store.db_path).announcement_snapshot() == snapshot
	store.delete(last.id)
	assert store.announcement_snapshot() == {'items': [], 'unread_count': 0, 'sources': []}


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['success', 'error', 'unsupported'])
@pytest.mark.parametrize('readd', [False, True])
async def test_poll_cannot_restore_a_site_after_deletion(tmp_path: Path, monkeypatch, status, readd):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='Old', base_url='https://site.test')

	async def finish_after_delete(_account):
		store.delete(account.id)
		if readd:
			store.create(name='New', base_url=account.base_url)
		return announcements.FetchResult(
			'sub2api', status, (announcements.Announcement('1', '旧公告', '旧账号消息'),),
		)

	async def no_public_feed(_account):
		return None

	monkeypatch.setattr(announcements, '_fetch_newapi', no_public_feed)
	monkeypatch.setattr(announcements, '_fetch_sub2api', finish_after_delete)
	result = await announcements.AnnouncementMonitor(store).check_once()
	assert result == {'checked': 0, 'new': 0, 'failed': 0, 'unsupported': 0}
	assert store.announcement_snapshot() == {'items': [], 'unread_count': 0, 'sources': []}


def test_announcement_source_scope_migration_preserves_existing_read_state(tmp_path: Path):
	db_path = tmp_path / 'legacy.db'
	AccountStore(db_path).create(name='A', base_url='https://site.test')
	with sqlite3.connect(db_path) as connection:
		connection.executescript('''
			DROP TABLE announcements;
			DROP TABLE announcement_sources;
			CREATE TABLE announcement_sources (
				base_url TEXT PRIMARY KEY,
				source_name TEXT NOT NULL,
				source_type TEXT NOT NULL,
				status TEXT NOT NULL,
				last_checked_at TEXT NOT NULL,
				last_success_at TEXT,
				last_error TEXT
			);
			CREATE TABLE announcements (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				base_url TEXT NOT NULL,
				external_id TEXT NOT NULL,
				title TEXT NOT NULL DEFAULT '',
				content TEXT NOT NULL,
				published_at TEXT,
				first_seen_at TEXT NOT NULL,
				read_at TEXT,
				UNIQUE (base_url, external_id)
			);
			INSERT INTO announcement_sources VALUES (
				'https://site.test', '站点 A', 'newapi', 'success', '2026-12-08T00:00:00+00:00',
				'2026-12-08T00:00:00+00:00', NULL
			);
			INSERT INTO announcements VALUES (
				1, 'https://site.test', 'api:id:1', '旧公告', '历史内容', NULL,
				'2026-12-08T00:00:00+00:00', '2026-12-08T00:00:00+00:00'
			);
		''')

	store = AccountStore(db_path)
	snapshot = store.announcement_snapshot()
	assert snapshot['items'][0]['id'] == 1
	assert snapshot['items'][0]['is_read'] is True
	assert snapshot['sources'][0]['source_key'] == 'https://site.test'


def test_existing_account_copies_merge_and_preserve_unread_announcements(tmp_path: Path):
	db_path = tmp_path / 'test.db'
	store = AccountStore(db_path)
	site = 'https://site.test'
	other = 'https://other.test'
	store.create(name='A', base_url=site)
	store.create(name='B', base_url=site)
	store.create(name='Other', base_url=other)
	first = f'{site}#account:1'
	second = f'{site}#account:2'
	checked = '2026-12-08T12:00:00+00:00'
	later = '2026-12-08T12:01:00+00:00'
	with sqlite3.connect(db_path) as conn:
		conn.executemany(
			'''INSERT INTO announcement_sources
			   (source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error)
			   VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
			[
				(site, site, 'A', 'newapi', 'error', later, None, 'ConnectError'),
				(first, site, 'A', 'sub2api', 'success', checked, checked, None),
				(second, site, 'B', 'sub2api', 'success', checked, checked, None),
				(other, other, 'Other', 'newapi', 'success', checked, checked, None),
			],
		)
		conn.executemany(
			'''INSERT INTO announcements
			   (id, source_key, base_url, external_id, title, content, first_seen_at, read_at)
			   VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
			[
				(1, first, site, 'sub2api:id:1', '公告', '同一条消息', checked, checked),
				(2, second, site, 'sub2api:id:1', '公告', '同一条消息', checked, None),
				(3, first, site, 'sub2api:id:2', '公告', '共同已读', checked, checked),
				(4, second, site, 'sub2api:id:2', '公告', '共同已读', checked, later),
				(5, second, site, 'sub2api:id:3', '公告', '仅部分账号可见', checked, None),
				(6, other, other, 'sub2api:id:1', '公告', '另一个站点的消息', checked, checked),
			],
		)

	store = AccountStore(db_path)
	snapshot = store.announcement_snapshot()
	sources = {source['base_url']: source for source in snapshot['sources']}
	assert len(snapshot['sources']) == 2
	assert sources[site]['status'] == 'success'
	assert sources[site]['source_type'] == 'sub2api'
	assert sources[site]['last_error'] is None
	assert sources[site]['last_success_at'] == checked
	assert snapshot['unread_count'] == 2
	assert {item['id']: item['is_read'] for item in snapshot['items']} == {1: False, 3: True, 5: False, 6: True}
	assert AccountStore(db_path).announcement_snapshot() == snapshot
	assert store.mark_announcement_read(1)
	assert store.announcement_snapshot()['unread_count'] == 1


@pytest.mark.parametrize('error_is_newer', [True, False])
def test_legacy_source_merge_retains_observed_unsupported_result(tmp_path: Path, error_is_newer):
	db_path = tmp_path / 'test.db'
	site = 'https://oneimg.cc'
	AccountStore(db_path).create(name='A', base_url=site)
	checked = '2026-12-08T12:00:00+00:00'
	later = '2026-12-08T12:01:00+00:00'
	error_checked_at, unsupported_checked_at = (later, checked) if error_is_newer else (checked, later)
	with sqlite3.connect(db_path) as conn:
		conn.executemany(
			'''INSERT INTO announcement_sources
			   (source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error)
			   VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
			[
				(site, site, site, 'newapi', 'error', error_checked_at, None, 'ConnectError'),
				(f'{site}#account:1', site, 'A', 'sub2api', 'unsupported', unsupported_checked_at, None, None),
			],
		)
	sources = AccountStore(db_path).announcement_snapshot()['sources']
	assert len(sources) == 1
	assert sources[0]['status'] == 'unsupported'
	assert sources[0]['last_checked_at'] == unsupported_checked_at
	assert sources[0]['last_error'] is None


@pytest.mark.asyncio
async def test_monitor_merges_shared_sub2api_announcements_and_keeps_distinct_items(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	base_url = 'https://site.test'
	first = store.create(name='A', base_url=base_url, access_token='token-a')
	second = store.create(name='B', base_url=base_url, access_token='token-b')
	expired = store.create(name='C', base_url=base_url, access_token='expired-token', session='refresh-token')
	shared = announcements.Announcement('notice:id:1', '公告', '已有消息')
	items = {
		first.id: [shared, announcements.Announcement('notice:id:2', '公告', '仅账号 A 的消息')],
		second.id: [shared],
	}

	async def no_newapi(_account):
		return None

	async def unused_signature_probe(_base_url):
		raise AssertionError('the announcement feed itself is the capability probe')

	async def fetch_sub2api(account):
		if account.id == expired.id:
			return announcements.FetchResult('sub2api', 'error', error='HTTP 401', needs_refresh=True)
		return announcements.FetchResult('sub2api', 'success', tuple(items[account.id]))

	async def unexpected_refresh(*_args):
		pytest.fail('a successful site feed must not rotate an expired account credential')

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	monkeypatch.setattr(
		announcements.sub2api,
		'looks_like_sub2api',
		unused_signature_probe,
	)
	monkeypatch.setattr(announcements, '_fetch_sub2api', fetch_sub2api)
	monkeypatch.setattr(announcements.sub2api, '_refresh', unexpected_refresh)
	monitor = announcements.AnnouncementMonitor(store)

	no_news = {'checked': 1, 'new': 0, 'failed': 0, 'unsupported': 0}
	assert await monitor.check_once() == no_news
	snapshot = store.announcement_snapshot()
	assert len(snapshot['items']) == 2
	assert len(snapshot['sources']) == 1
	assert snapshot['sources'][0]['source_key'] == base_url
	assert snapshot['sources'][0]['status'] == 'success'

	new_item = announcements.Announcement('notice:id:3', '新公告', '两个账号都收到的消息')
	items[first.id].append(new_item)
	items[second.id].append(new_item)
	assert await monitor.check_once() == {**no_news, 'new': 1}
	assert await monitor.check_once() == no_news
	assert store.announcement_snapshot()['unread_count'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('feed_works_after_refresh', [True, False])
async def test_monitor_refreshes_expired_login_and_retries_without_checkin(tmp_path: Path, monkeypatch, feed_works_after_refresh):
	store = AccountStore(tmp_path / 'test.db')
	base_url = 'https://site.test'
	first = store.create(
		name='A', base_url=base_url, login_method='access_token',
		access_token='expired-access', session='old-refresh', api_user='7',
	)
	second = store.create(
		name='B', base_url=base_url, login_method='access_token', access_token='other-access',
		session='other-refresh' if feed_works_after_refresh else None,
	)
	requests = []

	async def no_newapi(_account):
		return None

	def handler(request: httpx.Request) -> httpx.Response:
		requests.append((request.method, request.url.path, request.headers.get('Authorization')))
		if request.url.path == '/api/v1/announcements':
			if request.headers.get('Authorization') == 'Bearer fresh-access' and feed_works_after_refresh:
				return httpx.Response(200, json={'code': 0, 'data': [{'id': 8, 'content': '站点通知'}]})
			return httpx.Response(401, json={'code': 401, 'message': '令牌已过期'})
		assert request.method == 'POST' and request.url.path == '/api/v1/auth/refresh'
		assert json.loads(request.content) == {'refresh_token': 'old-refresh'}
		return httpx.Response(200, json={'code': 0, 'data': {
			'access_token': 'fresh-access', 'refresh_token': 'fresh-refresh', 'user': {'id': 7},
		}})

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	monkeypatch.setattr(announcements.sub2api, '_client', lambda base_url, access_token=None: httpx.AsyncClient(
		base_url=base_url,
		headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		transport=httpx.MockTransport(handler),
	))
	result = await announcements.AnnouncementMonitor(store).check_once()

	assert result == {'checked': 1, 'new': 0, 'failed': int(not feed_works_after_refresh), 'unsupported': 0}
	assert set(requests[:2]) == {
		('GET', '/api/v1/announcements', 'Bearer expired-access'),
		('GET', '/api/v1/announcements', 'Bearer other-access'),
	}
	assert requests[2:] == [
		('POST', '/api/v1/auth/refresh', None),
		('GET', '/api/v1/announcements', 'Bearer fresh-access'),
	]
	saved = store.get(first.id)
	assert (saved.access_token, saved.session, saved.api_user) == ('fresh-access', 'fresh-refresh', '7')
	assert saved.last_run_at is None
	assert store.get(second.id).access_token == 'other-access'
	assert store.get(second.id).session == second.session
	snapshot = store.announcement_snapshot()
	assert len(snapshot['sources']) == 1
	if feed_works_after_refresh:
		assert snapshot['sources'][0]['status'] == 'success'
		assert snapshot['items'][0]['content'] == '站点通知'
	else:
		assert snapshot['sources'][0]['status'] == 'error'
		assert '续期后' in snapshot['sources'][0]['last_error']


@pytest.mark.asyncio
@pytest.mark.parametrize('status,refresh_token,json_body', [
	(401, None, True),
	(401, 'saved-refresh', False),
	(403, 'saved-refresh', True),
])
async def test_monitor_leaves_nonrenewable_or_forbidden_credentials_untouched(tmp_path: Path, monkeypatch, status, refresh_token, json_body):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='A', base_url='https://site.test', access_token='saved-token', session=refresh_token)

	async def no_newapi(_account):
		return None

	def handler(request: httpx.Request) -> httpx.Response:
		assert request.method == 'GET' and request.url.path == '/api/v1/announcements'
		if json_body:
			return httpx.Response(status, json={'code': status, 'message': 'Unauthorized'})
		return httpx.Response(status, text='<html>Access denied</html>')

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	monkeypatch.setattr(announcements.sub2api, '_client', lambda base_url, access_token=None: httpx.AsyncClient(
		base_url=base_url, transport=httpx.MockTransport(handler),
	))
	result = await announcements.AnnouncementMonitor(store).check_once()

	assert result == {'checked': 1, 'new': 0, 'failed': 1, 'unsupported': 0}
	assert str(status) in store.announcement_snapshot()['sources'][0]['last_error']
	assert (store.get(account.id).access_token, store.get(account.id).session) == ('saved-token', refresh_token)


@pytest.mark.asyncio
async def test_oneimg_announcements_use_site_api_and_deduplicate_accounts(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	first = store.create(
		name='A', base_url='https://oneimg.cc', access_token='expired-token', api_user='user-7',
	)
	store.create(name='B', base_url='https://oneimg.cc', access_token='other-token', api_user='user-8')
	requests = []

	def handler(request: httpx.Request) -> httpx.Response:
		requests.append((request.method, request.url.path, dict(request.url.params), request.headers.get('Authorization')))
		if request.headers.get('Authorization') == 'Bearer expired-token':
			return httpx.Response(401, json={'message': '请先登录'})
		return httpx.Response(200, json={'data': [
			{
				'id': 'notice-1', 'title': '入群通知', 'content': '入群及维护通知',
				'createdAt': '2026-12-05T12:03:54+08:00',
			},
			{
				'id': 'notice-2', 'title': '降价通知~', 'content': '每张降到 0.01 元',
				'createdAt': '2026-11-01T21:03:18+08:00',
			},
		]})

	async def no_newapi(_account):
		return None

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	def mock_client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url,
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
			transport=httpx.MockTransport(handler),
		)

	monkeypatch.setattr(announcements.sub2api, '_client', mock_client)
	result = await announcements.AnnouncementMonitor(store).check_once()

	assert requests == [
		('GET', '/api/backend/api/announcements/public', {'userId': 'user-7'}, 'Bearer expired-token'),
		('GET', '/api/backend/api/announcements/public', {'userId': 'user-8'}, 'Bearer other-token'),
	]
	assert result == {'checked': 1, 'new': 0, 'failed': 0, 'unsupported': 0}
	snapshot = store.announcement_snapshot()
	assert len(snapshot['sources']) == 1
	source = snapshot['sources'][0]
	assert source['source_type'] == 'oneimg'
	assert source['status'] == 'success'
	assert [item['external_id'] for item in snapshot['items']] == ['oneimg:id:notice-1', 'oneimg:id:notice-2']
	assert snapshot['items'][0]['title'] == '入群通知'
	assert snapshot['items'][0]['published_at'] == '2026-12-05T12:03:54+08:00'
	assert snapshot['unread_count'] == 0
	assert store.get(first.id).last_run_at is None

	def handler_with_update(_request: httpx.Request) -> httpx.Response:
		return httpx.Response(200, json={'data': [
			{'id': 'notice-1', 'title': '入群通知', 'content': '入群及维护通知', 'createdAt': '2026-12-05T12:03:54+08:00'},
			{'id': 'notice-2', 'title': '降价通知~', 'content': '每张降到 0.01 元', 'createdAt': '2026-11-01T21:03:18+08:00'},
			{'id': 'notice-3', 'title': '系统维护', 'content': '周末维护', 'createdAt': datetime.now(timezone.utc).isoformat()},
		]})
	monkeypatch.setattr(announcements.sub2api, '_client', lambda base_url, access_token=None: httpx.AsyncClient(
		base_url=base_url, transport=httpx.MockTransport(handler_with_update),
	))
	assert await announcements.AnnouncementMonitor(store).check_once() == {
		'checked': 1, 'new': 1, 'failed': 0, 'unsupported': 0,
	}
	assert store.announcement_snapshot()['unread_count'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(('status_code', 'expected_status'), [(401, 'error'), (404, 'unsupported')])
async def test_oneimg_reports_expired_login_and_missing_announcement_api(tmp_path: Path, monkeypatch, status_code, expected_status):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(
		name='A', base_url='https://oneimg.cc', access_token='saved-token', api_user='user-7',
	)

	async def no_newapi(_account):
		return None

	def handler(request: httpx.Request) -> httpx.Response:
		assert request.headers['Authorization'] == 'Bearer saved-token'
		return httpx.Response(status_code, json={'message': 'site response'})

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	monkeypatch.setattr(announcements.sub2api, '_client', lambda base_url, access_token=None: httpx.AsyncClient(
		base_url=base_url,
		headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		transport=httpx.MockTransport(handler),
	))
	result = await announcements.AnnouncementMonitor(store).check_once()

	assert result == {
		'checked': 1, 'new': 0,
		'failed': int(expected_status == 'error'),
		'unsupported': int(expected_status == 'unsupported'),
	}
	source = store.announcement_snapshot()['sources'][0]
	assert source['status'] == expected_status
	assert str(status_code) in source['last_error']
	assert store.get(account.id).last_run_at is None


@pytest.mark.asyncio
async def test_unsupported_site_status_is_persisted(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	store.create(name='Unknown', base_url='https://unknown.test')

	async def no_newapi(_account):
		return None

	def mock_sub2api_client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(lambda _request: httpx.Response(404, json={'detail': 'Not Found'})),
		)

	monkeypatch.setattr(announcements, '_fetch_newapi', no_newapi)
	monkeypatch.setattr(announcements.sub2api, '_client', mock_sub2api_client)

	result = await announcements.AnnouncementMonitor(store).check_once()
	assert result == {'checked': 1, 'new': 0, 'failed': 0, 'unsupported': 1}
	assert store.announcement_snapshot()['sources'][0]['status'] == 'unsupported'


@pytest.mark.asyncio
async def test_working_sub2api_feed_wins_over_status_route_timeout(tmp_path: Path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name='Sub2API', base_url='https://site.test', access_token='valid-token')

	async def timeout_newapi(_account):
		raise TimeoutError('temporary status-route timeout')

	async def available_feed(saved_account):
		assert saved_account.id == account.id
		return announcements.FetchResult(
			'sub2api', 'success',
			(announcements.Announcement('api:id:1', '站点公告', '已读状态仍由本地面板管理'),),
		)

	monkeypatch.setattr(announcements, '_fetch_newapi', timeout_newapi)
	monkeypatch.setattr(announcements, '_fetch_sub2api', available_feed)
	result = await announcements.AnnouncementMonitor(store).check_once()

	assert result == {'checked': 1, 'new': 0, 'failed': 0, 'unsupported': 0}
	snapshot = store.announcement_snapshot()
	assert snapshot['sources'][0]['source_type'] == 'sub2api'
	assert snapshot['items'][0]['is_read'] is True


def test_announcement_http_routes_return_items_and_preserve_read_state(tmp_path: Path):
	store = AccountStore(tmp_path / 'test.db')
	store.create(name='A', base_url='https://site.test')
	store.save_announcement_scan(
		'https://site.test', '站点 A', 'newapi',
		[{'external_id': 'api:id:1', 'title': '新公告', 'content': '内容'}],
	)
	service = MagicMock()
	client = TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1')

	listed = client.get('/api/announcements').json()
	assert listed['unread_count'] == 0
	assert listed['items'][0]['title'] == '新公告'

	store.save_announcement_scan(
		'https://site.test', '站点 A', 'newapi',
		[
			{'external_id': 'api:id:1', 'title': '新公告', 'content': '内容'},
			{'external_id': 'api:id:2', 'title': '更新', 'content': '新增內容'},
		],
	)
	item_id = next(item['id'] for item in store.announcement_snapshot()['items'] if item['external_id'] == 'api:id:2')
	assert client.post(f'/api/announcements/{item_id}/read').json() == {'marked_read': True}
	assert client.get('/api/announcements').json()['unread_count'] == 0
	assert client.post('/api/announcements/read-all').json() == {'marked_read': 0}
