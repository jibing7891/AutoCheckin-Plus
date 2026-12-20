import httpx
import pytest

from panel import luna_lasso


ORIGIN = 'https://freeapi.site'
STATUS_PATH = '/api/v1/user/community-games/lasso'


def state(**changes):
	data = {
		'remaining': 3,
		'used': 0,
		'daily_limit': 3,
		'success_probability': 30,
		'reward': 200,
		'duration_seconds': 5,
		'required_taps': 20,
	}
	data.update(changes)
	return data


def response(data, *, code=0, status=200, headers=None):
	return httpx.Response(status, json={'code': code, 'message': 'success', 'data': data}, headers=headers)


def test_normalizes_current_lasso_status():
	assert luna_lasso.normalize_status(state()) == {
		'remaining': 3,
		'used': 0,
		'daily_limit': 3,
		'success_probability': 30,
		'reward': 200,
		'duration_seconds': 5,
		'required_taps': 20,
	}


@pytest.mark.parametrize(
	'changes',
	[
		{'remaining': -1},
		{'remaining': 1.5},
		{'used': -1},
		{'success_probability': 101},
		{'duration_seconds': 31},
		{'required_taps': 0},
	],
)
def test_rejects_invalid_lasso_status(changes):
	with pytest.raises(ValueError):
		luna_lasso.normalize_status(state(**changes))


async def test_uses_the_observed_status_start_rope_and_finish_routes():
	requests = []

	def handler(request):
		requests.append(request)
		assert request.url.host == 'freeapi.site'
		assert request.headers['authorization'] == 'Bearer user-token'
		if request.method == 'GET':
			return response(state())
		if request.url.path == f'{STATUS_PATH}/start':
			return response({'id': 'attempt-1'})
		if request.url.path == f'{STATUS_PATH}/rope':
			return response({'roped': True})
		assert request.url.path == f'{STATUS_PATH}/finish'
		return response({'success': True, 'reward': 200, 'balance': 4200, 'taps': 20})

	async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(handler)) as client:
		status = await luna_lasso.read_status(client, 'user-token')
		attempt = await luna_lasso.start(client, 'user-token')
		roped = await luna_lasso.rope(client, 'user-token', attempt['id'])
		result = await luna_lasso.finish(client, 'user-token', attempt['id'], status['required_taps'])

	assert status['remaining'] == 3
	assert attempt == {'id': 'attempt-1'}
	assert roped is True
	assert result == {'success': True, 'reward': 200, 'balance': 4200, 'taps': 20}
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', STATUS_PATH),
		('POST', f'{STATUS_PATH}/start'),
		('POST', f'{STATUS_PATH}/rope'),
		('POST', f'{STATUS_PATH}/finish'),
	]
	assert requests[0].url.params['timezone'] == 'Asia/Shanghai'
	assert requests[2].read() == b'{"attempt_id":"attempt-1"}'
	assert requests[3].read() == b'{"attempt_id":"attempt-1","taps":20}'


@pytest.mark.parametrize('action', [luna_lasso.read_status, luna_lasso.start])
async def test_rejects_non_luna_origins_without_sending_a_request(action):
	requests = []
	transport = httpx.MockTransport(lambda request: requests.append(request))
	async with httpx.AsyncClient(base_url='https://other.example', transport=transport) as client:
		with pytest.raises(ValueError, match='仅适用于露娜官网'):
			await action(client, 'token')
	assert requests == []


async def test_unauthorized_is_identified_for_token_refresh():
	transport = httpx.MockTransport(lambda request: httpx.Response(401))
	async with httpx.AsyncClient(base_url=ORIGIN, transport=transport) as client:
		with pytest.raises(luna_lasso.LunaLassoUnauthorized):
			await luna_lasso.read_status(client, 'expired-token')
