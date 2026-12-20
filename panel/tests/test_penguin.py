from dataclasses import dataclass
from unittest.mock import AsyncMock

import pytest

from panel import newapi, penguin
from panel.service import CheckInService, CredentialCheck
from panel.store import Account, AccountStore


def test_penguin_site_requires_its_exact_https_root():
	assert penguin.matches_site('https://go.penguin.ooo')
	assert penguin.matches_site('https://go.penguin.ooo/')
	assert not penguin.matches_site('http://go.penguin.ooo')
	assert not penguin.matches_site('https://sub.go.penguin.ooo')
	assert not penguin.matches_site('https://go.penguin.ooo/login')


@pytest.mark.asyncio
async def test_probe_uses_exact_penguin_adapter_without_network_probes(monkeypatch):
	monkeypatch.setattr(newapi, '_client', lambda *_args, **_kwargs: pytest.fail('exact Penguin origin needs no probe'))
	site = await newapi.probe('https://go.penguin.ooo')

	assert site.backend == 'penguin'
	assert site.login_methods == ('password',)
	assert site.mechanism == 'endpoint'
	assert site.status_path == '/api/me/shell'
	assert site.checkin_path == '/api/me/daily-checkin'


@dataclass
class FakeSettings:
	headless: bool = False


class FakeLocator:
	def __init__(self, page, kind: str, value: str):
		self.page = page
		self.kind = kind
		self.value = value

	@property
	def first(self):
		return self

	async def count(self):
		if self.value == 'input[type="password"]':
			return int(self.page.password_mode)
		if self.value == 'input[type="text"]':
			return int(self.page.password_mode)
		if self.value in ('input[type="email"]', 'input[type="tel"]'):
			return int(self.page.password_mode and self.page.hidden_text_username)
		return 1

	def nth(self, _index):
		return self

	async def is_visible(self):
		if self.value == 'input[type="text"]' and self.page.hidden_text_username:
			return False
		return self.page.password_mode

	async def wait_for(self, *, state, timeout):
		assert state == 'visible'
		assert self.page.password_mode

	async def fill(self, value: str):
		self.page.filled[self.value] = value

	async def click(self, *, timeout):
		self.page.clicks.append(self.value)
		if self.kind == 'link':
			self.page.url = f'https://{penguin.AUTH_CENTER_HOST}/login?return_url=%2Foauth%2Fauthorize'
		elif 'Use password' in self.value:
			self.page.password_mode = True
		elif 'Authorize' in self.value:
			self.page.authenticated = True
			self.page.authorize_button_visible = False
			self.page.url = 'https://go.penguin.ooo/'
		elif 'Sign in' in self.value:
			if self.page.oauth_consent_required:
				self.page.authorize_button_visible = True
				self.page.url = 'https://qying.site/oauth/authorize?return_url=private'
			else:
				self.page.authenticated = True
				self.page.url = 'https://go.penguin.ooo/'


