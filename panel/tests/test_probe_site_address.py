import httpx
import pytest

from panel import newapi, oneimg, sub2api, vyce
from panel import sub2api_custom_claim as custom_claim


@pytest.fixture
def wire(monkeypatch):
	async def unknown_backend(base_url):
		return False

	monkeypatch.setattr(vyce, 'looks_like_vyce', unknown_backend)
	monkeypatch.setattr(sub2api, 'looks_like_sub2api', unknown_backend)
	monkeypatch.setattr(oneimg, 'matches_site', lambda _: False)

	def install(handler):
		monkeypatch.setattr(newapi, '_client', lambda base_url: httpx.AsyncClient(
			base_url=base_url, transport=httpx.MockTransport(handler),
		))

	return install


async def test_oneimg_is_identified_from_public_settings_and_checkin_status(wire, monkeypatch):
	monkeypatch.setattr(oneimg, 'matches_site', lambda _: True)
	requests = []

	def handler(request):
		requests.append(request)
		assert request.method == 'GET'
		assert 'Authorization' not in request.headers
		if request.url.path == '/api/status':
			return httpx.Response(404, html='<html>not New API</html>')
		if request.url.path == '/api/backend/api/settings/public':
			return httpx.Response(200, json={'data': {'siteName': 'OneImg', 'checkinEnabled': True}})
		if request.url.path == '/api/backend/api/checkins/status':
			return httpx.Response(401, json={'message': '请先登录'})
		pytest.fail(f'Unexpected route {request.url.path}')

	wire(handler)
	site = await newapi.probe('https://example.test')
	assert site.backend == 'oneimg'
	assert site.mechanism == 'endpoint'
	assert site.checkin_path == '/api/backend/api/checkins'
	assert site.status_path == '/api/backend/api/checkins/status'
	assert site.checkin_enabled is True
	assert [request.url.path for request in requests] == [
		'/api/status', '/api/backend/api/settings/public', '/api/backend/api/checkins/status',
	]


async def test_public_probe_retries_once_after_a_connection_timeout(wire):
	requests = []

	def handler(request):
		requests.append(request)
		if request.url.path == '/api/status' and sum(r.url.path == '/api/status' for r in requests) == 1:
			raise httpx.ConnectTimeout('connect timeout', request=request)
		if request.url.path == '/api/status':
			return httpx.Response(200, json={'data': {'quota_per_unit': 42}})
		return httpx.Response(404)

	wire(handler)
	site = await newapi.probe(ORIGIN)
	assert site.quota_per_unit == 42
	assert [request.url.path for request in requests].count('/api/status') == 2


async def test_probe_retries_transient_timeouts_with_backoff(wire, monkeypatch):
	requests = []
	delays = []

	def handler(request):
		requests.append(request)
		if request.url.path == '/api/status' and len(requests) <= 3:
			raise httpx.ConnectTimeout('connect timeout', request=request)
		if request.url.path == '/api/status':
			return httpx.Response(200, json={'data': {'quota_per_unit': 42}})
		return httpx.Response(404)

	async def record_delay(seconds):
		delays.append(seconds)

	monkeypatch.setattr(newapi.asyncio, 'sleep', record_delay)
	wire(handler)
	site = await newapi.probe(ORIGIN)

	assert site.quota_per_unit == 42
	assert [request.url.path for request in requests].count('/api/status') == 4
	assert delays == [0.5, 1.0, 2.0]


ORIGIN = 'https://example.test'
STANDARD = '/api/v1/check-in/status'
CALENDAR = '/api/checkin/status'
DASHBOARD = '/api/v1/user/checkin'
REDEEM_CHECKIN = '/api/v1/redeem/checkin'


def sub2api_routes(wire, *responses, menu=(), api_status=None, origin=ORIGIN, github_oauth_enabled=None):
	public = {
		'site_name': 'Example', 'registration_enabled': False, 'turnstile_enabled': True,
		'custom_menu_items': [{
			'id': 'perks' if url.rstrip('/').endswith('/perks') else 'claim' if url.rstrip('/').endswith('/claim') else 'custom',
			'url': url,
		} for url in menu],
	}
	if github_oauth_enabled is not None:
		public['github_oauth_enabled'] = github_oauth_enabled
	routes = iter([
		('/api/status', api_status if api_status is not None else httpx.Response(404, json={})),
		('/api/v1/settings/public', httpx.Response(200, json={'code': 0, 'data': public})),
		*responses,
	])

	def handler(request):
		path, response = next(routes)
		assert str(request.url).split('?', 1)[0] == origin + path
		assert request.method == 'GET'
		assert 'Authorization' not in request.headers
		assert 'Cookie' not in request.headers
		if path == REDEEM_CHECKIN:
			month = request.url.params['month']
			assert len(month) == 7 and month[4] == '-' and month[:4].isdigit() and month[5:].isdigit()
			assert request.url.params['page'] == '1'
			assert request.url.params['page_size'] == '20'
		return response

	wire(handler)
	return routes


