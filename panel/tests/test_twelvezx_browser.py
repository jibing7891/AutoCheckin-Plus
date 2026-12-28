"""12ZX official dialog interaction with a simulated page and no browser process."""
from asyncio import get_running_loop
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from panel import twelvezx_browser as site
from panel.store import Account
from panel.vendor.utils.browser import BrowserLoginSettings


ACCOUNT = Account(
    id=1, name='Main', base_url='https://api.12zx.net', api_user='42',
    access_token='private-dashboard-token', session='private-cookie',
)
TOKEN = {'id': 7, 'name': 'Main token'}


@pytest.fixture(autouse=True)
def browser_runtime(monkeypatch, tmp_path):
    # Shared launch logic is already covered by profile and browser tests.
    # This adapter must choose an isolated, temporary account configuration.
    settings = BrowserLoginSettings(
        headless=True, humanize=True, wait_timeout_ms=60_000,
        profile_dir=tmp_path / 'twelvezx-renewal' / 'account-1',
        cloakbrowser_binary_path=None, persist_profile=False,
    )
    tab = Mock(add_locator_handler=AsyncMock())
    context = SimpleNamespace(
        new_page=AsyncMock(return_value=tab), add_init_script=AsyncMock(),
        add_cookies=AsyncMock(), close=AsyncMock(),
    )
    load = Mock(return_value=settings)
    launch = AsyncMock(return_value=context)
    checkbox = AsyncMock(return_value=False)
    monkeypatch.setattr(site, 'load_browser_login_settings', load)
    monkeypatch.setattr(site, 'launch_login_context', launch)
    monkeypatch.setattr(site.browser_login, '_click_turnstile', checkbox)
    return SimpleNamespace(settings=settings, load=load, launch=launch,
                           context=context, page=tab, checkbox=checkbox)


@pytest.fixture
def verification(monkeypatch):
    ready = AsyncMock(return_value=True)
    monkeypatch.setattr(site, '_wait_for_verification', ready)
    return ready


@pytest.mark.parametrize('changes', [
    {'base_url': 'https://api.12zx.net.invalid'}, {'base_url': 'http://api.12zx.net'},
    {'base_url': site.ORIGIN + '/tokens'}, {'api_user': None}, {'access_token': None},
])
async def test_rejects_invalid_account_before_opening_browser(browser_runtime, changes):
    with pytest.raises(site.RenewalError):
        async with site.open_page(replace(ACCOUNT, **changes), interactive=False):
            pytest.fail('unexpected page')
    browser_runtime.launch.assert_not_awaited()
    browser_runtime.load.assert_not_called()


@pytest.mark.parametrize('interactive', [False, True])
async def test_shared_browser_launch_is_temporary_and_cleans_up_on_error(browser_runtime, interactive):
    with pytest.raises(RuntimeError, match='test failure'):
        async with site.open_page(ACCOUNT, interactive=interactive):
            raise RuntimeError('test failure')
    browser_runtime.load.assert_called_once_with('account-1', 'twelvezx-renewal', persist_profile=False)
    settings = browser_runtime.launch.await_args.args[0]
    assert settings.headless is not interactive and settings.persist_profile is False
    assert settings.profile_dir == browser_runtime.settings.profile_dir
    assert browser_runtime.launch.await_args.kwargs == {'use_proxy': True}
    browser_runtime.page.add_locator_handler.assert_awaited_once()
    browser_runtime.context.close.assert_awaited_once()


async def test_saved_login_is_scoped_to_the_exact_origin(browser_runtime):
    account = replace(ACCOUNT, access_token='saved-token-"\\\'')
    async with site.open_page(account, interactive=False):
        pass
    script = browser_runtime.context.add_init_script.await_args.args[0]
    assert script.startswith('if (location.origin === ' + json.dumps(site.ORIGIN) + ') {')
    token_literal = script.split("localStorage.setItem('access_token', ", 1)[1].rsplit(');}', 1)[0]
    assert json.loads(token_literal) == account.access_token
    browser_runtime.context.add_cookies.assert_awaited_once_with([{
        'name': 'session', 'value': account.session, 'url': site.ORIGIN,
        'secure': True, 'httpOnly': True, 'sameSite': 'Lax',
    }])
    browser_runtime.context.new_page.assert_awaited_once()


