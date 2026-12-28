"""Use 12ZX's own renewal dialogs. Only the site can enable the submit button."""
from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Callable, Optional

from panel import browser_login, newapi
from panel.store import Account
from panel.vendor.utils.browser import launch_login_context, load_browser_login_settings

ORIGIN = 'https://api.12zx.net'
TOKEN_BUTTON = re.compile(r'^(?:续期\s*24\s*小时|Renew for 24 hours)$')
QUOTA_BUTTON = re.compile(r'^(?:公益余额续期\s*24\s*小时|Renew public balance for 24 hours)$')
ALSO_QUOTA = re.compile(r'^(?:同时续期当前公益余额\s*24\s*小时|Renew the current public balance for 24 hours too)$')
VERIFY_WAIT_MS = 45_000
INTERACTIVE_WAIT_MS = 180_000
VERIFY_ATTEMPTS = 2
VERIFY_POLL_S = 0.5


async def _handle_announcement(page) -> None:
	# The site shows its announcement panel on a first visit. Use the
	# temporary close action only, never the "dismiss today" preference.
	notice = page.locator('div.fixed').filter(
		has=page.get_by_role('button', name=re.compile(r'^(?:全站公告|Site Notice)$')),
	).filter(has=page.get_by_role('button', name=re.compile(r'^(?:今日关闭|Dismiss today)$')))
	close = notice.get_by_role('button', name=re.compile(r'^(?:关闭公告|Close)$'))
	await page.add_locator_handler(close, lambda: close.click())


class RenewalError(Exception):
	"""Only local, display-safe messages may be raised here."""


class NeedsVerification(RenewalError):
	pass


@asynccontextmanager
async def open_page(account: Account, *, interactive: bool):
	"""Start with an isolated, temporary 12ZX dashboard login for this account."""
	if not newapi.is_12zx_origin(account.base_url) or not account.api_user or not account.access_token:
		raise RenewalError('请在面板重新登录 12ZX，确认已保存用户 ID 和管理访问令牌')
	# Reuse the same browser and account isolation as existing check-in
	# challenge flows. No persistent credentials or shared browser profile.
	settings = replace(load_browser_login_settings(
		f'account-{account.id}', 'twelvezx-renewal', persist_profile=False,
	), headless=not interactive)
	try:
		context = await launch_login_context(settings, use_proxy=True)
	except Exception:
		raise RenewalError('无法启动续期浏览器，请检查面板浏览器依赖和网络配置') from None
	try:
		# The official 12ZX frontend reads this key. Scope it to the exact
		# origin, including on a site-initiated reload during login restoration.
		await context.add_init_script(
			"if (location.origin === " + json.dumps(ORIGIN) + ") {"
			"localStorage.setItem('access_token', " + json.dumps(account.access_token) + ");}"
		)
		if account.session:
			await context.add_cookies([{
				'name': 'session', 'value': account.session, 'url': ORIGIN,
				'secure': True, 'httpOnly': True, 'sameSite': 'Lax',
			}])
		page = await context.new_page()
		page.set_default_timeout(12_000)
		await _handle_announcement(page)
		yield page
	finally:
		await context.close()


async def _open_dialog(page, account: Account, token: Optional[dict], balance: bool):
	url = ORIGIN + ('/tokens' if token else '/dashboard')
	async with page.expect_response(lambda r: r.url == ORIGIN + '/api/user/self', timeout=25_000) as identity:
		await page.goto(url, wait_until='domcontentloaded', timeout=25_000)
	response = await identity.value
	body = await response.json() if response.ok else {}
	user = body.get('data') if isinstance(body, dict) and body.get('success') is True else None
	if page.url != url or not isinstance(user, dict) or str(user.get('id')) != str(account.api_user):
		raise RenewalError('官网账号不匹配或登录已失效，请重新登录该账号')

	# 12ZX sometimes reloads the document after restoring the login on
	# first visit. Let that navigation finish before opening the modal.
	await page.wait_for_load_state('networkidle', timeout=12_000)
	if page.url != url:
		raise RenewalError('官网页面已跳转，已停止自动提交')
	if token:
		card = page.locator('footer').filter(has=page.get_by_text(f"#{token['id']}", exact=True))
		await card.get_by_role('button', name=TOKEN_BUTTON).click()
		dialog = page.locator('section[role="dialog"][aria-labelledby="token-renew-title"]')
		description = await dialog.locator('#token-renew-description').inner_text()
		if not _matches_description(description, token['name']):
			raise RenewalError('无法核实官网令牌，请到官网确认')
		if balance:
			await dialog.get_by_role('checkbox', name=ALSO_QUOTA).check()
		return dialog, TOKEN_BUTTON
	await page.get_by_role('button', name=QUOTA_BUTTON).click()
	return page.locator('section[role="dialog"][aria-labelledby="public-quota-renew-title"]'), QUOTA_BUTTON


