"""AccountStore tests — real temp SQLite, including the v1 -> v2 migration."""
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from panel.store import AccountStore


@pytest.fixture
def db_path():
	with tempfile.TemporaryDirectory() as tmpdir:
		yield Path(tmpdir) / 'test.db'


@pytest.fixture
def store(db_path):
	return AccountStore(db_path)


def test_create_defaults_and_strips_trailing_slash(store):
	account = store.create(name='我的主账号', base_url='https://x.test/', password='pw')

	assert account.id is not None
	assert (account.base_url, account.login_method, account.enabled) == ('https://x.test', 'password', True)
	assert account.auto_recover is False
	assert account.password == 'pw'
	assert account.has_password is False, 'a password without a username cannot log in'


def test_has_password_needs_both_halves(store):
	account = store.create(name='A', base_url='https://x.test', username='alice', password='pw')
	assert account.has_password is True


def test_get_list_and_delete(store):
	first = store.create(name='A', base_url='https://a.test')
	store.create(name='B', base_url='https://b.test')

	assert store.get(first.id).name == 'A'
	assert store.get(9999) is None
	assert [a.name for a in store.list()] == ['A', 'B']

	store.delete(first.id)
	assert store.get(first.id) is None
	assert len(store.list()) == 1


def test_list_enabled_skips_disabled_and_urlless(store):
	store.create(name='on', base_url='https://a.test')
	store.create(name='off', base_url='https://b.test', enabled=False)
	store.create(name='blank', base_url='')

	assert [a.name for a in store.list_enabled()] == ['on']


def test_update_only_touches_given_fields(store):
	account = store.create(name='A', base_url='https://a.test', username='alice', password='pw')

	store.update(account.id, name='Renamed', base_url='https://b.test/', session='s1')

	updated = store.get(account.id)
	assert (updated.name, updated.base_url, updated.session) == ('Renamed', 'https://b.test', 's1')
	assert (updated.username, updated.password) == ('alice', 'pw')
	store.update(account.id, auto_recover=True)
	assert store.get(account.id).auto_recover is True


def test_update_with_nothing_useful_is_a_noop(store):
	account = store.create(name='A', base_url='https://a.test')
	store.update(account.id, unknown_column='x', name=None)
	assert store.get(account.id).name == 'A'


def test_stellaisle_recovery_is_bound_to_the_saved_login(store):
	origin = 'https://token.stellaisle.com'
	account = store.create(name='A', base_url=origin, username='alice', password='initial', auto_recover=True)
	store.update(account.id, name='Renamed', password='changed', base_url=origin + '/start/')
	assert store.get(account.id).auto_recover
	store.update(account.id, username='bob')
	assert not store.get(account.id).auto_recover
	store.update(account.id, username='carol', auto_recover=True)
	assert store.get(account.id).auto_recover
	store.update(account.id, password='')
	assert not store.get(account.id).auto_recover
	store.update(account.id, password='new', auto_recover=True)
	store.update(account.id, base_url='https://x.test/')
	changed = store.get(account.id)
	assert not changed.auto_recover and not changed.password and not changed.username


def test_rate_limited_action_slots_are_ordered_and_persisted(store):
	first = store.reserve_action_slot('luna-forum:freeapi.site', 60)
	second = store.reserve_action_slot('luna-forum:freeapi.site', 60)
	third = store.reserve_action_slot('luna-forum:freeapi.site', 60)

	assert second == first + 60
	assert third == second + 60


def test_update_quota_does_not_rewrite_checkin_history(store):
	account = store.create(name='A', base_url='https://x.test')
	store.record_result(account.id, success=True, checked_in=False, quota=10)

	store.update_quota(account.id, 8.5)

	saved = store.get(account.id)
	assert saved.last_quota == 8.5
	assert saved.last_success is True and saved.last_checked_in is False