async def test_accounts_select_separate_browser_settings_and_omit_missing_cookie(browser_runtime):
    for account in [replace(ACCOUNT, session=None), replace(ACCOUNT, id=2, api_user='55', session=None)]:
        async with site.open_page(account, interactive=False):
            pass
    assert [call.args[0] for call in browser_runtime.load.call_args_list] == ['account-1', 'account-2']
    browser_runtime.context.add_cookies.assert_not_awaited()
    assert browser_runtime.context.close.await_count == 2


async def test_launch_errors_do_not_disclose_credentials(browser_runtime):
    browser_runtime.launch.side_effect = RuntimeError(ACCOUNT.access_token)
    with pytest.raises(site.RenewalError, match='无法启动续期浏览器') as exc:
        async with site.open_page(ACCOUNT, interactive=False):
            pytest.fail('unexpected page')
    assert ACCOUNT.access_token not in str(exc.value)
    browser_runtime.context.close.assert_not_awaited()


async def test_context_is_closed_if_login_initialization_fails(browser_runtime):
    browser_runtime.context.add_init_script.side_effect = RuntimeError('failed setup')
    with pytest.raises(RuntimeError, match='failed setup'):
        async with site.open_page(ACCOUNT, interactive=False):
            pytest.fail('unexpected page')
    browser_runtime.context.close.assert_awaited_once()
    browser_runtime.context.new_page.assert_not_awaited()


async def test_announcement_handler_only_closes_the_current_announcement():
    tab = Mock(add_locator_handler=AsyncMock())
    close = tab.locator.return_value.filter.return_value.filter.return_value.get_by_role.return_value
    close.click = AsyncMock()
    await site._handle_announcement(tab)
    control, callback = tab.add_locator_handler.await_args.args
    assert control is close
    label = tab.locator.return_value.filter.return_value.filter.return_value.get_by_role.call_args.kwargs['name']
    assert label.fullmatch('关闭公告') and label.fullmatch('Close')
    assert not label.fullmatch('今日关闭') and not label.fullmatch('Dismiss today')
    await callback()
    close.click.assert_awaited_once_with()


def response(path, body, method='GET'):
    return SimpleNamespace(
        url=site.ORIGIN + path, request=SimpleNamespace(method=method),
        ok=True, json=AsyncMock(return_value=body),
    )


@pytest.fixture
def page():
    tab = Mock()
    tab.identity = response('/api/user/self', {'success': True, 'data': {'id': 42}})
    tab.receipt = response('/api/token/7/renew', {'success': True}, 'POST')
    tab.redirect = None
    tab.open_button = SimpleNamespace(click=AsyncMock())
    tab.submit_button = SimpleNamespace(
        click=AsyncMock(), wait_for=AsyncMock(), is_visible=AsyncMock(return_value=True),
        is_enabled=AsyncMock(return_value=True),
    )
    tab.checkbox = SimpleNamespace(check=AsyncMock(), is_checked=AsyncMock(return_value=False))
    tab.description = SimpleNamespace(inner_text=AsyncMock(return_value='将「Main token」续期 24 小时'))

    async def goto(url, **kwargs):
        tab.url = tab.redirect or url

    @asynccontextmanager
    async def expect_response(predicate, **kwargs):
        reply = tab.identity if predicate(tab.identity) else tab.receipt
        assert predicate(reply)
        assert not predicate(SimpleNamespace(url=reply.url.replace('12zx.net', 'other.test'), request=reply.request))
        if reply is tab.receipt:
            assert not predicate(SimpleNamespace(url=reply.url, request=SimpleNamespace(method='GET')))
        value = get_running_loop().create_future()
        value.set_result(reply)
        yield SimpleNamespace(value=value)

    tab.goto = AsyncMock(side_effect=goto)
    tab.wait_for_load_state = AsyncMock()
    tab.expect_response = expect_response
    tab.locator.side_effect = {
        'footer': tab.footer,
        'section[role="dialog"][aria-labelledby="token-renew-title"]': tab.dialog,
        'section[role="dialog"][aria-labelledby="public-quota-renew-title"]': tab.dialog,
    }.__getitem__
    tab.dialog.locator.side_effect = {
        '#token-renew-description': tab.description,
        'input[type="checkbox"]': tab.checkbox,
    }.__getitem__
    tab.footer.filter.return_value.get_by_role.return_value = tab.open_button
    tab.get_by_role.return_value = tab.open_button
    tab.dialog.get_by_role.side_effect = lambda role, name: {
        'button': tab.submit_button, 'checkbox': tab.checkbox,
    }[role]
    return tab