def _matches_description(description: str, name: str) -> bool:
	return f'「{name}」' in description or f'“{name}”' in description


async def _wait_for_verification(page, button, *, url: str, current: Callable[[], bool],
								 timeout_ms: int) -> bool:
	"""Use the common checkbox helper, retaining the site's action and callbacks."""
	deadline = time.monotonic() + timeout_ms / 1000
	while time.monotonic() < deadline:
		if page.url != url or not current():
			raise RenewalError('账号、页面或续期设置已变化，已取消操作')
		if not await button.is_visible():
			raise RenewalError('官网续期窗口已关闭，请刷新核对有效期')
		if await button.is_enabled():
			return True
		await browser_login._click_turnstile(page)
		await asyncio.sleep(min(VERIFY_POLL_S, max(0, deadline - time.monotonic())))
	return False


async def submit(page, account: Account, token: Optional[dict], balance: bool, *,
				 interactive: bool, current: Callable[[], bool]) -> None:
	"""Complete the official verification before one submission, with bounded recovery."""
	url = ORIGIN + ('/tokens' if token else '/dashboard')
	for attempt in range(1 if interactive else VERIFY_ATTEMPTS):
		if not current():
			raise RenewalError('账号或续期设置已变化，已取消操作')
		try:
			dialog, label = await _open_dialog(page, account, token, balance)
			button = dialog.get_by_role('button', name=label)
			await button.wait_for(state='visible')
			ready = await _wait_for_verification(
				page, button, url=url, current=current,
				timeout_ms=INTERACTIVE_WAIT_MS if interactive else VERIFY_WAIT_MS,
			)
		except RenewalError:
			raise
		except Exception as exc:
			print(f'[12ZX] open renewal dialog failed ({type(exc).__name__})')
			raise RenewalError('未能打开官网续期弹窗，请检查网络和登录状态后重试') from None
		if ready:
			break
		if attempt + 1 < VERIFY_ATTEMPTS and not interactive:
			print('[12ZX] verification not completed, reopening official dialog once')
	else:
		raise NeedsVerification('自动验证未通过，请使用「去官网续期」完成验证并提交，再刷新有效期') from None

	if token:
		description = await dialog.locator('#token-renew-description').inner_text()
		if not _matches_description(description, token['name']):
			raise RenewalError('官网令牌已变更，已停止自动提交')
		if await dialog.locator('input[type="checkbox"]').is_checked() != balance:
			raise RenewalError('余额选项已改变，已停止自动提交')
		path = f"/api/token/{token['id']}/renew"
	else:
		path = '/api/user/self/public-quota/renew'
	if page.url != ORIGIN + ('/tokens' if token else '/dashboard') or not current():
		raise RenewalError('账号、页面或续期设置已变化，已取消操作')
	async with page.expect_response(
		lambda r: r.url == ORIGIN + path and r.request.method == 'POST', timeout=25_000,
	) as receipt:
		await button.click(timeout=3_000)
	response = await receipt.value
	body = await response.json() if response.ok else {}
	if not isinstance(body, dict) or body.get('success') is not True:
		raise RenewalError('官网未确认续期成功，请刷新核对有效期')
