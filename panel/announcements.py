"""Read-only site announcement sources and their polling workflow."""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlsplit

import httpx

from panel import newapi, ninek, sub2api
from panel.service import CheckInService
from panel.store import Account, AccountStore, announcement_source_url as _source_url

TICK_S = 15 * 60
NOTIFICATION_MAX_AGE_DAYS = 7
APIFULI_HOST = 'apifuli.com'


@dataclass(frozen=True)
class Announcement:
	external_id: str
	title: str
	content: str
	published_at: Optional[str] = None


@dataclass(frozen=True)
class FetchResult:
	source_type: str
	status: str
	announcements: tuple[Announcement, ...] = ()
	error: Optional[str] = None
	needs_refresh: bool = False
	try_next_account: bool = False


def _text(value) -> str:
	return value.strip() if isinstance(value, str) else ''


def _is_recent(published_at) -> bool:
	if published_at is None or published_at == '':
		return True
	try:
		timestamp = float(published_at)
	except (TypeError, ValueError):
		try:
			published = datetime.fromisoformat(str(published_at).replace('Z', '+00:00'))
		except ValueError:
			return True
		if published.tzinfo is None:
			published = published.replace(tzinfo=timezone.utc)
		else:
			published = published.astimezone(timezone.utc)
	else:
		if abs(timestamp) >= 1_000_000_000_000:
			timestamp /= 1000
		try:
			published = datetime.fromtimestamp(timestamp, tz=timezone.utc)
		except (OverflowError, OSError):
			return True
	return published >= datetime.now(timezone.utc) - timedelta(days=NOTIFICATION_MAX_AGE_DAYS)


def _external_id(prefix: str, value, *, title: str = '', content: str = '', published_at=None) -> str:
	if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
		return f'{prefix}:id:{value}'
	fingerprint = '\0'.join((title, content, str(published_at or '')))
	digest = hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()
	return f'{prefix}:hash:{digest}'


def _host(base_url: str) -> str:
	return (urlsplit(base_url).hostname or '').lower().rstrip('.')


def _is_apifuli(base_url: str) -> bool:
	host = _host(base_url)
	return host == APIFULI_HOST or host.endswith(f'.{APIFULI_HOST}')


def _response_json(response: httpx.Response) -> Optional[dict]:
	try:
		body = response.json()
	except ValueError:
		return None
	return body if isinstance(body, dict) else None


def _payload(body: dict) -> dict:
	data = body.get('data')
	return data if isinstance(data, dict) else body


def _newapi_announcements(body: dict) -> list[Announcement]:
	data = _payload(body)
	if data.get('announcements_enabled') is False:
		return []
	items = data.get('announcements')
	if not isinstance(items, list):
		return []
	announcements = []
	for item in items:
		if not isinstance(item, dict):
			continue
		content = _text(item.get('content'))
		extra = _text(item.get('extra'))
		if extra:
			content = f'{content}\n\n{extra}' if content else extra
		if not content:
			continue
		title = _text(item.get('title')) or _text(item.get('type')) or '站点公告'
		published_at = item.get('publishDate')
		announcements.append(Announcement(
			external_id=_external_id('newapi', item.get('id'), title=title, content=content, published_at=published_at),
			title=title,
			content=content,
			published_at=str(published_at) if published_at is not None else None,
		))
	return announcements


def _notice_announcement(body: dict) -> Optional[Announcement]:
	if body.get('success') is False:
		return None
	content = body.get('data')
	if not isinstance(content, str):
		return None
	content = content.strip()
	if not content:
		return None
	return Announcement(
		external_id=_external_id('newapi-notice', None, content=content),
		title='站点公告',
		content=content,
	)


async def _fetch_apifuli(account: Account) -> FetchResult:
	async with sub2api._client(account.base_url) as client:
		response = await client.get(f'{sub2api.API}/guestbook', params={'page': 1, 'page_size': 50})
	if response.status_code != 200:
		return FetchResult('apifuli_guestbook', 'error', error=f'留言板读取失败（HTTP {response.status_code}）')
	body = _response_json(response)
	if body is None:
		return FetchResult('apifuli_guestbook', 'error', error='留言板返回了非 JSON 数据')
	if body.get('code') not in (None, 0):
		return FetchResult('apifuli_guestbook', 'error', error=_text(body.get('message')) or '留言板接口返回错误')
	data = body.get('data')
	items = data.get('items') if isinstance(data, dict) else data
	if not isinstance(items, list):
		return FetchResult('apifuli_guestbook', 'error', error='留言板响应缺少留言列表')
	announcements = []
	for item in items:
		if not isinstance(item, dict) or item.get('is_pinned') is not True:
			continue
		content = _text(item.get('content'))
		if not content:
			continue
		created_at = item.get('created_at')
		announcements.append(Announcement(
			external_id=_external_id('guestbook', item.get('id'), content=content, published_at=created_at),
			title='留言板置顶消息',
			content=content,
			published_at=str(created_at) if created_at is not None else None,
		))
	return FetchResult('apifuli_guestbook', 'success', tuple(announcements))