@pytest.mark.parametrize('token,balance', [(TOKEN, False), (TOKEN, True), (None, True)])
async def test_targets_one_exact_token_or_the_dashboard(page, verification, token, balance):
    if not token:
        page.receipt = response('/api/user/self/public-quota/renew', {'success': True}, 'POST')
    page.checkbox.is_checked.return_value = balance
    await site.submit(page, ACCOUNT, token, balance, interactive=False, current=lambda: True)
    assert page.url == site.ORIGIN + ('/tokens' if token else '/dashboard')
    page.wait_for_load_state.assert_awaited_once()
    if token:
        page.get_by_text.assert_called_once_with('#7', exact=True)
        page.footer.filter.assert_called_once_with(has=page.get_by_text.return_value)
        page.checkbox.is_checked.assert_awaited_once()
    if token and balance:
        page.checkbox.check.assert_awaited_once()
    else:
        page.checkbox.check.assert_not_awaited()
    page.open_button.click.assert_awaited_once()
    verification.assert_awaited_once()
    assert verification.await_args.kwargs['url'] == page.url
    page.submit_button.click.assert_awaited_once()
    page.receipt.json.assert_awaited_once()


@pytest.mark.parametrize('interactive,wait_ms,attempts', [(False, 45_000, 2), (True, 180_000, 1)])
async def test_verification_failure_is_bounded_and_never_submits(page, verification, interactive, wait_ms, attempts):
    verification.return_value = False
    with pytest.raises(site.NeedsVerification, match='自动验证未通过'):
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=interactive, current=lambda: True)
    assert verification.await_count == attempts and page.goto.await_count == attempts
    assert all(call.kwargs['timeout_ms'] == wait_ms for call in verification.await_args_list)
    page.submit_button.click.assert_not_awaited()
    page.receipt.json.assert_not_awaited()


async def test_second_preparation_can_complete_but_never_repeats_submission(page, verification):
    verification.side_effect = [False, True]
    await site.submit(page, ACCOUNT, TOKEN, False, interactive=False, current=lambda: True)
    assert page.goto.await_count == 2 and verification.await_count == 2
    page.submit_button.click.assert_awaited_once()
    page.receipt.json.assert_awaited_once()


async def test_revoking_consent_after_first_wait_prevents_second_preparation(page, verification):
    allowed = True

    async def failed(*args, **kwargs):
        nonlocal allowed
        allowed = False
        return False

    verification.side_effect = failed
    with pytest.raises(site.RenewalError, match='已取消'):
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=False, current=lambda: allowed)
    page.goto.assert_awaited_once()
    page.submit_button.click.assert_not_awaited()


@pytest.mark.parametrize('change', ['redirect', 'wrong-user', 'logged-out'])
async def test_wrong_identity_or_redirect_stops_before_dialog(page, verification, change):
    if change == 'redirect':
        page.redirect = 'https://api.12zx.net.invalid/tokens'
    elif change == 'wrong-user':
        page.identity.json.return_value = {'success': True, 'data': {'id': 43}}
    else:
        page.identity.ok = False
    with pytest.raises(site.RenewalError, match='账号不匹配'):
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=True, current=lambda: True)
    page.open_button.click.assert_not_awaited()
    page.submit_button.click.assert_not_awaited()
    verification.assert_not_awaited()


@pytest.mark.parametrize('change', ['changed-account', 'changed-option', 'changed-token', 'switched-token', 'navigated', 'closed'])
async def test_rechecks_target_and_consent_before_clicking(page, verification, change):
    if change == 'changed-option':
        page.checkbox.is_checked.return_value = True
    elif change == 'changed-token':
        page.description.inner_text.return_value = 'another token'
    elif change == 'switched-token':
        page.description.inner_text.side_effect = ['Renew “Main token” for 24 hours', 'Renew “Main token 2” for 24 hours']
    elif change == 'navigated':
        verification.side_effect = lambda *args, **kwargs: setattr(page, 'url', 'https://other.test/tokens') or True
    elif change == 'closed':
        verification.side_effect = site.RenewalError('官网续期窗口已关闭')
    with pytest.raises(site.RenewalError) as exc:
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=True, current=lambda: change != 'changed-account')
    assert not isinstance(exc.value, site.NeedsVerification)
    page.submit_button.click.assert_not_awaited()