class FakePage:
	def __init__(
		self,
		*,
		already_claimed: bool = False,
		hidden_text_username: bool = False,
		oauth_consent_required: bool = False,
	):
		self.url = 'about:blank'
		self.password_mode = False
		self.authenticated = False
		self.already_claimed = already_claimed
		self.hidden_text_username = hidden_text_username
		self.oauth_consent_required = oauth_consent_required
		self.authorize_button_visible = False
		self.filled = {}
		self.clicks = []
		self.claims = []
		self.balance_reads = 0
		self.balance_response = {
			'status': 200,
			'body': {'userId': 'penguin-user-7', 'googleCreditUnits': '17250000000000'},
		}
		self.auth_state_queue = []

	async def goto(self, url, *, wait_until):
		assert wait_until == 'domcontentloaded'
		self.url = url

	def locator(self, selector: str):
		return FakeLocator(self, 'selector', selector)

	def get_by_role(self, role: str, *, name):
		value = name.pattern if hasattr(name, 'pattern') else name
		return FakeLocator(self, role, value)

	async def wait_for_url(self, pattern, *, timeout):
		assert pattern.search(self.url)

	async def wait_for_function(self, _expression, *, timeout):
		assert self.authenticated

	async def evaluate(self, expression, *args):
		if expression == penguin._AUTH_PAGE_STATE:
			if self.auth_state_queue:
				return self.auth_state_queue.pop(0)
			from urllib.parse import urlsplit

			url = urlsplit(self.url)
			return {
				'host': url.hostname,
				'path': url.path,
				'passwordVisible': self.password_mode,
				'codeVisible': not self.password_mode and url.hostname == penguin.AUTH_CENTER_HOST,
				'loginRejected': False,
				'emailVerification': False,
				'authorizeButtonVisible': self.authorize_button_visible,
			}
		if expression == penguin._READ_SESSION:
			user = {'id': 'penguin-user-7', 'username': 'penguin-demo'} if self.authenticated else None
			return {
				'status': 200,
				'body': {'user': user, 'csrfToken': 'csrf-value' if user else None},
			}
		if expression == penguin._READ_BALANCE:
			self.balance_reads += 1
			return self.balance_response
		assert expression == penguin._CLAIM_CHECKIN
		self.claims.append(args[0])
		return {'status': 200, 'body': {'alreadyClaimed': self.already_claimed, 'date': '2026-12-12'}}


class FakeContext:
	def __init__(self, page):
		self.pages = [page]
		self.closed = False

	async def new_page(self):
		page = FakePage()
		self.pages.append(page)
		return page

	async def close(self):
		self.closed = True


async def _resolved(value):
	return value


async def _noop(_page):
	return None


async def _no_popups(_page):
	return 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
	('already_claimed', 'checked_in', 'hidden_text_username', 'oauth_consent_required'),
	[
		(False, True, False, False),
		(True, False, False, False),
		(False, True, True, False),
		(False, True, True, True),
	],
)
async def test_check_in_follows_auth_center_password_flow_and_posts_with_csrf(
	monkeypatch, already_claimed, checked_in, hidden_text_username, oauth_consent_required,
):
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage(
		already_claimed=already_claimed,
		hidden_text_username=hidden_text_username,
		oauth_consent_required=oauth_consent_required,
	)
	context = FakeContext(page)
	launched = []

	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())

	async def launch(settings):
		launched.append(settings)
		return context

	monkeypatch.setattr(penguin, 'launch_login_context', launch)
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)
	monkeypatch.setattr(penguin, 'dismiss_popups', _no_popups)

	result = await penguin.check_in(account)

	assert result.success is True
	assert result.checked_in is checked_in
	assert result.after_quota == 17.25
	assert result.api_user == 'penguin-user-7'
	assert page.clicks == [
		'^(?:Sign in to Penguin Go|登录 Penguin Go)$',
		'^(?:Use password|使用密码登录)$',
		'^(?:Sign in|登录)$',
	] + (['^(?:Authorize(?: Penguin Go)?|Allow(?: access)?|授权(?: Penguin Go)?|允许|同意)$'] if oauth_consent_required else [])
	assert page.filled == {
		'input[type="email"]' if hidden_text_username else 'input[type="text"]': account.username,
		'input[type="password"]': account.password,
	}
	assert page.claims == ['csrf-value']
	assert page.balance_reads == 1
	assert launched[0].headless is True
	assert context.closed is True


@pytest.mark.asyncio
async def test_credential_verification_does_not_submit_a_checkin(monkeypatch):
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage()
	context = FakeContext(page)
	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())
	monkeypatch.setattr(penguin, 'launch_login_context', lambda _settings: _resolved(context))
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)
	monkeypatch.setattr(penguin, 'dismiss_popups', _no_popups)

	result = await penguin.verify_credential(account)

	assert result.ok is True
	assert result.kind == 'password'
	assert result.username == 'penguin-demo'
	assert result.api_user == 'penguin-user-7'
	assert page.claims == []
	assert page.balance_reads == 0
	assert context.closed is True


