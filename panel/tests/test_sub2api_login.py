"""Sub2API password login works with optional Turnstile on the real page flow."""
import json
from types import SimpleNamespace

import httpx
import pytest

from panel import browser_login, sub2api
from panel.newapi import Login, Outcome


@pytest.fixture
def login_page(monkeypatch):
	state = SimpleNamespace(
		challenge=False, token=True, response_tag='input', detach_first_click=False,
		detach_second_click=False, detach_after_submit=False, detached_submit_click=1,
		token_delay_checks=0, token_after_reload=None, reloads=0,
		token_checks=0, email_visible=True, fields_enabled=True, enable_fields_on_wait=False,
		terms_notice=False, agreement_required=False, agreement_checked=False,
		terms_accepts=0, login_button='Sign In', submitted=False, closed=False,
		clicks=0, login_clicks=0, token_reads=0, fields={}, login_responses=[],
		has_login_token=True, challenge_after_reload=False, response_listeners=[],
	)

	class Locator:
		def __init__(self, kind='other'):
			self.kind = kind

		@property
		def first(self):
			return self

		async def count(self):
			if self.kind == 'email':
				return int(state.email_visible)
			if self.kind == 'terms':
				return int(state.terms_notice)
			if self.kind == 'agreement':
				return int(state.agreement_required)
			if self.kind == 'challenge':
				return int(state.challenge)
			return 1

		async def is_visible(self):
			return bool(await self.count())

		async def is_enabled(self):
			return self.kind == 'terms' or state.fields_enabled

		async def is_checked(self):
			return state.agreement_checked

		async def check(self, **kwargs):
			assert self.kind == 'agreement'
			state.agreement_checked = True
			state.fields_enabled = True

		async def bounding_box(self):
			return {"x": 0, "y": 0, "height": 50} if state.challenge else None

		async def click(self, **kwargs):
			if self.kind == 'terms':
				state.terms_accepts += 1
				state.terms_notice = False
				state.email_visible = True
				state.fields_enabled = True
				return
			assert sub2api.LOGIN_BUTTON_NAME.fullmatch(state.login_button)
			assert state.fields == {"#email": "user@test", "#password": "password"}
			assert not state.agreement_required or state.agreement_checked
			assert not state.challenge or (state.token and state.clicks)
			state.login_clicks += 1
			if (
				(state.detach_first_click and state.login_clicks == 1)
				or (state.detach_second_click and state.login_clicks == 2)
			):
				if state.detach_after_submit and state.login_clicks == state.detached_submit_click:
					state.submitted = True
				raise RuntimeError(
					"Element 'internal:role=button[name=\"Sign In\"i]' "
					'failed attached check: element not found in DOM'
				)
			state.submitted = True
			if state.login_responses:
				response_data = state.login_responses.pop(0)
				state.has_login_token = response_data['status'] == 200

				class Response:
					url = 'https://native.test/api/v1/auth/login'
					request = SimpleNamespace(method='POST')
					status = response_data['status']

					async def json(self):
						return response_data.get('body', {})

				for listener in state.response_listeners:
					listener(Response())

	class Page:
		url = "https://native.test/login"
		mouse = None

		async def goto(self, *args, **kwargs):
			pass

		async def reload(self, *args, **kwargs):
			state.reloads += 1
			if state.challenge_after_reload:
				state.challenge = True

		def on(self, event, callback):
			assert event == 'response'
			state.response_listeners.append(callback)

		async def wait_for_selector(self, *args, **kwargs):
			if args and args[0] == '#email' and not state.email_visible:
				raise RuntimeError('email field has not mounted yet')

		async def wait_for_function(self, *args, **kwargs):
			if state.submitted or state.fields_enabled:
				return
			if state.enable_fields_on_wait:
				state.fields_enabled = True
				return
			raise RuntimeError('Timed out waiting for the login form')

		def locator(self, selector):
			if selector == '#email':
				return Locator('email')
			if selector == '#login-agreement-consent':
				return Locator('agreement')
			if any(mark in selector for mark in ('turnstile', 'cf-turnstile', 'challenges.cloudflare')):
				return Locator('challenge')
			return Locator()

		async def evaluate(self, script):
			if "localStorage" in script:
				if "refresh_token" in script:
					ready = (
						state.submitted
						and state.has_login_token
						and state.token_checks >= max(1, state.token_delay_checks)
						and (state.token_after_reload is None or state.reloads >= state.token_after_reload)
					)
					return {"access_token": "fresh-access", "refresh_token": "fresh-refresh", "user": "{}"} if ready else None
				state.token_checks += 1
				ready = (
					state.submitted
					and state.has_login_token
					and state.token_checks >= max(1, state.token_delay_checks)
					and (state.token_after_reload is None or state.reloads >= state.token_after_reload)
				)
				return "fresh-access" if ready else None
			state.token_reads += 1
			field_selector = f'{state.response_tag}[name="cf-turnstile-response"]'
			return (
				"challenge-token-long-enough"
				if (
					field_selector in script and state.challenge and state.token and state.clicks
					and (state.token_after_reload is None or state.reloads >= state.token_after_reload)
				)
				else None
			)

		async def fill(self, selector, value):
			assert state.fields_enabled
			state.fields[selector] = value

		def get_by_role(self, role, *, name=None, **kwargs):
			if name in ('同意并继续', 'Agree and continue'):
				return Locator('terms')
			return Locator('login-button')

		async def click(self, *args, **kwargs):
			state.clicks += 1

	page = Page()
	page.mouse = page

	class Context:
		async def new_page(self):
			return page

		async def close(self):
			state.closed = True

	async def launch(*args, **kwargs):
		return Context()

	async def noop(*args, **kwargs):
		pass

	monkeypatch.setattr(browser_login, "launch_login_context", launch)
	monkeypatch.setattr(browser_login, "prepare_browser_page", noop)
	monkeypatch.setattr(sub2api.asyncio, "sleep", noop)
	return state