def test_lucky_card_results_round_trip_with_the_account(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	cards = [
		{'card_name': '欧皇', 'card_code': 'A', 'reward': 888, 'balance': 900},
		{'card_name': '小丑', 'card_code': 'B', 'reward': 0, 'balance': 800},
	]

	store.record_lucky_cards(account.id, cards)

	saved = store.get(account.id)
	assert saved.last_lucky_cards == cards
	assert saved.last_lucky_cards_at
	assert AccountStore(store.db_path).get(account.id).last_lucky_cards == cards


def test_lucky_forum_settings_round_trip_with_the_account(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	store.update_lucky_card_settings(
		account.id,
		enabled=True,
		title='每日签到',
		content='祝大家今天都有好运。',
			auto_draw_enabled=False,
			timezone='Asia/Shanghai',
	)

	saved = AccountStore(store.db_path).get(account.id)
	assert saved.lucky_forum_enabled is True
	assert saved.lucky_forum_title == '每日签到'
	assert saved.lucky_forum_content == '祝大家今天都有好运。'
	assert saved.lucky_auto_draw_enabled is False
	assert saved.lucky_timezone == 'Asia/Shanghai'


def test_luna_pool_opt_in_is_persisted_only_for_the_supported_origin(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	other = store.create(name='Other', base_url='https://other.test')

	assert account.luna_pot_enabled is False
	assert store.set_luna_pot_enabled(account.id, True) is True
	assert AccountStore(store.db_path).get(account.id).luna_pot_enabled is True
	assert store.set_luna_pot_enabled(other.id, True) is False
	assert store.set_luna_pot_enabled(account.id, False) is True
	assert store.get(account.id).luna_pot_enabled is False


def test_moving_an_opted_in_account_off_luna_disables_the_pool_feature(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	assert store.set_luna_pot_enabled(account.id, True)
	store.update(account.id, base_url='https://other.test')

	assert store.get(account.id).luna_pot_enabled is False
	assert store.reserve_luna_pot(account.id, '2026-12-06') is False
	assert store.luna_pot_rounds(account.id, '2026-12-06') == (None, None)
	store.update(account.id, base_url='https://freeapi.site')
	assert store.get(account.id).luna_pot_enabled is False


def test_luna_pool_reservation_is_once_per_day_and_never_cleared_by_reads(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	day = '2026-12-06'

	assert store.reserve_luna_pot(account.id, day) is False
	assert store.set_luna_pot_enabled(account.id, True)
	assert store.reserve_luna_pot(account.id, day) is True
	store.set_luna_pot_enabled(account.id, False)
	store.set_luna_pot_enabled(account.id, True)
	assert AccountStore(store.db_path).reserve_luna_pot(account.id, day) is False
	store.save_luna_pot_round(account.id, day, participation='not_joined', result='open')
	assert store.luna_pot_rounds(account.id, day)[0]['participation'] == 'pending'
	assert store.save_luna_pot_round(
		account.id, day, participation='joined', result='open', message='已参与',
	) is True
	assert store.save_luna_pot_round(
		account.id, day, participation='not_joined', result='open', message='读取到旧状态',
	) is True
	assert store.reserve_luna_pot(account.id, day) is False
	current, previous = store.luna_pot_rounds(account.id, day)

	assert current == {
		'day': day, 'participation': 'joined', 'result': 'open', 'prize': None, 'message': '已参与',
	}
	assert previous is None
	with closing(sqlite3.connect(store.db_path)) as conn:
		assert conn.execute(
			'SELECT attempted_at FROM luna_pot_history WHERE account_id = ? AND day = ?',
			(account.id, day),
		).fetchone()[0]


def test_luna_pool_manual_entry_prevents_reservation_and_terminal_result_is_monotonic(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	day = '2026-12-06'
	store.set_luna_pot_enabled(account.id, True)
	store.save_luna_pot_round(account.id, day, participation='joined', result='open')

	assert store.reserve_luna_pot(account.id, day) is False
	store.save_luna_pot_round(account.id, day, participation='joined', result='won', prize=117000)
	store.save_luna_pot_round(account.id, day, participation='not_joined', result='open', prize=0)
	current, _ = store.luna_pot_rounds(account.id, day)

	assert current['participation'] == 'joined'
	assert (current['result'], current['prize']) == ('won', 117000)


def test_luna_pool_history_returns_the_nearest_prior_day_for_the_active_origin(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	store.save_luna_pot_round(
		account.id, '2026-12-04', participation='joined', result='lost', message='未中奖',
	)
	store.save_luna_pot_round(
		account.id, '2026-12-05', participation='not_joined', result='not_entered',
	)
	store.save_luna_pot_round(
		account.id, '2026-12-06', participation='not_joined', result='open',
	)

	current, previous = store.luna_pot_rounds(account.id, '2026-12-06')
	assert current['day'] == '2026-12-06'
	assert previous == {
		'day': '2026-12-05', 'participation': 'not_joined', 'result': 'not_entered',
		'prize': None, 'message': None,
	}


def test_luna_pool_reservation_is_serialized_between_store_instances(db_path):
	store = AccountStore(db_path)
	account = store.create(name='Luna', base_url='https://freeapi.site')
	store.set_luna_pot_enabled(account.id, True)

	def reserve(_):
		return AccountStore(db_path).reserve_luna_pot(account.id, '2026-12-06')

	with ThreadPoolExecutor(max_workers=8) as executor:
		results = list(executor.map(reserve, range(16)))

	assert results.count(True) == 1
	assert results.count(False) == 15


@pytest.mark.parametrize('day', ['2026-2-06', '2026-02-30', '20261206', ''])
def test_luna_pool_day_must_be_a_valid_iso_date(store, day):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	with pytest.raises(ValueError, match='YYYY-MM-DD'):
		store.reserve_luna_pot(account.id, day)


def test_record_lucky_auto_run_tracks_success_and_failures(store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	assert account.lucky_auto_failures == 0

	store.record_lucky_auto_run(account.id, success=False)
	store.record_lucky_auto_run(account.id, success=False)
	saved = store.get(account.id)
	assert saved.last_lucky_auto_run_at
	assert saved.last_lucky_auto_success is False
	assert saved.lucky_auto_failures == 2

	store.record_lucky_auto_run(account.id, success=True)
	saved = store.get(account.id)
	assert saved.last_lucky_auto_success is True
	assert saved.lucky_auto_failures == 0


def test_avatar_choice_round_trips(store):
	account = store.create(name='A', base_url='https://a.test', avatar_color='blue', avatar_shape='dot')

	assert (account.avatar_color, account.avatar_shape) == ('blue', 'dot')
	saved = store.get(account.id)
	assert (saved.avatar_color, saved.avatar_shape) == ('blue', 'dot')


def test_a_new_account_has_no_avatar_choice(store):
	account = store.create(name='A', base_url='https://a.test')
	assert (account.avatar_color, account.avatar_shape) == (None, None)


def test_updating_one_avatar_field_leaves_the_other(store):
	"""Editing an account submits no avatar fields, so update() dropping None is what
	keeps a chosen avatar alive."""
	account = store.create(name='A', base_url='https://a.test', avatar_color='blue', avatar_shape='dot')

	store.update(account.id, avatar_shape='letter')
	assert (store.get(account.id).avatar_color, store.get(account.id).avatar_shape) == ('blue', 'letter')

	store.update(account.id, name='Renamed')
	saved = store.get(account.id)
	assert (saved.name, saved.avatar_color, saved.avatar_shape) == ('Renamed', 'blue', 'letter')


def test_the_same_name_on_the_same_site_is_refused(store):
	"""The name keys the browser profile, so a duplicate would silently check in the
	same identity twice. Across different sites it is fine — same IdP, two sites."""
	store.create(name='A', base_url='https://a.test')

	with pytest.raises(sqlite3.IntegrityError):
		store.create(name='A', base_url='https://a.test/')

	store.create(name='A', base_url='https://b.test')
	other = store.create(name='B', base_url='https://a.test')
	with pytest.raises(sqlite3.IntegrityError):
		store.update(other.id, name='A')


def test_record_result_stores_success_and_failure(store):
	account = store.create(name='A', base_url='https://a.test')

	store.record_result(account.id, success=True, checked_in=True, quota=1.25)
	saved = store.get(account.id)
	assert (saved.last_success, saved.last_checked_in, saved.last_quota) == (True, True, 1.25)
	assert saved.last_run_at and saved.last_error is None

	store.record_result(account.id, success=False, error='WAF blocked')
	saved = store.get(account.id)
	assert (saved.last_success, saved.last_checked_in, saved.last_error) == (False, None, 'WAF blocked')


def test_record_result_persists_and_clears_a_site_specific_skip_reason(store):
	account = store.create(name='OpenMinds', base_url='https://openminds.one')

	store.record_result(
		account.id, success=True, checked_in=False, skip_reason='balance_full',
		error='余额已满（$200.00/$200.00）', quota=200,
	)
	saved = store.get(account.id)
	assert saved.last_skip_reason == 'balance_full'
	assert saved.last_success is True and saved.last_quota == 200

	store.record_result(account.id, success=False, error='later failure')
	assert store.get(account.id).last_skip_reason is None


def test_unavailable_route_preserves_balance_and_clears_failure_backoff(store):
	account = store.create(name='A', base_url='https://a.test')
	store.record_result(account.id, success=False, error='timeout', quota=3.0)
	store.record_result(account.id, success=False, checkin_unavailable=True, error='missing route')
	saved = store.get(account.id)
	assert saved.last_checkin_unavailable and saved.last_checked_in is None
	assert (saved.failures, saved.last_success, saved.last_quota) == (0, False, 3.0)
	store.record_result(account.id, success=True, checked_in=True, quota=0.0)
	saved = store.get(account.id)
	assert not saved.last_checkin_unavailable and saved.last_error is None and saved.last_quota == 0
	store.record_result(account.id, success=False, checkin_unavailable=True)
	store.reset_result(account.id)
	assert not store.get(account.id).last_checkin_unavailable
	assert store.get(account.id).last_skip_reason is None


_V1_SCHEMA = '''
CREATE TABLE accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, provider TEXT NOT NULL, custom_domain TEXT,
    email TEXT, password TEXT, cookies TEXT, api_user TEXT,
    status TEXT NOT NULL DEFAULT 'draft', created_at TEXT, updated_at TEXT
);
'''


def test_migrates_v1_accounts_and_keeps_a_backup(db_path):
	conn = sqlite3.connect(db_path)
	conn.executescript(_V1_SCHEMA)
	conn.executemany(
		'INSERT INTO accounts (name, provider, custom_domain, email, password, cookies, api_user, status)'
		' VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
		[
			('pw-account', 'anyrouter', None, 'a@x.com', 'pw', None, '1', 'active'),
			('cookie-account', 'agentrouter', None, None, None, 'bare-session-value', '2', 'verified'),
			('custom', 'custom', 'https://mine.test/', None, None, '{"session": "js"}', None, 'draft'),
			('gone', 'anyrouter', None, None, None, None, None, 'removed'),
		],
	)
	conn.commit()
	conn.close()

	accounts = {a.name: a for a in AccountStore(db_path).list()}

	assert set(accounts) == {'pw-account', 'cookie-account', 'custom'}, 'removed rows are dropped'
	assert accounts['pw-account'].base_url == 'https://relay8'
	assert (accounts['pw-account'].username, accounts['pw-account'].login_method) == ('a@x.com', 'password')
	assert accounts['cookie-account'].base_url == 'https://relay9'
	assert (accounts['cookie-account'].session, accounts['cookie-account'].login_method) == (
		'bare-session-value',
		'session',
	)
	assert accounts['custom'].base_url == 'https://mine.test'
	assert accounts['custom'].session == 'js'
	assert db_path.with_suffix('.v1.bak').exists()


def test_reopening_a_migrated_db_is_idempotent(db_path):
	AccountStore(db_path).create(name='A', base_url='https://a.test')
	assert [a.name for a in AccountStore(db_path).list()] == ['A']


_PRE_AVATAR_SCHEMA = '''
CREATE TABLE accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, base_url TEXT NOT NULL,
    login_method TEXT NOT NULL DEFAULT 'password', mechanism TEXT,
    username TEXT, password TEXT, access_token TEXT, session TEXT, api_user TEXT,
    checkin_after TEXT, enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT, last_success INTEGER, last_checked_in INTEGER, last_quota REAL,
    last_error TEXT, failures INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
'''


def test_adds_the_avatar_columns_to_an_older_db(db_path):
	"""A DB written before the avatar columns existed must keep opening — _to_account
	reads both by name, so a missing column is a hard KeyError on every list()."""
	conn = sqlite3.connect(db_path)
	conn.executescript(_PRE_AVATAR_SCHEMA)
	conn.execute(
		'INSERT INTO accounts (name, base_url, created_at, updated_at) VALUES (?, ?, ?, ?)',
		('old', 'https://old.test', '2025-01-01', '2025-01-01'),
	)
	conn.commit()
	conn.close()

	store = AccountStore(db_path)

	assert [a.name for a in store.list()] == ['old']
	assert store.get(1).avatar_color is None
	assert not store.get(1).last_checkin_unavailable
	assert not store.get(1).auto_recover
	assert store.get(1).last_skip_reason is None
	assert not store.get(1).lucky_forum_enabled
	assert store.get(1).lucky_forum_title == ''
	assert store.get(1).lucky_forum_content == ''
	assert store.get(1).lucky_auto_draw_enabled is True
	assert store.get(1).lucky_timezone == 'UTC'
	assert store.get(1).last_lucky_auto_run_at is None
	assert store.get(1).last_lucky_auto_success is None
	assert store.get(1).lucky_auto_failures == 0
	assert store.get(1).luna_pot_enabled is False
	assert store.get(1).luna_lasso_enabled is False
	assert store.get(1).luna_lasso_auto_day is None
	assert store.luna_pot_rounds(1, '2026-12-06') == (None, None)
	check = sqlite3.connect(db_path)
	columns = {r[1] for r in check.execute('PRAGMA table_info(accounts)')}
	check.close()
	assert {
		'avatar_color', 'avatar_shape', 'auto_recover', 'last_checkin_unavailable', 'last_skip_reason',
		'last_lucky_cards', 'last_lucky_cards_at',
		'lucky_forum_enabled', 'lucky_forum_title', 'lucky_forum_content',
		'lucky_auto_draw_enabled', 'lucky_timezone', 'last_lucky_auto_run_at',
		'last_lucky_auto_success', 'lucky_auto_failures',
		'luna_lasso_enabled', 'luna_lasso_auto_day', 'luna_lasso_auto_result',
	} <= columns

	store.update(1, avatar_color='rose', avatar_shape='letter')
	assert (store.get(1).avatar_color, store.get(1).avatar_shape) == ('rose', 'letter')


def test_promo_seen_counts_impressions_and_keeps_first_seen(store):
	store.promo_seen('seekai-2026-08')
	first = store.promo_state()['seekai-2026-08']
	store.promo_seen('seekai-2026-08')
	again = store.promo_state()['seekai-2026-08']

	assert (first['shows'], again['shows']) == (1, 2)
	assert again['first_seen_at'] == first['first_seen_at'], 'first_seen_at is "since when offered"'
	assert again['dismissed_at'] is None


def test_promo_dismiss_records_a_card_never_shown(store):
	"""The cooldown is measured from dismissed_at, so the write must not need a prior show."""
	store.promo_dismiss('x')

	row = store.promo_state()['x']
	assert row['dismissed_at'] is not None
	assert row['shows'] == 0
	assert row['dismissals'] == 1


def test_every_dismissal_is_counted(store):
	"""The cooldown doubles per dismissal, so this has to be a running total and not a flag."""
	assert store.promo_state().get('x') is None
	for expected in (1, 2, 3):
		store.promo_dismiss('x')
		assert store.promo_state()['x']['dismissals'] == expected


def test_adds_the_dismissals_column_to_an_older_db(db_path):
	"""promo_state is younger than this column, and CREATE TABLE IF NOT EXISTS adds nothing to a
	table that already exists — so a DB from the first promo build needs the ALTER."""
	conn = sqlite3.connect(db_path)
	conn.executescript(_PRE_AVATAR_SCHEMA)
	conn.executescript(
		'''CREATE TABLE promo_state (
			promo_id TEXT PRIMARY KEY, first_seen_at TEXT, last_shown_at TEXT,
			shows INTEGER NOT NULL DEFAULT 0, dismissed_at TEXT
		);'''
	)
	conn.execute("INSERT INTO promo_state (promo_id, shows) VALUES ('old-card', 4)")
	conn.commit()
	conn.close()

	store = AccountStore(db_path)

	assert store.promo_state()['old-card'] == {
		'promo_id': 'old-card',
		'first_seen_at': None,
		'last_shown_at': None,
		'shows': 4,
		'dismissed_at': None,
		'dismissals': 0,
	}
	store.promo_dismiss('old-card')
	assert store.promo_state()['old-card']['dismissals'] == 1


def test_creates_promo_state_in_an_older_db(db_path):
	"""promo_state is a new table, so old databases get it from executescript(_SCHEMA) on
	open. A store that only creates it for fresh files would raise OperationalError on
	every existing install."""
	conn = sqlite3.connect(db_path)
	conn.executescript(_PRE_AVATAR_SCHEMA)
	conn.execute(
		'INSERT INTO accounts (name, base_url, created_at, updated_at) VALUES (?, ?, ?, ?)',
		('old', 'https://old.test', '2025-01-01', '2025-01-01'),
	)
	conn.commit()
	conn.close()

	store = AccountStore(db_path)

	assert [a.name for a in store.list()] == ['old']
	assert store.promo_state() == {}
	store.promo_seen('card')
	assert store.promo_state()['card']['shows'] == 1