@pytest.mark.asyncio
async def test_balance_refresh_reads_penguin_overview_without_checking_in(monkeypatch):
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage()
	context = FakeContext(page)
	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())
	monkeypatch.setattr(penguin, 'launch_login_context', lambda _settings: _resolved(context))
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)
	monkeypatch.setattr(penguin, 'dismiss_popups', _no_popups)

	result = await penguin.read_balance(account)

	assert result.success is True
	assert result.after_quota == 17.25
	assert result.api_user == 'penguin-user-7'
	assert result.username == 'penguin-demo'
	assert page.balance_reads == 1
	assert page.claims == []
	assert context.closed is True


@pytest.mark.parametrize(('result', 'balance', 'has_error'), [
	({'status': 200, 'body': {'userId': 'penguin-user-7', 'googleCreditUnits': '497190000000000'}}, 497.19, False),
	({'status': 200, 'body': {'userId': 'penguin-user-7', 'googleCreditUnits': 0}}, 0.0, False),
	({'status': 200, 'body': {'userId': 'penguin-user-7'}}, 0.0, False),
	({'status': 200, 'body': {'userId': 'penguin-user-7', 'googleCreditUnits': True}}, None, True),
	({'status': 200, 'body': {'userId': 'penguin-user-7', 'googleCreditUnits': 'Infinity'}}, None, True),
	({'status': 200, 'body': {'userId': 'another-user', 'googleCreditUnits': '1000000000000'}}, None, True),
	({'status': 200, 'body': {'googleCreditUnits': '1000000000000'}}, None, True),
	({'status': 401, 'body': {'code': 'SESSION_REQUIRED'}}, None, True),
])
def test_penguin_gemini_balance_snapshot_parser(result, balance, has_error):
	actual_balance, _user_id, error = penguin._parse_balance_snapshot(
		result, expected_user_id='penguin-user-7',
	)
	assert actual_balance == balance
	assert bool(error) is has_error


@pytest.mark.asyncio
async def test_visible_login_waits_for_slider_before_opening_password_form(monkeypatch):
	monkeypatch.setattr(penguin, 'solve_slider', AsyncMock(return_value=False))
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage()
	page.auth_state_queue = [
		{
			'host': penguin.AUTH_CENTER_HOST, 'path': '/login', 'passwordVisible': False,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': True, 'signInButtonVisible': False, 'authorizeButtonVisible': False,
		},
		{
			'host': penguin.AUTH_CENTER_HOST, 'path': '/login', 'passwordVisible': False,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': False, 'signInButtonVisible': False, 'authorizeButtonVisible': False,
		},
	]
	context = FakeContext(page)
	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())
	monkeypatch.setattr(penguin, 'launch_login_context', lambda _settings: _resolved(context))
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)
	monkeypatch.setattr(penguin, 'dismiss_popups', _no_popups)

	result = await penguin.verify_credential(account, headless=False, allow_manual_captcha=True)

	assert result.ok is True
	assert page.clicks == [
		'^(?:Sign in to Penguin Go|登录 Penguin Go)$',
		'^(?:Use password|使用密码登录)$',
		'^(?:Sign in|登录)$',
	]
	assert page.filled['input[type="password"]'] == account.password
	assert context.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize('headless', [False, True])