@pytest.mark.parametrize("challenge", [False, True], ids=["plain-login", "turnstile-login"])
@pytest.mark.parametrize("already_claimed", [False, True], ids=["claim", "already-today"])
async def test_password_login_continues_to_checkin(login_page, monkeypatch, challenge, already_claimed):
	login_page.challenge = challenge
	claimed = already_claimed
	posts = []

	def handler(request):
		nonlocal claimed
		if request.url.path == "/api/v1/settings/public":
			return httpx.Response(200, json={"data": {}})
		assert request.headers["authorization"] == "Bearer fresh-access"
		if request.method == "POST":
			assert request.url.path == "/api/v1/check-in"
			assert not claimed
			assert json.loads(request.content) == {"turnstile_token": ""}
			posts.append(request.url.path)
			claimed = True
			return httpx.Response(200, json={"data": {"reward_amount": 1.5}})
		assert request.url.path == "/api/v1/check-in/status"
		return httpx.Response(200, json={"data": {"enabled": True, "checked_in_today": claimed, "free_balance": 9.75 if claimed else 8.25}})

	real_client = httpx.AsyncClient
	monkeypatch.setattr(sub2api, "_client", lambda base, token=None: real_client(base_url=base, headers={"Authorization": f"Bearer {token}"}, transport=httpx.MockTransport(handler)))
	result = await sub2api.check_in(Login(base_url="https://native.test", username="user@test", password="password"))
	assert result.success, result.error
	assert result.checked_in is (not already_claimed)
	assert result.access_token == "fresh-access"
	assert result.session == "fresh-refresh"
	assert len(posts) == int(not already_claimed)
	assert login_page.submitted and login_page.closed
	assert bool(login_page.token_reads) is challenge
	assert login_page.reloads == 0


async def test_present_but_failed_turnstile_never_submits_password(login_page):
	login_page.challenge = True
	login_page.token = False
	with pytest.raises(RuntimeError, match="Turnstile 未通过"):
		await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert not login_page.submitted
	assert login_page.reloads == 1
	assert login_page.closed


async def test_stuck_turnstile_reloads_once_and_can_finish_login(login_page):
	login_page.challenge = True
	login_page.token_after_reload = 1

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.reloads == 1
	assert login_page.submitted


async def test_login_retries_after_server_reports_a_turnstile_rejection(login_page):
	login_page.challenge_after_reload = True
	login_page.token_after_reload = 1
	login_page.login_responses = [
		{
			'status': 400,
			'body': {'success': False, 'code': 'TURNSTILE_INVALID', 'message': 'Turnstile verification failed'},
		},
		{'status': 200, 'body': {'success': True}},
	]

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.reloads == 1
	assert login_page.login_clicks == 2
	assert login_page.closed


async def test_login_reports_site_error_and_redacts_credentials(login_page):
	login_page.login_responses = [{
		'status': 401,
		'body': {
			'success': False,
			'error': {'code': 'INVALID_CREDENTIALS', 'message': 'Invalid login for user@test with password'},
		},
	}]

	with pytest.raises(RuntimeError) as error:
		await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	message = str(error.value)
	assert 'HTTP 401' in message
	assert 'INVALID_CREDENTIALS' in message
	assert '站点提示：' in message
	assert 'user@test' not in message
	assert 'password' not in message
	assert login_page.reloads == 0
	assert login_page.closed


async def test_turnstile_response_can_be_read_from_a_textarea(login_page):
	login_page.challenge = True
	login_page.response_tag = 'textarea'
	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert result["access_token"] == "fresh-access"
	assert login_page.submitted


async def test_sign_in_is_retried_after_spa_detaches_button(login_page):
	login_page.detach_first_click = True
	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert result["access_token"] == "fresh-access"
	assert login_page.login_clicks == 2


async def test_detached_submit_waits_for_login_token_before_retrying(login_page):
	login_page.detach_first_click = True
	login_page.detach_after_submit = True
	login_page.token_delay_checks = 4
	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert result["access_token"] == "fresh-access"
	assert login_page.login_clicks == 1
	assert login_page.token_checks >= 4