async def _fetch_newapi(account: Account) -> Optional[FetchResult]:
	"""Fetch New API notices, including the standalone public notice endpoint."""
	async with newapi._client(account.base_url) as client:
		response = await client.get('/api/status')
		status_supported = response.status_code == 200
		if response.status_code not in (200, 404):
			return FetchResult('newapi', 'error', error=f'站点状态接口读取失败（HTTP {response.status_code}）')
		announcements = []
		if status_supported:
			body = _response_json(response)
			if body is None:
				return FetchResult('newapi', 'error', error='站点状态接口返回了非 JSON 数据')
			if body.get('success') is False:
				return FetchResult('newapi', 'error', error=_text(body.get('message')) or '站点状态接口返回错误')
			announcements = _newapi_announcements(body)
		notice_supported = False
		try:
			notice_response = await client.get('/api/notice')
			if notice_response.status_code == 200:
				notice_body = _response_json(notice_response)
				if notice_body is not None:
					notice_supported = True
					notice = _notice_announcement(notice_body)
					if notice:
						announcements.append(notice)
		except httpx.HTTPError:
			pass
	if not status_supported and not notice_supported:
		return None
	source_type = 'newapi' if status_supported else 'newapi_notice'
	return FetchResult(source_type, 'success', tuple(announcements))


def _sub2api_announcements(body: dict) -> Optional[list[Announcement]]:
	if body.get('code') not in (None, 0):
		return None
	data = body.get('data')
	items = data.get('items') if isinstance(data, dict) else data
	if not isinstance(items, list):
		return None
	announcements = []
	for item in items:
		if not isinstance(item, dict):
			continue
		content = _text(item.get('content')) or _text(item.get('message')) or _text(item.get('body'))
		title = _text(item.get('title')) or '站点公告'
		if not content:
			continue
		published_at = item.get('created_at')
		announcements.append(Announcement(
			external_id=_external_id('sub2api', item.get('id'), title=title, content=content, published_at=published_at),
			title=title,
			content=content,
			published_at=str(published_at) if published_at is not None else None,
		))
	return announcements


def _dashboard_announcements(source: str, items) -> Optional[list[Announcement]]:
	if not isinstance(items, list):
		return None
	announcements = []
	for item in items:
		if not isinstance(item, dict):
			continue
		content = _text(item.get('content'))
		if not content:
			continue
		title = _text(item.get('title')) or '系统公告'
		published_at = item.get('publishedAt') or item.get('createdAt')
		announcements.append(Announcement(
			external_id=_external_id(source, item.get('id'), title=title, content=content, published_at=published_at),
			title=title,
			content=content,
			published_at=str(published_at) if published_at is not None else None,
		))
	return announcements


async def _fetch_sub2api(account: Account) -> Optional[FetchResult]:
	"""Read the account-scoped Sub2API feed without acknowledging upstream items."""
	async with sub2api._client(account.base_url, account.access_token) as client:
		response = await client.get(f'{sub2api.API}/announcements', follow_redirects=False)
	if response.status_code == 401:
		can_refresh = _response_json(response) is not None and response.headers.get('cf-mitigated') != 'challenge'
		return FetchResult(
			'sub2api', 'error', error='公告接口需要有效的站点访问令牌，请刷新余额或重新登录（HTTP 401）',
			needs_refresh=can_refresh,
		)
	if response.status_code == 403:
		return FetchResult('sub2api', 'error', error='站点拒绝访问公告，请在官网确认登录状态和权限（HTTP 403）')
	if response.status_code == 404:
		return None
	if response.status_code != 200:
		return FetchResult('sub2api', 'error', error=f'公告接口读取失败（HTTP {response.status_code}）')
	body = _response_json(response)
	if body is None:
		return FetchResult('sub2api', 'error', error='公告接口返回了非 JSON 数据')
	announcements = _sub2api_announcements(body)
	if announcements is None:
		error = _text(body.get('message')) or '公告接口响应格式不受支持'
		return FetchResult('sub2api', 'error', error=error)
	return FetchResult('sub2api', 'success', tuple(announcements))