async def test_penguin_login_reuses_profile_and_clears_stale_failure(tmp_path, monkeypatch, headless):
	store = AccountStore(tmp_path / 'penguin.db')
	account = store.create(
		name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	store.record_result(account.id, success=False, error='旧失败信息')
	previous_run = store.get(account.id).last_run_at
	service = CheckInService(store)
	calls = []

	async def visible_login(saved_account, *, headless, allow_manual_captcha):
		calls.append((saved_account.id, headless, allow_manual_captcha))
		return CredentialCheck(True, kind='password', username='penguin-demo', api_user='penguin-user-7')

	monkeypatch.setattr(penguin, 'verify_credential', visible_login)
	result = await service.penguin_browser_login(account.id, headless=headless)

	assert result.ok is True
	assert calls == [(account.id, headless, not headless)]
	saved = store.get(account.id)
	assert saved.api_user == 'penguin-user-7'
	assert saved.last_run_at == previous_run
	assert saved.last_success is None
	assert saved.last_error is None


@pytest.mark.asyncio
async def test_auth_center_slider_challenge_is_reported_without_claiming(monkeypatch):
	monkeypatch.setattr(penguin, 'solve_slider', AsyncMock(return_value=False))
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage()
	context = FakeContext(page)
	page.url = 'https://qying.site/login?return_url=oauth'

	async def wait_for_challenge(_page, _base_url, _account, progress, *, allow_manual_captcha):
		assert allow_manual_captcha is False
		progress['phase'] = '等待 Auth Center 密码登录'
		await penguin._wait_for_oauth_callback(page, progress, allow_manual_captcha=allow_manual_captcha)

	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())
	monkeypatch.setattr(penguin, 'launch_login_context', lambda _settings: _resolved(context))
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)
	monkeypatch.setattr(penguin, 'dismiss_popups', _no_popups)
	monkeypatch.setattr(penguin, '_open_login_page', wait_for_challenge)

	async def auth_center_challenge(_expression, *_args):
		return {
			'host': penguin.AUTH_CENTER_HOST,
			'path': '/login',
			'passwordVisible': True,
			'codeVisible': False,
			'loginRejected': False,
			'emailVerification': False,
			'sliderChallenge': True,
			'authorizeButtonVisible': False,
		}

	page.evaluate = auth_center_challenge
	result = await penguin.check_in(account)

	assert result.success is False
	assert '滑块自动验证未通过' in result.error
	assert page.claims == []
	assert context.closed is True


@pytest.mark.asyncio
async def test_visible_login_waits_for_slider_then_resubmits_and_confirms_oauth(monkeypatch):
	page = FakePage(oauth_consent_required=True)
	page.url = 'https://qying.site/login?return_url=oauth'
	page.auth_state_queue = [
		{
			'host': 'qying.site', 'path': '/login', 'passwordVisible': True,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': True, 'signInButtonVisible': True, 'authorizeButtonVisible': False,
		},
		{
			'host': 'qying.site', 'path': '/login', 'passwordVisible': True,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': False, 'signInButtonVisible': True, 'authorizeButtonVisible': False,
		},
		{
			'host': 'qying.site', 'path': '/login', 'passwordVisible': True,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': False, 'signInButtonVisible': True, 'authorizeButtonVisible': False,
		},
		{
			'host': 'qying.site', 'path': '/oauth/authorize', 'passwordVisible': False,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': False, 'signInButtonVisible': False, 'authorizeButtonVisible': True,
		},
		{
			'host': 'go.penguin.ooo', 'path': '/', 'passwordVisible': False,
			'codeVisible': False, 'loginRejected': False, 'emailVerification': False,
			'sliderChallenge': False, 'signInButtonVisible': False, 'authorizeButtonVisible': False,
		},
	]
	progress = {'phase': '等待密码登录'}

	await penguin._wait_for_oauth_callback(page, progress, allow_manual_captcha=True)

	assert page.clicks == [
		'^(?:Sign in|登录)$',
		'^(?:Authorize(?: Penguin Go)?|Allow(?: access)?|授权(?: Penguin Go)?|允许|同意)$',
	]
	assert page.url == 'https://go.penguin.ooo/'


@pytest.mark.asyncio
async def test_slider_wait_retries_during_auth_page_navigation(monkeypatch):
	monkeypatch.setattr(penguin, 'solve_slider', AsyncMock(return_value=False))
	page = FakePage()
	page.url = 'https://qying.site/login?return_url=oauth'
	page.auth_state_queue = [
		{
			'host': penguin.AUTH_CENTER_HOST, 'path': '/login', 'passwordVisible': False,
			'sliderChallenge': True,
		},
		{
			'host': penguin.AUTH_CENTER_HOST, 'path': '/login', 'passwordVisible': True,
			'sliderChallenge': False,
		},
	]
	original_evaluate = page.evaluate
	calls = 0

	async def evaluate(expression, *args):
		nonlocal calls
		if expression == penguin._AUTH_PAGE_STATE:
			calls += 1
			if calls == 2:
				raise RuntimeError('Execution context was destroyed during navigation')
		return await original_evaluate(expression, *args)

	page.evaluate = evaluate
	progress = {'phase': '等待 Auth Center 登录'}

	state = await penguin._wait_for_auth_center_slider(page, progress, allow_manual_captcha=True)

	assert state['host'] == penguin.AUTH_CENTER_HOST
	assert state['passwordVisible'] is True
	assert calls == 3