async def test_second_detachment_can_still_return_a_delayed_login_token(login_page):
	login_page.detach_first_click = True
	login_page.detach_second_click = True
	login_page.detach_after_submit = True
	login_page.detached_submit_click = 2
	login_page.token_delay_checks = 4

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result["access_token"] == "fresh-access"
	assert login_page.login_clicks == 2


async def test_login_waits_for_disabled_fields_to_become_enabled(login_page):
	login_page.fields_enabled = False
	login_page.enable_fields_on_wait = True
	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert result["access_token"] == "fresh-access"
	assert login_page.fields_enabled


async def test_disabled_login_form_gets_a_clear_error(login_page):
	login_page.fields_enabled = False
	with pytest.raises(RuntimeError, match='登录表单仍处于禁用状态'):
		await sub2api.browser_login("https://native.test", "user@test", "password", "test")
	assert not login_page.submitted


async def test_login_agrees_to_luna_updated_terms_before_submitting(login_page):
	login_page.terms_notice = True
	login_page.fields_enabled = False

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.terms_accepts == 1
	assert login_page.submitted


async def test_luna_terms_notice_is_handled_before_the_email_field_mounts(login_page):
	login_page.terms_notice = True
	login_page.email_visible = False
	login_page.fields_enabled = False

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.terms_accepts == 1
	assert login_page.email_visible


async def test_openminds_login_checks_its_agreement_before_unlocking_form(login_page):
	login_page.agreement_required = True
	login_page.fields_enabled = False

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.agreement_checked
	assert login_page.submitted


async def test_already_checked_openminds_agreement_is_not_toggled_off(login_page):
	login_page.agreement_required = True
	login_page.agreement_checked = True

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'
	assert login_page.agreement_checked


@pytest.mark.parametrize('button_name', ['登录', 'Login', 'Sign In'])
async def test_localized_login_button_is_supported(login_page, button_name):
	login_page.login_button = button_name

	result = await sub2api.browser_login("https://native.test", "user@test", "password", "test")

	assert result['access_token'] == 'fresh-access'


async def test_required_login_agreement_uses_browser_even_when_api_login_is_enabled(monkeypatch):
	requests = []
	settings = {"turnstile_enabled": False, "login_agreement_enabled": True}

	def handler(request):
		requests.append(request.url.path)
		if request.url.path == '/api/v1/settings/public':
			return httpx.Response(200, json={"data": settings})
		raise AssertionError(f'Unexpected request: {request.method} {request.url.path}')

	real_client = httpx.AsyncClient
	monkeypatch.setattr(
		sub2api,
		'_client',
		lambda base, token=None: real_client(
			base_url=base, transport=httpx.MockTransport(handler),
		),
	)
	seen = []

	async def browser_login(base_url, username, password, profile_name):
		seen.append((base_url, username, password))
		return {
			'access_token': 'browser-access',
			'refresh_token': 'browser-refresh',
			'user': {'id': 7, 'email': username},
		}

	monkeypatch.setattr(sub2api, 'browser_login', browser_login)
	result = await sub2api.login_with_password(
		Login(base_url='https://openminds.one', username='user@test', password='password'),
	)

	assert result['access_token'] == 'browser-access'
	assert seen == [('https://openminds.one', 'user@test', 'password')]
	assert requests == ['/api/v1/settings/public'], 'the HTTP login endpoint must not bypass consent'


def test_changed_api_user_id_with_missing_email_is_reported_as_unverified():
	credentials = Outcome(False, api_user='old-id', access_token='old-token')

	with pytest.raises(ValueError, match='账号身份无法确认'):
		sub2api.adopt_login_credentials(
			credentials,
			{'access_token': 'new-token', 'user': {'id': 'new-id', 'username': 'openminds'}},
			expected_username='user@example.com',
		)

	assert (credentials.api_user, credentials.access_token) == ('old-id', 'old-token')


def test_changed_api_user_id_with_matching_email_can_be_adopted():
	credentials = Outcome(False, api_user='old-id', access_token='old-token')

	sub2api.adopt_login_credentials(
		credentials,
		{'access_token': 'new-token', 'user': {'id': 'new-id', 'email': 'user@example.com'}},
		expected_username='user@example.com',
	)

	assert (credentials.api_user, credentials.access_token) == ('new-id', 'new-token')


def test_changed_api_user_id_with_a_different_email_is_rejected():
	credentials = Outcome(False, api_user='old-id', access_token='old-token')

	with pytest.raises(ValueError, match='与保存邮箱不一致'):
		sub2api.adopt_login_credentials(
			credentials,
			{'access_token': 'new-token', 'user': {'id': 'new-id', 'email': 'other@example.com'}},
			expected_username='user@example.com',
		)

	assert (credentials.api_user, credentials.access_token) == ('old-id', 'old-token')