async def _fetch_oneimg(account: Account) -> FetchResult:
	from panel import oneimg

	if not account.access_token or not account.api_user:
		return FetchResult('oneimg', 'error', error='缺少 OneImg 登录令牌或用户 ID，请刷新余额或重新登录')
	async with sub2api._client(account.base_url, account.access_token) as client:
		response = await client.get(
			oneimg.ANNOUNCEMENTS_PATH,
			params={'userId': account.api_user},
			follow_redirects=False,
		)
	if response.status_code == 401:
		return FetchResult(
			'oneimg', 'error', error='OneImg 登录令牌已过期，请刷新余额或重新登录（HTTP 401）',
			try_next_account=True,
		)
	if response.status_code == 403:
		return FetchResult('oneimg', 'error', error='OneImg 拒绝访问公告，请确认登录账号和权限（HTTP 403）')
	if response.status_code == 404:
		return FetchResult('oneimg', 'unsupported', error='OneImg 公告接口返回 HTTP 404')
	if response.status_code != 200:
		return FetchResult('oneimg', 'error', error=f'OneImg 公告读取失败（HTTP {response.status_code}）')
	body = _response_json(response)
	if body is None:
		return FetchResult('oneimg', 'error', error='OneImg 公告接口返回了非 JSON 数据')
	if body.get('success') is False or body.get('code') not in (None, 0):
		return FetchResult('oneimg', 'error', error='OneImg 公告接口响应格式不受支持')
	announcements = _dashboard_announcements('oneimg', body.get('data'))
	if announcements is None:
		return FetchResult('oneimg', 'error', error='OneImg 公告接口响应格式不受支持')
	# The snapshot is ordered by newest local row ID, so insert this newest-first feed in reverse.
	return FetchResult('oneimg', 'success', tuple(reversed(announcements)))


async def _fetch_ninek(account: Account) -> FetchResult:
	# Reuse the dashboard login, without signing in or sending the model key during polling.
	if not account.access_token:
		return FetchResult('ninek', 'error', error='缺少 NineK 登录令牌，请刷新余额或重新登录')
	async with sub2api._client(ninek.ORIGIN, account.access_token.strip()) as client:
		response = await client.get(ninek.ANNOUNCEMENTS_PATH, follow_redirects=False)
	body = _response_json(response) or {}
	if response.status_code == 401 or body.get('code') == 401:
		return FetchResult('ninek', 'error', error='NineK 登录已失效，请刷新余额或重新登录', try_next_account=True)
	if response.status_code == 403 or body.get('code') == 403:
		return FetchResult('ninek', 'error', error='NineK 拒绝读取公告，请检查登录状态和账号权限')
	if not response.is_success or body.get('code') != 200 or body.get('success') is False:
		return FetchResult('ninek', 'error', error=f'NineK 公告读取失败（HTTP {response.status_code}）')
	items = _dashboard_announcements('ninek', body.get('data'))
	if items is None:
		return FetchResult('ninek', 'error', error='NineK 公告响应格式异常')
	return FetchResult('ninek', 'success', tuple(reversed(items)))


def _group_accounts(accounts: list[Account]) -> list[list[Account]]:
	groups: dict[str, list[Account]] = {}
	for account in accounts:
		if account.base_url:
			groups.setdefault(_source_url(account.base_url), []).append(account)
	return list(groups.values())