@pytest.mark.asyncio
async def test_headless_checkin_solves_slider_then_verifies_session_before_claiming(monkeypatch):
	account = Account(
		id=7, name='penguin-demo', base_url='https://go.penguin.ooo',
		username='penguin@example.test', password='private-pass',
	)
	page = FakePage()
	context = FakeContext(page)
	original_evaluate = page.evaluate

	async def evaluate(expression, *args):
		if expression == penguin._AUTH_PAGE_STATE and not page.authenticated:
			return {'host': penguin.AUTH_CENTER_HOST, 'path': '/login', 'sliderChallenge': True}
		return await original_evaluate(expression, *args)

	async def solve(_page):
		assert page.claims == []
		page.authenticated = True
		page.url = 'https://go.penguin.ooo/'
		return True

	async def open_login(_page, _base_url, _account, progress, *, allow_manual_captcha):
		assert allow_manual_captcha is False
		await penguin._wait_for_oauth_callback(page, progress, allow_manual_captcha=False)

	page.evaluate = evaluate
	solver = AsyncMock(side_effect=solve)
	monkeypatch.setattr(penguin, 'solve_slider', solver)
	monkeypatch.setattr(penguin, '_open_login_page', open_login)
	monkeypatch.setattr(penguin, 'load_browser_login_settings', lambda *_args, **_kwargs: FakeSettings())
	monkeypatch.setattr(penguin, 'launch_login_context', lambda _settings: _resolved(context))
	monkeypatch.setattr(penguin, 'prepare_browser_page', _noop)
	monkeypatch.setattr(penguin, 'wait_for_waf_ready', _noop)

	result = await penguin.check_in(account)

	solver.assert_awaited_once_with(page)
	assert result.success is True
	assert result.api_user == 'penguin-user-7'
	assert page.claims == ['csrf-value']
	assert context.closed is True


@pytest.mark.asyncio
async def test_checkin_service_dispatches_penguin_accounts_to_the_site_adapter(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'penguin.db')
	account = store.create(
		name='penguin-demo',
		base_url='https://go.penguin.ooo',
		username='penguin@example.test',
		password='private-pass',
	)
	service = CheckInService(store)
	calls = []

	async def probe(base_url):
		assert base_url == account.base_url
		return penguin.site_info(base_url)

	async def check_in(saved_account):
		calls.append(saved_account.id)
		return newapi.Outcome(True, checked_in=True, api_user='penguin-user-7')

	monkeypatch.setattr(newapi, 'probe', probe)
	monkeypatch.setattr(penguin, 'check_in', check_in)

	result = await service.check_in(account.id)

	assert calls == [account.id]
	assert result.success is True
	assert result.checked_in is True
	assert store.get(account.id).api_user == 'penguin-user-7'
	assert store.get(account.id).last_success is True


@pytest.mark.asyncio
async def test_credential_verification_dispatches_to_penguin_without_checking_in(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'penguin.db')
	service = CheckInService(store)
	account = store.create(
		name='penguin-demo',
		base_url='https://go.penguin.ooo',
		username='penguin@example.test',
		password='private-pass',
	)
	calls = []

	async def probe(_base_url):
		return penguin.site_info(account.base_url)

	async def verify(saved_account):
		calls.append(saved_account.id)
		return CredentialCheck(True, kind='password', username='penguin-demo')

	monkeypatch.setattr(newapi, 'probe', probe)
	monkeypatch.setattr(penguin, 'verify_credential', verify)

	result = await service.verify_credential(account.id)

	assert result.ok is True
	assert result.kind == 'password'
	assert result.username == 'penguin-demo'
	assert calls == [account.id]
	assert store.get(account.id).last_run_at is None
