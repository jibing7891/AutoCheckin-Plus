from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from panel import luna_pot


ORIGIN = 'https://freeapi.site'
PATH = '/api/v1/user/community-games/pot'


def pot(**changes):
	data = {
		'status': 'open',
		'draw_at': '2026-12-06T12:00:00+08:00',
		'my_entry_count': 0,
		'total_amount': 117000,
		'participant_count': 42,
		'my_win_probability': 2.38,
	}
	data.update(changes)
	return data


def response(data, *, code=0, status=200):
	return httpx.Response(status, json={'code': code, 'message': 'success', 'data': data})


def test_normalizes_open_pool_and_uses_shanghai_drawing_day():
	result = luna_pot.normalize_pot(pot())

	assert result['day'] == '2026-12-06'
	assert result['draw_at'] == datetime(2026, 12, 6, 12, tzinfo=ZoneInfo('Asia/Shanghai'))
	assert result['status'] == 'open'
	assert result['my_entry_count'] == 0
	assert result['participation'] == 'not_joined'
	assert result['result'] == 'open'
	assert result['prize'] is None


def test_normalizes_winning_and_losing_draw_results():
	win = luna_pot.normalize_pot(pot(status='drawn', my_entry_count=1, i_won=True))
	loss = luna_pot.normalize_pot(pot(status='drawn', my_entry_count=1, i_won=False))

	assert (win['participation'], win['result'], win['prize']) == ('joined', 'won', 117000)
	assert (loss['participation'], loss['result'], loss['prize']) == ('joined', 'lost', None)


def test_a_drawn_round_without_entry_is_not_a_loss():
	result = luna_pot.normalize_pot(pot(status='drawn', my_entry_count=0, i_won=False))

	assert result['participation'] == 'not_joined'
	assert result['result'] == 'not_entered'


def test_missing_account_fields_remain_unknown():
	state = luna_pot.normalize_pot(pot(my_entry_count=None))
	assert state['my_entry_count'] is None and state['participation'] == 'unknown'
	assert luna_pot.normalize_pot(pot(status='drawn', my_entry_count=1))['result'] == 'unknown'


def test_closed_round_is_still_waiting_for_a_winner():
	result = luna_pot.normalize_pot(pot(status='closed', my_entry_count=1))
	assert result['status'] == 'closed' and result['result'] == 'open'


def test_normalizes_offset_draw_time_crossing_into_next_shanghai_day():
	result = luna_pot.normalize_pot(pot(draw_at='2026-12-05T23:00:00Z'))
	assert result['day'] == '2026-12-06' and result['draw_at'].hour == 7


@pytest.mark.parametrize(
	'changes',
	[
		{'status': 'unknown'},
		{'draw_at': 'not-a-date'},
		{'my_entry_count': -1},
		{'my_entry_count': 1.5},
	],
)
def test_rejects_invalid_pool_state(changes):
	with pytest.raises(ValueError):
		luna_pot.normalize_pot(pot(**changes))


async def test_read_uses_the_observed_authenticated_get_route():
	requests = []

	def handler(request):
		requests.append(request)
		return response(pot())

	async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(handler)) as client:
		result = await luna_pot.read_pot_state(client, 'user-token')

	assert result['status'] == 'open'
	assert [(request.method, request.url.path) for request in requests] == [('GET', PATH)]
	assert requests[0].headers['authorization'] == 'Bearer user-token'


async def test_submit_sends_exactly_one_bodyless_post_and_normalizes_receipt():
	requests = []

	def handler(request):
		requests.append(request)
		return response(pot(my_entry_count=1, total_amount=118000))

	async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(handler)) as client:
		result = await luna_pot.submit_entry(client, 'user-token')

	assert len(requests) == 1
	assert (requests[0].method, requests[0].url.path) == ('POST', PATH)
	assert requests[0].content == b''
	assert requests[0].headers['authorization'] == 'Bearer user-token'
	assert result['participation'] == 'joined'


async def test_a_timeout_during_submission_does_not_retry_the_post():
	requests = []

	def handler(request):
		requests.append(request)
		raise httpx.ReadTimeout('timed out', request=request)

	async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(handler)) as client:
		with pytest.raises(httpx.ReadTimeout):
			await luna_pot.submit_entry(client, 'user-token')

	assert [(request.method, request.url.path) for request in requests] == [('POST', PATH)]


@pytest.mark.parametrize('origin', ['https://other.example', 'https://freeapi.site:8443'])
async def test_rejects_non_luna_origin_without_sending_a_request(origin):
	requests = []

	def handler(request):
		requests.append(request)
		return response(pot())

	async with httpx.AsyncClient(base_url=origin, transport=httpx.MockTransport(handler)) as client:
		with pytest.raises(ValueError, match='仅适用于露娜官网'):
			await luna_pot.read_pot_state(client, 'token')

	assert requests == []


@pytest.mark.parametrize('request_pot', [luna_pot.read_pot_state, luna_pot.submit_entry])
async def test_401_is_identified_for_both_verbs(request_pot):
	transport = httpx.MockTransport(lambda request: httpx.Response(401))
	async with httpx.AsyncClient(base_url=ORIGIN, transport=transport) as client:
		with pytest.raises(luna_pot.LunaPotUnauthorized):
			await request_pot(client, 'old-token')


async def test_challenge_on_401_is_not_a_token_refresh_signal():
	transport = httpx.MockTransport(lambda request: httpx.Response(401, headers={'cf-mitigated': 'challenge'}))
	async with httpx.AsyncClient(base_url=ORIGIN, transport=transport) as client:
		with pytest.raises(ValueError, match='人机验证') as error:
			await luna_pot.read_pot_state(client, 'token')
	assert not isinstance(error.value, luna_pot.LunaPotUnauthorized)
