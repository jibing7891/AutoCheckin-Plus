"""The panel only observes the official login and deliberately clicks check-in once."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from panel import newapi, stellaisle as site
from panel.app import create_app
from panel.service import CheckInService
from panel.store import Account, AccountStore


ACCOUNT = Account(id=1, name='飓星', base_url=site.ORIGIN, username='Alice@example.org', password='test-secret')
USER = {'id': 23, 'email': 'alice@example.org', 'username': 'alice', 'quota': 7_500_000, 'gift_quota': 5000}
CALENDAR = {
	'month': '2026-12', 'today': '2026-12-18', 'checked_today': False,
	'enabled': True, 'recharge_required': False, 'recharged': False,
}


async def test_exact_probe_never_posts_or_uses_the_generic_route_scan(monkeypatch):
	monkeypatch.setattr(newapi, '_client', lambda *a, **kw: pytest.fail('unexpected HTTP probe'))
	for suffix in ('', '/', ':443/', '/start', '/start/'):
		info = await newapi.probe(site.ORIGIN + suffix)
		assert info.backend == 'stellaisle' and info.base_url == site.ORIGIN
		assert info.mechanism == 'endpoint' and info.login_methods == ('password',)
		assert info.turnstile and info.status_path == info.checkin_path == '/api/user/checkin'
	for suffix in ('@example.org', ':8080', '/other', '?url=x', '/START', '.example.org', '/start#x'):
		assert not site.matches_site(site.ORIGIN + suffix)
	assert not site.matches_site('http://token.stellaisle.com')


def reply(path, data, method='GET', status=200):
	return SimpleNamespace(
		url=site.ORIGIN + path, status=status, ok=status == 200,
		request=SimpleNamespace(method=method),
		json=AsyncMock(return_value={'success': True, 'data': dict(data)}),
	)


@pytest.fixture
def browser(monkeypatch, tmp_path):
	monkeypatch.setenv('CHECKIN_BROWSER_PROFILE_DIR', str(tmp_path))
	profile = tmp_path / 'stellaisle' / site.profile_key(ACCOUNT)
	profile.mkdir(parents=True)
	page = Mock(url=site.START, user=dict(USER), calendar=dict(CALENDAR))
	page.is_closed.return_value = False
	page.on.side_effect = lambda event, fn: setattr(page, 'observe' if event == 'response' else 'request', fn)
	button = page.locator.return_value.get_by_role.return_value
	button.is_visible = AsyncMock(return_value=True)
	button.is_enabled = AsyncMock(return_value=True)
	button.click = AsyncMock()
	page.button = button

	async def goto(url, **kwargs):
		assert url == site.START
		page.observe(reply(site.SELF_PATH, page.user))
		page.observe(reply(site.CHECKIN_PATH, page.calendar))

	page.goto = AsyncMock(side_effect=goto)
	context = SimpleNamespace(pages=[page], close=AsyncMock())
	page.launch = AsyncMock(return_value=context)
	monkeypatch.setattr(site, 'launch_login_context', page.launch)
	return page


@pytest.mark.parametrize('updates,message', [
	({'enabled': False}, '暂停'),
	({'recharge_required': True}, '充值'),
	({'checked_today': 'false'}, '记录'),
	({'month': '2026-11'}, '记录'),
	({'today': '2026-12-32'}, '记录'),
	({'enabled': 1}, '条件'),
])
async def test_invalid_or_locked_calendar_never_submits(browser, updates, message):
	browser.calendar.update(updates)
	result = await site.check_in(ACCOUNT)
	assert not result.success and message in result.error
	browser.button.click.assert_not_awaited()


async def test_balance_and_already_done_are_read_only(browser):
	result = await site.read_balance(ACCOUNT)
	assert result.success and result.after_quota == 15.01
	browser.calendar['checked_today'] = True
	result = await site.check_in(ACCOUNT)
	assert result.success and result.checked_in is False and result.awarded is None
	assert result.before_quota == result.after_quota == 15.01
	browser.button.click.assert_not_awaited()


async def test_success_includes_only_new_milestones_and_combined_wallet(browser):
	async def post(**kwargs):
		month = {**CALENDAR, 'checked_today': True}
		browser.observe(reply(site.CHECKIN_PATH, {
			'month': month, 'cents': 1, 'milestones': [{'required': 7, 'cents': 100}],
		}, 'POST'))
		browser.observe(reply(site.SELF_PATH, {**USER, 'gift_quota': 510_000}))

	browser.button.click.side_effect = post
	result = await site.check_in(ACCOUNT, interactive=True)
	assert result.success and result.checked_in and result.awarded == 1.01
	assert result.before_quota == 15.01 and result.after_quota == 16.02
	assert browser.launch.call_args.args[0].headless is False
	browser.button.click.assert_awaited_once()


@pytest.mark.parametrize('day,success', [('2026-12-18', True), ('2026-12-19', False)])
async def test_ambiguous_post_rereads_fresh_calendar_without_reposting(browser, monkeypatch, day, success):
	async def post(**kwargs):
		browser.observe(reply(site.CHECKIN_PATH, {}, 'POST', 500))
		browser.calendar.update(checked_today=True, today=day)

	initial_goto = browser.goto.side_effect

	async def delayed_goto(url, **kwargs):
		# React only issues its GETs after the new page is ready.
		if browser.goto.await_count > 1:
			assert browser.observe.__self__.calendar is None and browser.observe.__self__.user is None
		await initial_goto(url, **kwargs)

	browser.goto.side_effect = delayed_goto
	browser.button.click.side_effect = post
	monkeypatch.setattr(asyncio, 'sleep', AsyncMock())
	result = await site.check_in(ACCOUNT)
	assert result.success is success and not result.checked_in and result.awarded is None
	assert browser.goto.await_count == 2
	browser.button.click.assert_awaited_once()


async def test_wrong_account_and_expired_background_login_never_submit(browser):
	browser.user['email'] = 'other@example.org'
	result = await site.check_in(ACCOUNT)
	assert not result.success and '不一致' in result.error
	browser.url = site.ORIGIN + '/sign-in?redirect=%2Fstart'
	result = await site.check_in(ACCOUNT)
	assert not result.success and '单独点击' in result.error
	assert browser.launch.call_args.args[0].headless
	browser.wait_for_selector.assert_not_called()
	browser.button.click.assert_not_awaited()


async def test_account_switched_while_waiting_for_verification(browser):
	async def ready(**kwargs):
		browser.observe(reply(site.SELF_PATH, {**USER, 'id': 24, 'email': 'bob@example.org'}))
		return True

	browser.button.is_enabled.side_effect = ready
	result = await site.check_in(ACCOUNT, interactive=True)
	assert not result.success and '不一致' in result.error
	browser.button.click.assert_not_awaited()


async def test_first_background_run_does_not_open_a_window_or_attempt_password_login(browser):
	result = await site.check_in(replace(ACCOUNT, id=2))
	assert not result.success and '单独点击' in result.error
	browser.launch.assert_not_awaited()


@pytest.mark.parametrize('failure', ['username', 'password', 'selector'])
async def test_autofill_failure_keeps_window_open_until_manual_login(browser, monkeypatch, failure):
	# Browser dependencies are optional in CI. Model their input failure at the form boundary.
	class ElementNotReceivingEventsError(Exception):
		pass

	context = browser.launch.return_value
	browser.url = site.ORIGIN + '/sign-in?redirect=%2Fstart'
	username = SimpleNamespace(input_value=AsyncMock(side_effect=['', ACCOUNT.username]), fill=AsyncMock())
	password = SimpleNamespace(input_value=AsyncMock(return_value=''), fill=AsyncMock())
	browser.wait_for_selector = AsyncMock(side_effect=[username, password])
	if failure == 'selector':
		browser.wait_for_selector.side_effect = TimeoutError()
	else:
		field = username if failure == 'username' else password
		field.fill.side_effect = ElementNotReceivingEventsError('input covered')

	ticks = 0

	async def manual_login(_):
		nonlocal ticks
		ticks += 1
		context.close.assert_not_awaited()
		if ticks == 3:
			browser.url = site.START
			browser.observe(reply(site.SELF_PATH, USER))
			browser.observe(reply(site.CHECKIN_PATH, {**CALENDAR, 'checked_today': True}))

	monkeypatch.setattr(asyncio, 'sleep', manual_login)
	result = await site.check_in(ACCOUNT, interactive=True)
	assert result.success and result.checked_in is False
	assert ticks == 3 and not browser.launch.call_args.args[0].humanize
	assert browser.wait_for_selector.await_count == (1 if failure == 'selector' else 2)
	if failure != 'password':
		password.fill.assert_not_awaited()
	browser.button.click.assert_not_awaited()
	context.close.assert_awaited_once()


@pytest.mark.parametrize('after_name,after_password', [('other', ''), (ACCOUNT.username, 'in-progress')])
async def test_autofill_leaves_manual_edits_untouched(browser, after_name, after_password):
	browser.url = site.ORIGIN + '/sign-in'
	username = SimpleNamespace(input_value=AsyncMock(side_effect=['', after_name]), fill=AsyncMock())
	password = SimpleNamespace(input_value=AsyncMock(side_effect=['', after_password]), fill=AsyncMock())
	browser.wait_for_selector = AsyncMock(side_effect=[username, password])
	await site._fill_login(browser, ACCOUNT)
	password.fill.assert_not_awaited()


async def test_manual_login_autofills_only_the_official_form(browser):
	username = SimpleNamespace(input_value=AsyncMock(side_effect=['', ACCOUNT.username]), fill=AsyncMock())
	password = SimpleNamespace(input_value=AsyncMock(return_value=''), fill=AsyncMock())
	browser.wait_for_selector = AsyncMock(side_effect=[username, password, username, password])
	browser.url = 'https://example.org/sign-in'
	with pytest.raises(site._SiteError):
		await site._fill_login(browser, ACCOUNT)
	username.fill.assert_not_awaited()
	password.fill.assert_not_awaited()
	browser.url = site.ORIGIN + '/sign-in?redirect=%2Fstart'
	await site._fill_login(browser, ACCOUNT)
	username.fill.assert_awaited_once_with(ACCOUNT.username)
	password.fill.assert_awaited_once_with(ACCOUNT.password)
	browser.locator.assert_not_called()


@pytest.fixture
def login_form(browser):
	browser.url = site.ORIGIN + '/sign-in?redirect=%2Fstart'
	fields = []
	for value in (ACCOUNT.username, ACCOUNT.password):
		field = SimpleNamespace(input_value=AsyncMock(return_value=value), fill=AsyncMock())
		fields.append(field)
	browser.wait_for_selector = AsyncMock(side_effect=fields)

	def checkbox(label):
		box = SimpleNamespace(checked=False, is_visible=AsyncMock(return_value=True), evaluate=AsyncMock(return_value=label))
		box.is_checked = AsyncMock(side_effect=lambda: box.checked)
		box.check = AsyncMock(side_effect=lambda **kw: setattr(box, 'checked', True))
		return box

	boxes = [checkbox(text) for text in site._DECLARATIONS[0]]
	submit = SimpleNamespace(
		inner_text=AsyncMock(return_value='登录'), is_visible=AsyncMock(return_value=True),
		is_enabled=AsyncMock(return_value=True), click=AsyncMock(),
	)
	form = browser.locator.return_value
	privacy = SimpleNamespace(wait_for=AsyncMock())
	form.locator.side_effect = {
		'a[href="/privacy-policy"]': privacy,
		'[role="checkbox"][data-slot="checkbox"]': SimpleNamespace(element_handles=AsyncMock(return_value=boxes)),
		'button[type="submit"]': SimpleNamespace(element_handles=AsyncMock(return_value=[submit])),
	}.__getitem__
	return SimpleNamespace(fields=fields, boxes=boxes, submit=submit, privacy=privacy)


@pytest.mark.parametrize('mode', ['manual', 'scheduled', 'balance'])
async def test_login_recovers_once_and_waits_for_site_to_enable_button(browser, login_form, mode):
	agreed, region = login_form.boxes
	agreed.checked = True
	login_form.submit.is_enabled.side_effect = [False, True]

	async def sign_in(**kwargs):
		assert agreed.checked and region.checked
		browser.request(SimpleNamespace(method='POST', url=site.LOGIN_URL))
		browser.observe(reply('/api/user/login', USER, 'POST'))
		browser.url = site.START
		browser.observe(reply(site.SELF_PATH, USER))
		if mode != 'balance':
			browser.observe(reply(site.CHECKIN_PATH, {**CALENDAR, 'checked_today': True}))

	login_form.submit.click.side_effect = sign_in
	account = replace(ACCOUNT, auto_recover=True, id=2)
	if mode == 'balance':
		result = await site.read_balance(account)
	else:
		result = await site.check_in(account, interactive=mode == 'manual')
		assert result.checked_in is False
	assert result.success and result.after_quota == 15.01
	settings = browser.launch.call_args.args[0]
	assert not settings.humanize and settings.headless == (mode != 'manual')
	agreed.check.assert_not_awaited()
	region.check.assert_awaited_once()
	login_form.submit.click.assert_awaited_once()
	browser.button.click.assert_not_awaited()


@pytest.mark.parametrize('reason', ['manual_only', 'wrong_user', 'pending_post', 'revoked', 'user_unchecked'])
async def test_recovery_cannot_submit_without_current_consent(browser, login_form, reason):
	view = site._CalendarPage(browser)
	if reason == 'wrong_user':
		login_form.fields[0].input_value.return_value = 'other'
	if reason == 'pending_post':
		browser.request(SimpleNamespace(method='POST', url=site.LOGIN_URL))
	if reason == 'revoked':
		view.still_authorized = lambda: not login_form.boxes[1].checked
	if reason == 'user_unchecked':
		login_form.submit.is_enabled.side_effect = lambda: setattr(login_form.boxes[0], 'checked', False) or True
	await view._recover_login(replace(ACCOUNT, auto_recover=reason != 'manual_only'), login_form.fields)
	if reason not in ('revoked', 'user_unchecked'):
		for box in login_form.boxes:
			box.check.assert_not_awaited()
	login_form.submit.click.assert_not_awaited()


async def test_changed_region_declaration_never_checks_either_box(browser, login_form):
	login_form.boxes[1].evaluate.return_value = '另一项声明'
	result = await site.check_in(replace(ACCOUNT, auto_recover=True))
	assert not result.success and '声明已变化' in result.error
	for box in login_form.boxes:
		box.check.assert_not_awaited()
	login_form.submit.click.assert_not_awaited()


async def test_login_waits_for_the_complete_terms_before_reading_them(browser, login_form):
	terms, region = login_form.boxes
	terms.evaluate.return_value = '我已阅读并同意 服务条款 和 使用政策.'
	async def loaded(**kwargs):
		terms.check.assert_not_awaited()
		region.check.assert_not_awaited()
		terms.evaluate.return_value = site._DECLARATIONS[0][0]
	login_form.privacy.wait_for.side_effect = loaded
	await site._CalendarPage(browser)._recover_login(replace(ACCOUNT, auto_recover=True), login_form.fields)
	login_form.privacy.wait_for.assert_awaited_once()
	login_form.submit.click.assert_awaited_once()


async def test_recovery_never_forces_a_disabled_button(browser, login_form, monkeypatch):
	monkeypatch.setattr(site, 'RECOVERY_TIMEOUT_S', 0.1)
	login_form.submit.is_enabled.return_value = False
	result = await site.check_in(replace(ACCOUNT, auto_recover=True))
	assert not result.success and '单独点击' in result.error
	login_form.submit.click.assert_not_awaited()


async def test_failed_login_does_not_submit_twice_or_leak_failures(browser, login_form):
	async def reject(**kwargs):
		browser.request(SimpleNamespace(method='POST', url=site.LOGIN_URL))
		browser.observe(reply('/api/user/login', {'error': ACCOUNT.password}, 'POST', 401))

	login_form.submit.click.side_effect = reject
	result = await site.check_in(replace(ACCOUNT, auto_recover=True))
	assert not result.success and '登录' in result.error and ACCOUNT.password not in result.error
	login_form.submit.click.assert_awaited_once()
	browser.button.click.assert_not_awaited()


def test_panel_dispatch_and_profile_lifecycle(browser, tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'test.db')
	account = store.create(name=ACCOUNT.name, base_url=ACCOUNT.base_url, username=ACCOUNT.username, password=ACCOUNT.password)
	service = CheckInService(store)
	assert site.profile_key(account) == site.profile_key(ACCOUNT)
	assert site.profile_key(account) != site.profile_key(replace(account, username='bob'))
	assert not service.orphan_profiles()
	monkeypatch.setattr(newapi, '_client', lambda *a, **kw: pytest.fail('generic New API request'))
	browser.calendar['checked_today'] = True
	path = f'/api/accounts/{account.id}'
	with TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1') as client:
		response = client.post(path + '/check-in')
		assert response.json()['success'] and response.json()['checked_in'] is False
		assert not browser.launch.call_args.args[0].headless
		assert ACCOUNT.password not in response.text and 'session' not in response.json()
		assert client.post('/api/check-in', json={'account_ids': [account.id]}).json()[str(account.id)]['success']
		assert browser.launch.call_args.args[0].headless
		assert client.post(path + '/refresh-balance').json()['balance'] == 15.01
		assert store.get(account.id).last_quota == 15.01
		assert client.delete(path).json()['profile_removed']
		assert not (tmp_path / 'stellaisle' / site.profile_key(account)).exists()
	browser.button.click.assert_not_awaited()