class AnnouncementMonitor:
	"""Collect one set of announcements and one polling result per site."""

	def __init__(self, store: AccountStore, service: Optional[CheckInService] = None):
		self.store = store
		self.service = service if service is not None else CheckInService(store)
		self._lock = asyncio.Lock()

	def _record_result(self, accounts: list[Account], fetched: FetchResult) -> dict:
		base_url = _source_url(accounts[0].base_url)
		polled_ids = {account.id for account in accounts}
		if fetched.status == 'success':
			items = [
				{**item.__dict__, 'notify': _is_recent(item.published_at)}
				for item in fetched.announcements
			]
			new_count = self.store.save_announcement_scan(
				base_url, base_url, fetched.source_type, items, polled_ids=polled_ids,
			)
			return {'checked': int(new_count is not None), 'new': new_count or 0, 'failed': 0, 'unsupported': 0}
		saved = self.store.record_announcement_source(
			base_url, base_url, fetched.source_type, fetched.status, fetched.error, polled_ids=polled_ids,
		)
		return {
			'checked': int(saved),
			'new': 0,
			'failed': int(saved and fetched.status == 'error'),
			'unsupported': int(saved and fetched.status == 'unsupported'),
		}

	async def _read_sub2api_account(self, account: Account, semaphore: asyncio.Semaphore) -> Optional[FetchResult]:
		try:
			async with semaphore:
				return await _fetch_sub2api(account)
		except Exception as exc:
			return FetchResult('sub2api', 'error', error=newapi.why(exc))

	async def _renew_and_read(self, account: Account, semaphore: asyncio.Semaphore) -> FetchResult:
		try:
			async with semaphore:
				check = await self.service.refresh_sub2api_credentials(account)
				if not check.ok:
					return FetchResult('sub2api', 'error', error=check.reason or '登录续期失败，请刷新余额或重新登录')
				latest = self.store.get(account.id)
				if latest is None or latest.base_url != account.base_url:
					return FetchResult('sub2api', 'error', error='账号或站点已变更，请重新检查公告')
				fetched = await _fetch_sub2api(latest)
		except httpx.HTTPError:
			return FetchResult('sub2api', 'error', error='登录续期或公告连接失败，请稍后重试')
		except ValueError:
			return FetchResult('sub2api', 'error', error='站点返回的登录凭据无效，请重新登录')
		except Exception as exc:
			return FetchResult('sub2api', 'error', error=f'登录续期或公告读取失败（{type(exc).__name__}）')
		if fetched is None:
			return FetchResult('sub2api', 'unsupported')
		if fetched.needs_refresh:
			return FetchResult('sub2api', 'error', error='续期后访问令牌仍被站点拒绝，请重新登录')
		return fetched

	async def _check_group(self, accounts: list[Account], semaphore: asyncio.Semaphore) -> dict:
		account = accounts[0]
		base_url = _source_url(account.base_url)
		if _is_apifuli(account.base_url):
			try:
				async with semaphore:
					fetched = await _fetch_apifuli(account)
			except Exception as exc:
				fetched = FetchResult('apifuli_guestbook', 'error', error=newapi.why(exc))
			return self._record_result(accounts, fetched)

		is_ninek = ninek.matches_site(base_url)
		if is_ninek or _host(base_url) == 'oneimg.cc':
			source = 'ninek' if is_ninek else 'oneimg'
			fetch = _fetch_ninek if is_ninek else _fetch_oneimg
			candidates = [item for item in accounts if item.access_token and (is_ninek or item.api_user)] or accounts[:1]
			fetched = None
			for candidate in candidates:
				try:
					async with semaphore:
						fetched = await fetch(candidate)
				except httpx.HTTPError:
					fetched = FetchResult(source, 'error', error='无法连接站点，请检查代理或稍后重试')
					break
				except Exception as exc:
					fetched = FetchResult(source, 'error', error='NineK 公告读取异常' if is_ninek else newapi.why(exc))
					break
				if not fetched.try_next_account:
					break
			return self._record_result(accounts, fetched)

		try:
			async with semaphore:
				public_feed = await _fetch_newapi(account)
		except Exception as exc:
			public_feed = FetchResult('newapi', 'error', error=newapi.why(exc))
		if public_feed is not None and public_feed.status == 'success':
			return self._record_result(accounts, public_feed)

		# A feed can target a subset of accounts. Combine successful responses using
		# the site-issued ID so a shared announcement is counted only once.
		candidates = [item for item in accounts if item.access_token or item.session] or accounts[:1]
		results = await asyncio.gather(*(self._read_sub2api_account(item, semaphore) for item in candidates))
		feeds = [result for result in results if result is not None and result.status == 'success']
		if feeds:
			unique_items = {item.external_id: item for feed in feeds for item in feed.announcements}
			return self._record_result(accounts, FetchResult('sub2api', 'success', tuple(unique_items.values())))

		# Only renew a stored session when every account failed to read the site feed.
		# Stop at the first successful retry to avoid needless refresh-token rotation.
		renewal_error = None
		for candidate, result in zip(candidates, results):
			if result is None or not result.needs_refresh or not candidate.session:
				continue
			renewed = await self._renew_and_read(candidate, semaphore)
			if renewed.status == 'success':
				return self._record_result(accounts, renewed)
			renewal_error = renewed

		failed = next((result for result in results if result is not None), public_feed)
		return self._record_result(accounts, renewal_error or failed or FetchResult('unknown', 'unsupported'))

	async def check_once(self) -> dict:
		async with self._lock:
			groups = _group_accounts(self.store.list())
			semaphore = asyncio.Semaphore(4)
			group_results = await asyncio.gather(*(self._check_group(group, semaphore) for group in groups))
			return {
				key: sum(item[key] for item in group_results)
				for key in ('checked', 'new', 'failed', 'unsupported')
			}


async def loop(monitor: AnnouncementMonitor, interval_s: int = TICK_S) -> None:
	while True:
		try:
			result = await monitor.check_once()
			if result['new']:
				print(f"[ANNOUNCEMENTS] 发现 {result['new']} 条新站点公告")
		except Exception as exc:
			print(f'[ANNOUNCEMENTS] 轮询失败：{type(exc).__name__}: {exc}')
		await asyncio.sleep(interval_s)