@pytest.mark.parametrize('body', [None, {'success': 1}, {'success': False, 'message': ACCOUNT.access_token}])
async def test_uncertain_receipt_never_retries_or_exposes_upstream_text(page, verification, body):
    page.receipt.json.return_value = body
    with pytest.raises(site.RenewalError, match='官网未确认') as exc:
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=False, current=lambda: True)
    assert ACCOUNT.access_token not in str(exc.value)
    page.submit_button.click.assert_awaited_once()
    page.goto.assert_awaited_once()
    verification.assert_awaited_once()


@pytest.mark.parametrize('failure', ['click', 'response'])
async def test_exceptions_after_submission_do_not_retry(page, verification, failure):
    if failure == 'click':
        page.submit_button.click.side_effect = TimeoutError('lost result')
    else:
        page.receipt.json.side_effect = TimeoutError('lost result')
    with pytest.raises(TimeoutError):
        await site.submit(page, ACCOUNT, TOKEN, False, interactive=False, current=lambda: True)
    page.submit_button.click.assert_awaited_once()
    page.goto.assert_awaited_once()
    verification.assert_awaited_once()


@pytest.fixture
def clock(monkeypatch):
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    sleeper = AsyncMock(side_effect=sleep)
    monkeypatch.setattr(site, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(site, 'asyncio', SimpleNamespace(sleep=sleeper))
    return sleeper


async def test_wait_clicks_common_widget_and_requires_official_button_enabled(page, browser_runtime, clock):
    page.url = site.ORIGIN + '/tokens'
    page.submit_button.is_enabled.side_effect = [False, False, True]
    assert await site._wait_for_verification(page, page.submit_button, url=page.url, current=lambda: True, timeout_ms=2000)
    assert browser_runtime.checkbox.await_count == 2
    browser_runtime.checkbox.assert_awaited_with(page)
    assert clock.await_count == 2
    page.submit_button.click.assert_not_awaited()


async def test_wait_does_not_touch_widget_after_official_button_is_enabled(page, browser_runtime, clock):
    page.url = site.ORIGIN + '/tokens'
    assert await site._wait_for_verification(page, page.submit_button, url=page.url, current=lambda: True, timeout_ms=2000)
    browser_runtime.checkbox.assert_not_awaited()
    clock.assert_not_awaited()


async def test_wait_has_hard_deadline_even_if_widget_click_returns_true(page, browser_runtime, clock):
    page.url = site.ORIGIN + '/tokens'
    browser_runtime.checkbox.return_value = True
    page.submit_button.is_enabled.return_value = False
    assert not await site._wait_for_verification(page, page.submit_button, url=page.url, current=lambda: True, timeout_ms=1200)
    assert browser_runtime.checkbox.await_count == 3
    assert sum(call.args[0] for call in clock.await_args_list) == pytest.approx(1.2)
    page.submit_button.click.assert_not_awaited()


@pytest.mark.parametrize('change', ['consent', 'url', 'closed'])
async def test_wait_exits_immediately_when_target_or_authorization_changes(page, browser_runtime, clock, change):
    page.url = site.ORIGIN + ('/other' if change == 'url' else '/tokens')
    if change == 'closed':
        page.submit_button.is_visible.return_value = False
    with pytest.raises(site.RenewalError):
        await site._wait_for_verification(page, page.submit_button, url=site.ORIGIN + '/tokens',
                                          current=lambda: change != 'consent', timeout_ms=2000)
    browser_runtime.checkbox.assert_not_awaited()
    clock.assert_not_awaited()


async def test_wait_checks_cancellation_again_after_clicking_widget(page, browser_runtime, clock):
    page.url = site.ORIGIN + '/tokens'
    page.submit_button.is_enabled.return_value = False
    allowed = True

    async def revoke(*args):
        nonlocal allowed
        allowed = False
        return True

    browser_runtime.checkbox.side_effect = revoke
    with pytest.raises(site.RenewalError, match='已取消'):
        await site._wait_for_verification(page, page.submit_button, url=page.url,
                                          current=lambda: allowed, timeout_ms=2000)
    browser_runtime.checkbox.assert_awaited_once()
    page.submit_button.click.assert_not_awaited()