async def test_jarvis_perks_route_is_detected_from_its_advertised_menu(wire):
	origin = 'https://jarvisai.to'
	path = '/perks/api/status'
	routes = sub2api_routes(
		wire,
		(path, httpx.Response(401, json={'error': '请先登录'})),
		menu=[origin + '/perks/'],
		origin=origin,
	)
	site = await newapi.probe(origin)
	assert (site.backend, site.status_path, site.checkin_path) == (
		'sub2api_jarvis', '/perks/api/status', '/perks/api/checkin',
	)
	assert site.mechanism == 'endpoint'
	assert not list(routes)


@pytest.mark.parametrize('origin,path', [
	('https://free.hiyo.top', '/api/v1/checkin'),
	('https://free.hiyo.top:9443', DASHBOARD),
	('https://free.hiyo.top.example.test', DASHBOARD),
])
async def test_hiyo_dashboard_only_uses_its_own_checkin_route(wire, origin, path):
	routes = sub2api_routes(
		wire, (STANDARD, httpx.Response(404)), (REDEEM_CHECKIN, httpx.Response(404)),
		(path, httpx.Response(401, json={'code': 'UNAUTHORIZED'})), origin=origin,
	)
	site = await newapi.probe(origin + '/')
	assert (site.backend, site.status_path, site.checkin_path) == ('sub2api_dashboard', path, path)
	assert site.mechanism == 'endpoint'
	assert not list(routes)


@pytest.mark.parametrize(('origin', 'github_enabled', 'expected_methods'), [
	('https://free.hiyo.top', True, ('password', 'github')),
	('https://free.hiyo.top', False, ('password',)),
	('https://free.hiyo.top:9443', True, ('password',)),
	('https://free.hiyo.top.example.test', True, ('password',)),
])
async def test_hiyo_github_login_is_reported_only_for_exact_official_root(
	wire, origin, github_enabled, expected_methods,
):
	path = '/api/v1/checkin' if origin == 'https://free.hiyo.top' else DASHBOARD
	routes = sub2api_routes(
		wire, (STANDARD, httpx.Response(404)), (REDEEM_CHECKIN, httpx.Response(404)),
		(path, httpx.Response(401, json={'code': 'UNAUTHORIZED'})),
		origin=origin, github_oauth_enabled=github_enabled,
	)

	site = await newapi.probe(origin)

	assert site.backend == 'sub2api_dashboard'
	assert site.login_methods == expected_methods
	assert not list(routes)


@pytest.mark.parametrize('origin,menu', [
	('https://sub.omniai.cc', 'https://sub.omniai.cc/checkin/'),
	(ORIGIN, '/checkin'),
])
async def test_calendar_advertised_on_any_site(wire, origin, menu):
	routes = sub2api_routes(wire, (STANDARD, httpx.Response(404)), (CALENDAR, httpx.Response(401, json={'code': 401})),
	                        menu=[menu], origin=origin)
	site = await newapi.probe(origin + '/')
	assert (site.backend, site.checkin_path, site.status_path) == ('sub2api_calendar', '/api/checkin', CALENDAR)
	assert site.mechanism == 'endpoint'
	assert not list(routes)


@pytest.mark.parametrize('api_status', [
	httpx.Response(404, text='Not Found'), httpx.Response(404, json={'error': 'Not Found'}),
	httpx.Response(200, html='<html></html>'), httpx.Response(200, json={'code': 404, 'message': 'unknown'}),
])
async def test_dashboard_detected_from_public_settings(wire, api_status):
	routes = sub2api_routes(wire, (STANDARD, httpx.Response(404)), (REDEEM_CHECKIN, httpx.Response(404)), (DASHBOARD, httpx.Response(
		401, json={'code': 'UNAUTHORIZED', 'message': 'Connexion requise'},
	)), api_status=api_status, menu=['https://other.test/checkin/'])
	site = await newapi.probe(ORIGIN)
	assert (site.backend, site.checkin_path, site.status_path) == ('sub2api_dashboard', DASHBOARD, DASHBOARD)
	assert not list(routes)


async def test_redeem_checkin_route_detected_from_unauthenticated_json(wire):
	requests = []

	def handler(request):
		requests.append(request)
		assert 'Authorization' not in request.headers
		if request.url.path == '/api/status':
			return httpx.Response(404, json={})
		if request.url.path == '/api/v1/settings/public':
			return httpx.Response(200, json={'code': 0, 'data': {
				'site_name': 'Example', 'registration_enabled': False,
				'turnstile_enabled': True, 'custom_menu_items': [],
			}})
		if request.url.path == STANDARD:
			return httpx.Response(404)
		if request.url.path == REDEEM_CHECKIN:
			month = request.url.params['month']
			assert len(month) == 7 and month[4] == '-' and month[:4].isdigit() and month[5:].isdigit()
			assert request.url.params['page'] == '1'
			assert request.url.params['page_size'] == '20'
			return httpx.Response(401, json={'code': 'UNAUTHORIZED', 'message': 'Authorization header is required'})
		pytest.fail(f'Unexpected route {request.url.path}')

	wire(handler)
	site = await newapi.probe(ORIGIN)
	assert (site.backend, site.status_path, site.checkin_path) == (
		'sub2api_redeem_checkin', REDEEM_CHECKIN, REDEEM_CHECKIN,
	)
	assert site.mechanism == 'endpoint'
	assert [request.url.path for request in requests] == [
		'/api/status', '/api/v1/settings/public', STANDARD, REDEEM_CHECKIN,
	]


