"""Ziro's live API contract, exercised through isolated HTTP transports."""
import json

import httpx
import pytest

from panel import newapi, ziro
from panel.store import Account

ROOT = 'https://ziro.bot.cd'
SITEKEY = '0x4AAAAAAGr8sDxm-MfoROT2'


def account(**changes):
	return Account(
		id=1, name='ziro-demo', base_url=ROOT, username='demo@example.test',
		password='password-for-test', **changes,
	)


@pytest.fixture
def transport(monkeypatch):
	state = {'checked': False, 'login': 0, 'claim': 0, 'requests': []}

	def handler(request):
		state['requests'].append((request.method, request.url.path))
		if request.url.path == ziro.ME_PATH and request.method == 'GET':
			if request.headers.get('cookie') != 'ziro_session=active':
				return httpx.Response(200, json={'ok': True, 'user': None})
			return httpx.Response(200, json={
				'ok': True,
				'user': {'id': 7, 'username': 'ziro-demo', 'email': 'demo@example.test', 'quotaAvailable': 1337.03},
				'checkin': {'checkedInToday': state['checked'], 'reward': 100, 'streak': 2},
			})
		if request.url.path == ziro.LOGIN_PATH and request.method == 'POST':
			state['login'] += 1
			body = json.loads(request.content)
			assert body['identifier'] == 'demo@example.test'
			assert body['password'] == 'password-for-test'
			assert body['captchaToken'] == 'official-widget-token'
			return httpx.Response(
				200, json={'ok': True},
				headers={'set-cookie': 'ziro_session=active; Path=/; Secure; HttpOnly'},
			)
		if request.url.path == ziro.CHECKIN_PATH and request.method == 'POST':
			state['claim'] += 1
			state['checked'] = True
			return httpx.Response(200, json={'ok': True, 'reward': 100, 'streak': 3})
		if request.method == 'GET' and request.url.path == '/login':
			return httpx.Response(200, text=f'<script>var DEFAULT_SITEKEY = "{SITEKEY}";</script>', headers={'content-type': 'text/html'})
		if request.method == 'GET' and request.url.path == '/console':
			return httpx.Response(200, text='ZiroAPI.post("/api/checkin", {});', headers={'content-type': 'text/html'})
		pytest.fail(f'unexpected Ziro request {request.method} {request.url.path}')

	def client(base_url, *, proxy=None):
		return httpx.AsyncClient(base_url=base_url, transport=httpx.MockTransport(handler), follow_redirects=False)

	monkeypatch.setattr(newapi, '_client', client)
	return state


@pytest.mark.parametrize('url', [
	ROOT, ROOT + '/', ROOT + '/console', 'https://ZIRO.BOT.CD:443/console',
])
def test_only_the_official_console_root_is_matched(url):
	assert ziro.matches_site(url)


@pytest.mark.parametrize('url', [
	'http://ziro.bot.cd', 'https://ziro.bot.cd/other', 'https://ziro.bot.cd/console?x=1',
	'https://ziro.bot.cd.evil.test', 'https://user@ziro.bot.cd', 'https://ziro.bot.cd:444',
])
def test_other_origins_and_paths_are_not_matched(url):
	assert not ziro.matches_site(url)


async def test_probe_reads_the_actual_public_login_and_checkin_contract(transport):
	site = await newapi.probe(ROOT + '/console')
	assert site.backend == 'ziro'
	assert site.checkin_path == ziro.CHECKIN_PATH
	assert site.status_path == ziro.ME_PATH
	assert site.login_methods == ('password',)
	assert site.turnstile_key == SITEKEY
	assert transport['claim'] == 0


async def test_already_checked_in_account_never_posts_a_second_claim(transport):
	transport['checked'] = True
	saved = json.dumps([{'name': 'ziro_session', 'value': 'active', 'domain': 'ziro.bot.cd', 'path': '/', 'secure': True}])
	result = await ziro.check_in(account(session=saved), site=newapi.SiteInfo(
		base_url=ROOT, backend='ziro', checkin_path=ziro.CHECKIN_PATH,
		status_path=ziro.ME_PATH, turnstile_key=SITEKEY,
	))
	assert result.success and result.checked_in is False
	assert result.after_quota == 1337.03
	assert transport['login'] == transport['claim'] == 0


async def test_login_uses_official_turnstile_and_claims_once_only_when_status_is_clear(transport, monkeypatch):
	from panel import browser_login

	async def mint(**kwargs):
		assert kwargs['base_url'] == ROOT and kwargs['sitekey'] == SITEKEY
		return 'official-widget-token'

	monkeypatch.setattr(browser_login, 'mint_turnstile', mint)
	result = await ziro.check_in(account(), site=newapi.SiteInfo(
		base_url=ROOT, backend='ziro', checkin_path=ziro.CHECKIN_PATH,
		status_path=ziro.ME_PATH, turnstile_key=SITEKEY,
	))
	assert result.success and result.checked_in is True
	assert result.before_quota == 1337.03 and result.after_quota == 1337.03
	assert result.api_user == '7'
	assert json.loads(result.session)[0]['name'] == 'ziro_session'
	assert transport['login'] == transport['claim'] == 1
	assert transport['requests'].count(('POST', ziro.CHECKIN_PATH)) == 1