async def test_standard_has_priority_even_if_site_lists_calendar(wire):
	routes = sub2api_routes(wire, (STANDARD, httpx.Response(401, json={'message': 'Login required'})), menu=['/checkin/'])
	site = await newapi.probe(ORIGIN)
	assert (site.backend, site.status_path) == ('sub2api', STANDARD)
	assert not list(routes)


async def test_custom_claim_page_is_detected_from_the_public_menu(wire):
	public = {
		'site_name': 'OpenMinds',
		'registration_enabled': False,
		'turnstile_enabled': False,
		'custom_menu_items': [{'id': 'claim', 'url': 'https://example.test/claim/'}],
	}
	routes = [
		('/api/status', httpx.Response(404)),
		('/api/v1/settings/public', httpx.Response(200, json={'code': 0, 'data': public})),
		('/api/v1/check-in/status', httpx.Response(404)),
		('/claim/api/status', httpx.Response(401, json={'error': '需要登录'})),
	]

	def handler(request):
		path, response = routes.pop(0)
		assert request.method == 'GET'
		assert request.url.path == path
		assert 'Authorization' not in request.headers
		return response

	wire(handler)
	site = await newapi.probe(ORIGIN)
	assert site.backend == 'sub2api_custom_claim'
	assert site.status_path == '/claim/api/status'
	assert site.checkin_path == '/claim/api/daily'
	assert not routes
def test_custom_claim_paths_require_the_advertised_same_origin_page():
	public = {'custom_menu_items': [{'id': 'claim', 'url': 'https://openminds.one/claim/'}]}
	assert custom_claim.paths_from_public_menu('https://openminds.one', public) == (
		'/claim/api/status', '/claim/api/daily',
	)
	assert custom_claim.paths_from_public_menu('https://other.test', public) is None
	assert custom_claim.paths_from_public_menu('https://openminds.one', {
		'custom_menu_items': [{'id': 'other', 'url': 'https://openminds.one/claim/'}],
	}) is None


@pytest.mark.parametrize('calendar', [httpx.Response(404), httpx.Response(401, json={'code': '401'})])
async def test_missing_or_unrecognized_calendar_can_use_dashboard(wire, calendar):
	routes = sub2api_routes(wire, (STANDARD, httpx.Response(404)), (CALENDAR, calendar),
	                        (REDEEM_CHECKIN, httpx.Response(404)),
	                        (DASHBOARD, httpx.Response(401, json={'code': 'UNAUTHORIZED'})), menu=['/checkin/'])
	assert (await newapi.probe(ORIGIN)).backend == 'sub2api_dashboard'
	assert not list(routes)


@pytest.mark.parametrize('dashboard', [
	httpx.Response(404), httpx.Response(200, html='<html>Sign in</html>'),
	httpx.Response(401, json={'code': 'OTHER', 'message': 'Unauthorized'}),
])
async def test_missing_or_unrecognized_route_is_unavailable(wire, dashboard):
	routes = sub2api_routes(wire, (STANDARD, httpx.Response(404)),
	                        (REDEEM_CHECKIN, httpx.Response(404)), (DASHBOARD, dashboard))
	site = await newapi.probe(ORIGIN)
	assert (site.backend, site.mechanism, site.checkin_path, site.status_path) == ('sub2api_unavailable', 'unavailable', None, None)
	assert not list(routes)


@pytest.mark.parametrize('failing_path', [STANDARD, DASHBOARD])
async def test_transient_failure_is_reported(wire, failing_path):
	responses = [] if failing_path == STANDARD else [(STANDARD, httpx.Response(404))]
	if failing_path == DASHBOARD:
		responses.append((REDEEM_CHECKIN, httpx.Response(404)))
	routes = sub2api_routes(wire, *responses, (failing_path, httpx.Response(503)))
	with pytest.raises(RuntimeError, match='Sub2API.*503'):
		await newapi.probe(ORIGIN)
	assert not list(routes)


async def test_dashboard_suggests_root_on_unrecognized_html(wire):
	def handler(request):
		assert request.url.path.startswith('/dashboard/')
		return httpx.Response(200, html='<html></html>')

	wire(handler)
	with pytest.raises(RuntimeError, match=r'请将网站地址填为 https://example.test:9443/'):
		await newapi.probe('https://example.test:9443/dashboard/')


async def test_dashboard_preserves_working_api_mount(wire):
	def handler(request):
		assert request.url.path.startswith('/dashboard/')
		if request.url.path == '/dashboard/api/status':
			return httpx.Response(200, json={'data': {'quota_per_unit': 42}})
		return httpx.Response(404)

	wire(handler)
	site = await newapi.probe('https://example.test/dashboard')
	assert site.base_url == 'https://example.test/dashboard'
	assert site.quota_per_unit == 42
