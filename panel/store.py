"""AccountStore — SQLite persistence for accounts.

Local-only, single user: plaintext credentials (ADR-0003), DB inside the
sandboxed folder (ADR-0006). An account is identified by (name, base_url); the
old built-in "provider" table is gone — a site is just its Base URL, and what it
supports is discovered at run time (see panel/newapi.probe).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
import json
import math
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

LOGIN_METHODS = ('password', 'access_token', 'session', 'linuxdo', 'github')
DEFAULT_CHAT_REQUEST_PROMPT = '你能帮我写一篇计算机导论论文吗'
NINEK_REQUEST_PROMPT = '请只回复 OK。'
DEFAULT_CHAT_REQUEST_FIRST_RUN_AT = '2026-12-08T00:00:00+08:00'
CHAT_REQUEST_INTERVAL_DAYS = 3
_RENEWAL_TIMEOUT = timedelta(minutes=10)
# What grants the bonus. 'auto' (or empty) lets newapi.probe decide — an endpoint to
# POST, or a fresh login. 'visit' is the one thing probing cannot see: the site runs
# its own check-in when an authenticated page loads, and issues no receipt (ADR-0012).
MECHANISMS = ('auto', 'visit')

_SCHEMA = f'''
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    login_method TEXT NOT NULL DEFAULT 'password',
    auto_recover INTEGER NOT NULL DEFAULT 0,
    mechanism TEXT,
    username TEXT,
    password TEXT,
    access_token TEXT,
    session TEXT,
    api_user TEXT,
    checkin_after TEXT,
    avatar_color TEXT,
    avatar_shape TEXT,
    lucky_forum_enabled INTEGER NOT NULL DEFAULT 0,
    lucky_forum_title TEXT NOT NULL DEFAULT '',
    lucky_forum_content TEXT NOT NULL DEFAULT '',
    lucky_auto_draw_enabled INTEGER NOT NULL DEFAULT 1,
    lucky_timezone TEXT NOT NULL DEFAULT 'UTC',
    last_lucky_auto_run_at TEXT,
    last_lucky_auto_success INTEGER,
    lucky_auto_failures INTEGER NOT NULL DEFAULT 0,
    luna_pot_enabled INTEGER NOT NULL DEFAULT 0,
    luna_lasso_enabled INTEGER NOT NULL DEFAULT 0,
    luna_lasso_auto_day TEXT,
    luna_lasso_auto_result TEXT,
    chat_request_enabled INTEGER NOT NULL DEFAULT 0,
    chat_request_api_key TEXT,
    chat_request_model TEXT NOT NULL DEFAULT '',
    chat_request_prompt TEXT NOT NULL DEFAULT '{DEFAULT_CHAT_REQUEST_PROMPT}',
    chat_request_next_at TEXT NOT NULL DEFAULT '{DEFAULT_CHAT_REQUEST_FIRST_RUN_AT}',
    chat_request_last_attempt_at TEXT,
    chat_request_last_success_at TEXT,
    chat_request_status TEXT NOT NULL DEFAULT 'idle',
    chat_request_last_error TEXT,
    chat_request_last_response_id TEXT,
    chat_request_last_model TEXT,
    chat_request_last_fallback INTEGER NOT NULL DEFAULT 0,
    chat_request_failures INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    last_success INTEGER,
    last_checked_in INTEGER,
    last_checkin_unavailable INTEGER NOT NULL DEFAULT 0,
    last_skip_reason TEXT,
    last_quota REAL,
    last_lucky_cards TEXT,
    last_lucky_cards_at TEXT,
    last_error TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- What the panel has already done with each remote promo card (panel/promo.py). It lives
-- here rather than in localStorage because "do not ask me again" has to survive a cleared
-- browser cache; nothing about a card or its state ever leaves the machine.
CREATE TABLE IF NOT EXISTS promo_state (
    promo_id TEXT PRIMARY KEY,
    first_seen_at TEXT,
    last_shown_at TEXT,
    shows INTEGER NOT NULL DEFAULT 0,
    dismissed_at TEXT,
    dismissals INTEGER NOT NULL DEFAULT 0
);

-- A durable per-site queue for public forum posts. Multiple Luna accounts share one
-- egress IP, so the cooldown must survive parallel requests and panel restarts.
CREATE TABLE IF NOT EXISTS action_rate_limits (
    rate_key TEXT PRIMARY KEY,
    next_at REAL NOT NULL
);

-- Renewal is opt-in for a particular 12ZX login. Keep only scheduling data
-- and a local outcome here, separate from credentials and check-in results.
CREATE TABLE IF NOT EXISTS twelvezx_renewals (
    account_id INTEGER PRIMARY KEY,
    auto_enabled INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT,
    last_attempt_at TEXT,
    renewal_status TEXT NOT NULL DEFAULT 'idle',
    renewal_message TEXT
);

CREATE TRIGGER IF NOT EXISTS clear_12zx_renewal_on_login_change
AFTER UPDATE OF base_url, username, api_user, login_method ON accounts
WHEN OLD.base_url IS NOT NEW.base_url OR OLD.username IS NOT NEW.username
  OR OLD.api_user IS NOT NEW.api_user OR OLD.login_method IS NOT NEW.login_method
BEGIN
    DELETE FROM twelvezx_renewals WHERE account_id = OLD.id;
END;

-- One automatic Luna pool participation attempt per account and China calendar day.
-- `attempted_at` is a durable reservation written before the remote POST, so a crash or
-- timeout can never make the scheduler spend another 1000 credits for that same day.
CREATE TABLE IF NOT EXISTS luna_pot_history (
    account_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    origin TEXT NOT NULL,
    attempted_at TEXT,
    participation TEXT NOT NULL DEFAULT 'unknown',
    result TEXT NOT NULL DEFAULT 'open',
    prize REAL,
    message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, day)
);

-- Announcement sources use the site's Base URL. First scans establish a quiet baseline.
CREATE TABLE IF NOT EXISTS announcement_sources (
    source_key TEXT PRIMARY KEY,
    base_url TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    status TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    last_success_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT NOT NULL,
    base_url TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    published_at TEXT,
    first_seen_at TEXT NOT NULL,
    read_at TEXT,
    UNIQUE (source_key, external_id)
);

-- The optional model key belongs to this site alone. Never expose it in a snapshot.
CREATE TABLE IF NOT EXISTS model_sources (
    base_url TEXT PRIMARY KEY,
    api_key TEXT,
    source_type TEXT NOT NULL DEFAULT 'unknown',
    account_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    models TEXT NOT NULL DEFAULT '[]',
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS model_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    base_url TEXT NOT NULL,
    source_type TEXT NOT NULL,
    added TEXT NOT NULL,
    removed TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    read_at TEXT
);
'''

# An account *is* (name, base_url) — and the name also keys its browser profile
# (.browser_profiles/<login_method>/<name>), so two same-named accounts on one site
# would silently check in the same identity twice.
# Same idea for promo_state, which is younger than the column it grew: a DB opened by an
# earlier build has the table but not `dismissals`, and CREATE TABLE IF NOT EXISTS adds nothing.
_ADDED_PROMO_COLUMNS = {'dismissals': 'INTEGER NOT NULL DEFAULT 0'}

_ADDED_COLUMNS = {
	'auto_recover': 'INTEGER NOT NULL DEFAULT 0',
	'last_checkin_unavailable': 'INTEGER NOT NULL DEFAULT 0',
	'last_skip_reason': 'TEXT',
	'checkin_after': 'TEXT',
	'failures': 'INTEGER NOT NULL DEFAULT 0',
	'mechanism': 'TEXT',
	'avatar_color': 'TEXT',
	'avatar_shape': 'TEXT',
	'last_lucky_cards': 'TEXT',
	'last_lucky_cards_at': 'TEXT',
	'lucky_forum_enabled': "INTEGER NOT NULL DEFAULT 0",
	'lucky_forum_title': "TEXT NOT NULL DEFAULT ''",
	'lucky_forum_content': "TEXT NOT NULL DEFAULT ''",
	'lucky_auto_draw_enabled': 'INTEGER NOT NULL DEFAULT 1',
	'lucky_timezone': "TEXT NOT NULL DEFAULT 'UTC'",
	'last_lucky_auto_run_at': 'TEXT',
	'last_lucky_auto_success': 'INTEGER',
	'lucky_auto_failures': 'INTEGER NOT NULL DEFAULT 0',
	'luna_pot_enabled': 'INTEGER NOT NULL DEFAULT 0',
	'luna_lasso_enabled': 'INTEGER NOT NULL DEFAULT 0',
	'luna_lasso_auto_day': 'TEXT',
	'luna_lasso_auto_result': 'TEXT',
	'chat_request_enabled': 'INTEGER NOT NULL DEFAULT 0',
	'chat_request_api_key': 'TEXT',
	'chat_request_model': "TEXT NOT NULL DEFAULT ''",
	'chat_request_prompt': f"TEXT NOT NULL DEFAULT '{DEFAULT_CHAT_REQUEST_PROMPT}'",
	'chat_request_next_at': f"TEXT NOT NULL DEFAULT '{DEFAULT_CHAT_REQUEST_FIRST_RUN_AT}'",
	'chat_request_last_attempt_at': 'TEXT',
	'chat_request_last_success_at': 'TEXT',
	'chat_request_status': "TEXT NOT NULL DEFAULT 'idle'",
	'chat_request_last_error': 'TEXT',
	'chat_request_last_response_id': 'TEXT',
	'chat_request_last_model': 'TEXT',
	'chat_request_last_fallback': 'INTEGER NOT NULL DEFAULT 0',
	'chat_request_failures': 'INTEGER NOT NULL DEFAULT 0',
}

_IDENTITY_INDEX = 'CREATE UNIQUE INDEX IF NOT EXISTS accounts_identity ON accounts (name, base_url)'

_FIELDS = (
	'name',
	'base_url',
	'login_method',
	'auto_recover',
	'mechanism',
	'username',
	'password',
	'access_token',
	'session',
	'api_user',
	'checkin_after',
	'avatar_color',
	'avatar_shape',
	'enabled',
)

_LEGACY_SITES = {
	'anyrouter': 'https://relay8',
	'nanorouter': 'https://relay8',
	'agentrouter': 'https://relay9',
}


def _now() -> str:
	return datetime.now(timezone.utc).isoformat()


def _next_chat_request_slot(after: datetime) -> str:
	"""Return the next three-day slot anchored at the first Beijing midnight."""
	anchor = datetime.fromisoformat(DEFAULT_CHAT_REQUEST_FIRST_RUN_AT)
	if after.tzinfo is None:
		after = after.replace(tzinfo=timezone.utc)
	elapsed = after.astimezone(timezone.utc) - anchor.astimezone(timezone.utc)
	interval = timedelta(days=CHAT_REQUEST_INTERVAL_DAYS)
	periods = max(0, elapsed // interval + 1)
	return (anchor + periods * interval).isoformat()


_LUNA_POT_PARTICIPATION = {'unknown', 'not_joined', 'pending', 'joined'}
_LUNA_POT_RESULTS = {'open', 'won', 'lost', 'not_entered', 'unknown'}
_LUNA_POT_TERMINAL_RESULTS = {'won', 'lost', 'not_entered'}


def _luna_pot_origin(base_url: str) -> Optional[str]:
	from panel.luna_pot import matches_site
	return 'https://freeapi.site' if matches_site(base_url) else None


def announcement_source_url(base_url: str) -> str:
	"""Return the shared announcement and model monitor site key."""
	from panel import ninek

	if ninek.matches_site(base_url):
		return ninek.ORIGIN + '/relay'
	return base_url.rstrip('/')


def _validate_pot_day(value: str) -> None:
	try:
		if date.fromisoformat(value).isoformat() != value:
			raise ValueError
	except (ValueError, TypeError):
		raise ValueError('Luna pool day must be YYYY-MM-DD') from None


@dataclass
class Account:
	id: int
	name: str
	base_url: str
	login_method: str = 'password'
	auto_recover: bool = False
	mechanism: Optional[str] = None  # None/'auto' = discovered; 'visit' = page load grants it
	username: Optional[str] = None
	password: Optional[str] = None
	access_token: Optional[str] = None
	session: Optional[str] = None
	api_user: Optional[str] = None
	checkin_after: Optional[str] = None  # 'HH:MM' — when this site opens its daily window
	# How the list renders this account: a colour slug and a shape slug. The slug values
	# themselves live in frontend/src/avatar.ts — the backend only checks their shape, so the
	# palette has exactly one owner and adding a colour needs no migration. None = never
	# chosen; the frontend picks a default.
	avatar_color: Optional[str] = None
	avatar_shape: Optional[str] = None
	lucky_forum_enabled: bool = False
	lucky_forum_title: str = ''
	lucky_forum_content: str = ''
	lucky_auto_draw_enabled: bool = True
	lucky_timezone: str = 'UTC'
	last_lucky_auto_run_at: Optional[str] = None
	last_lucky_auto_success: Optional[bool] = None
	lucky_auto_failures: int = 0
	luna_pot_enabled: bool = False
	luna_lasso_enabled: bool = False
	luna_lasso_auto_day: Optional[str] = None
	chat_request_enabled: bool = False
	chat_request_api_key: Optional[str] = None
	chat_request_model: str = ''
	chat_request_prompt: str = DEFAULT_CHAT_REQUEST_PROMPT
	chat_request_next_at: Optional[str] = DEFAULT_CHAT_REQUEST_FIRST_RUN_AT
	chat_request_last_attempt_at: Optional[str] = None
	chat_request_last_success_at: Optional[str] = None
	chat_request_status: str = 'idle'
	chat_request_last_error: Optional[str] = None
	chat_request_last_response_id: Optional[str] = None
	chat_request_last_model: Optional[str] = None
	chat_request_last_fallback: bool = False
	chat_request_failures: int = 0
	enabled: bool = True
	last_run_at: Optional[str] = None
	last_success: Optional[bool] = None
	last_checked_in: Optional[bool] = None
	last_checkin_unavailable: bool = False
	last_skip_reason: Optional[str] = None
	last_quota: Optional[float] = None
	last_lucky_cards: Optional[list[dict]] = None
	last_lucky_cards_at: Optional[str] = None
	last_error: Optional[str] = None
	failures: int = 0  # consecutive failures, for the scheduler's backoff
	created_at: Optional[str] = None
	updated_at: Optional[str] = None

	@property
	def has_password(self) -> bool:
		return bool(self.username and self.password)


@dataclass(frozen=True, repr=False)
class ModelTarget:
	"""One site's polling inputs, private to the monitor and the store."""
	base_url: str
	accounts: list[Account]
	api_key: Optional[str]
	source_type: str
	account_id: Optional[int]
	last_checked_at: Optional[str]


def _to_account(row: sqlite3.Row) -> Account:
	def flag(key):
		value = row[key]
		return None if value is None else bool(value)
	try:
		lucky_cards = json.loads(row['last_lucky_cards']) if row['last_lucky_cards'] else None
	except (TypeError, ValueError):
		lucky_cards = None
	if not isinstance(lucky_cards, list):
		lucky_cards = None

	return Account(
		id=row['id'],
		name=row['name'],
		base_url=row['base_url'],
		login_method=row['login_method'],
		auto_recover=bool(row['auto_recover']),
		mechanism=row['mechanism'],
		username=row['username'],
		password=row['password'],
		access_token=row['access_token'],
		session=row['session'],
		api_user=row['api_user'],
		checkin_after=row['checkin_after'],
		avatar_color=row['avatar_color'],
		avatar_shape=row['avatar_shape'],
		lucky_forum_enabled=bool(row['lucky_forum_enabled']),
		lucky_forum_title=row['lucky_forum_title'],
		lucky_forum_content=row['lucky_forum_content'],
		lucky_auto_draw_enabled=bool(row['lucky_auto_draw_enabled']),
		lucky_timezone=row['lucky_timezone'],
		last_lucky_auto_run_at=row['last_lucky_auto_run_at'],
		last_lucky_auto_success=flag('last_lucky_auto_success'),
		lucky_auto_failures=row['lucky_auto_failures'] or 0,
		luna_pot_enabled=bool(row['luna_pot_enabled']),
		luna_lasso_enabled=bool(row['luna_lasso_enabled']),
		luna_lasso_auto_day=row['luna_lasso_auto_day'],
		chat_request_enabled=bool(row['chat_request_enabled']),
		chat_request_api_key=row['chat_request_api_key'],
		chat_request_model=row['chat_request_model'],
		chat_request_prompt=row['chat_request_prompt'],
		chat_request_next_at=row['chat_request_next_at'],
		chat_request_last_attempt_at=row['chat_request_last_attempt_at'],
		chat_request_last_success_at=row['chat_request_last_success_at'],
		chat_request_status=row['chat_request_status'],
		chat_request_last_error=row['chat_request_last_error'],
		chat_request_last_response_id=row['chat_request_last_response_id'],
		chat_request_last_model=row['chat_request_last_model'],
		chat_request_last_fallback=bool(row['chat_request_last_fallback']),
		chat_request_failures=row['chat_request_failures'] or 0,
		enabled=bool(row['enabled']),
		last_run_at=row['last_run_at'],
		last_success=flag('last_success'),
		last_checked_in=flag('last_checked_in'),
		last_checkin_unavailable=bool(row['last_checkin_unavailable']),
		last_skip_reason=row['last_skip_reason'],
		last_quota=row['last_quota'],
		last_lucky_cards=lucky_cards,
		last_lucky_cards_at=row['last_lucky_cards_at'],
		last_error=row['last_error'],
		failures=row['failures'] or 0,
		created_at=row['created_at'],
		updated_at=row['updated_at'],
	)


class AccountStore:
	def __init__(self, db_path: Path):
		self.db_path = Path(db_path)
		# mkdir(parents=True) applies mode only to the leaf directory.
		# Create each missing directory privately, without chmod on existing parents.
		missing = []
		parent = self.db_path.parent
		while not parent.exists():
			missing.append(parent)
			parent = parent.parent
		for parent in reversed(missing):
			parent.mkdir(mode=0o700, exist_ok=True)
		self._init_db()

	@contextmanager
	def _conn(self):
		# Create privately before SQLite can write; also tighten older databases.
		fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR, 0o600)
		try:
			os.chmod(self.db_path, 0o600)
		finally:
			os.close(fd)
		# Existing sidecars may come from a build that created the DB as 0644.
		# New SQLite sidecars inherit the now-private database mode.
		for suffix in ('-journal', '-wal', '-shm'):
			try:
				Path(str(self.db_path) + suffix).chmod(0o600)
			except FileNotFoundError:
				pass
		conn = sqlite3.connect(self.db_path)
		conn.row_factory = sqlite3.Row
		try:
			yield conn
			conn.commit()
		finally:
			conn.close()

	def _init_db(self) -> None:
		backup = self.db_path.with_suffix('.v1.bak')
		try:
			backup.chmod(0o600)
		except FileNotFoundError:
			pass
		legacy = False
		if self.db_path.exists():
			with self._conn() as conn:
				columns = [r[1] for r in conn.execute('PRAGMA table_info(accounts)')]
			legacy = bool(columns) and 'provider' in columns
		if legacy:
			try:
				fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
			except FileExistsError:
				backup.chmod(0o600)
			else:
				with open(fd, 'wb') as target, self.db_path.open('rb') as source:
					shutil.copyfileobj(source, target)
		with self._conn() as conn:
			if legacy:
				self._migrate_v1(conn)
			conn.executescript(_SCHEMA)
			conn.execute('BEGIN IMMEDIATE')
			self._migrate_announcement_source_scope(conn)
			self._merge_account_announcements(conn)
			for table, added in (('accounts', _ADDED_COLUMNS), ('promo_state', _ADDED_PROMO_COLUMNS)):
				columns = [r[1] for r in conn.execute(f'PRAGMA table_info({table})')]
				for column, ddl in added.items():  # older DBs predate these
					if column not in columns:
						conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}')
			try:
				conn.execute(_IDENTITY_INDEX)
			except sqlite3.IntegrityError:  # already duplicated: stay usable, say what to fix
				print('[STORE] 有同名且同网站的账号，它们会共用一个浏览器 profile；改名后重启即可生效')
			self._align_chat_request_schedules(conn)
			self._prune_orphaned_sites(conn)

	@staticmethod
	def _migrate_announcement_source_scope(conn: sqlite3.Connection) -> None:
		"""Upgrade the initial site-only notification schema without losing read state."""
		columns = [row[1] for row in conn.execute('PRAGMA table_info(announcement_sources)')]
		if 'source_key' in columns:
			return
		conn.execute('ALTER TABLE announcement_sources RENAME TO announcement_sources_v1')
		conn.execute('ALTER TABLE announcements RENAME TO announcements_v1')
		conn.execute('''
			CREATE TABLE announcement_sources (
				source_key TEXT PRIMARY KEY,
				base_url TEXT NOT NULL,
				source_name TEXT NOT NULL,
				source_type TEXT NOT NULL,
				status TEXT NOT NULL,
				last_checked_at TEXT NOT NULL,
				last_success_at TEXT,
				last_error TEXT
			)
		''')
		conn.execute('''
			CREATE TABLE announcements (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				source_key TEXT NOT NULL,
				base_url TEXT NOT NULL,
				external_id TEXT NOT NULL,
				title TEXT NOT NULL DEFAULT '',
				content TEXT NOT NULL,
				published_at TEXT,
				first_seen_at TEXT NOT NULL,
				read_at TEXT,
				UNIQUE (source_key, external_id)
			)
		''')
		conn.execute(
			'''INSERT INTO announcement_sources
			   (source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error)
			   SELECT base_url, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error
			   FROM announcement_sources_v1''',
		)
		conn.execute(
			'''INSERT INTO announcements
			   (id, source_key, base_url, external_id, title, content, published_at, first_seen_at, read_at)
			   SELECT id, base_url, base_url, external_id, title, content, published_at, first_seen_at, read_at
			   FROM announcements_v1''',
		)
		conn.execute('DROP TABLE announcement_sources_v1')
		conn.execute('DROP TABLE announcements_v1')

	@staticmethod
	def _merge_account_announcements(conn: sqlite3.Connection) -> None:
		"""Merge previously downloaded account copies into one record per site and upstream ID."""
		has_account_sources = conn.execute(
			'''SELECT 1 FROM announcement_sources WHERE source_key != base_url
			   UNION ALL
			   SELECT 1 FROM announcements WHERE source_key != base_url LIMIT 1''',
		).fetchone()
		if not has_account_sources:
			return

		# Keep one existing ID and preserve unread copies. A read timestamp can also
		# come from an account's first-scan baseline.
		conn.execute(
			'''WITH duplicates AS (
			       SELECT MIN(id) AS keep_id,
			              CASE WHEN COUNT(read_at) = COUNT(*) THEN MAX(read_at) END AS read_at
			       FROM announcements GROUP BY base_url, external_id HAVING COUNT(*) > 1
			   )
			   UPDATE announcements
			   SET read_at = duplicates.read_at
			   FROM duplicates
			   WHERE announcements.id = duplicates.keep_id''',
		)
		conn.execute(
			'''DELETE FROM announcements
			   WHERE id NOT IN (SELECT MIN(id) FROM announcements GROUP BY base_url, external_id)''',
		)
		conn.execute('UPDATE announcements SET source_key = base_url WHERE source_key != base_url')

		# A feed or an observed missing endpoint is more informative than a failed probe.
		conn.execute(
			'''WITH sources AS (
			       SELECT *,
			              MAX(last_success_at) OVER (PARTITION BY base_url) AS latest_success,
			              ROW_NUMBER() OVER (
			                  PARTITION BY base_url
			                  ORDER BY CASE status WHEN 'success' THEN 0 WHEN 'unsupported' THEN 1 ELSE 2 END,
			                           last_checked_at DESC, source_key
			              ) AS rank
			       FROM announcement_sources
			   )
			   INSERT INTO announcement_sources (
			       source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error
			   )
			   SELECT base_url, base_url, base_url, source_type, status, last_checked_at, latest_success, last_error
			   FROM sources WHERE rank = 1
			   ON CONFLICT(source_key) DO UPDATE SET
			       source_name = excluded.source_name,
			       source_type = excluded.source_type,
			       status = excluded.status,
			       last_checked_at = excluded.last_checked_at,
			       last_success_at = excluded.last_success_at,
			       last_error = excluded.last_error''',
		)
		conn.execute('DELETE FROM announcement_sources WHERE source_key != base_url')

	@staticmethod
	def _align_chat_request_schedules(conn: sqlite3.Connection) -> None:
		"""Repair prior success-based intervals onto the configured midnight cadence."""
		from panel import chatflows
		rows = conn.execute(
			'''SELECT id, base_url, chat_request_last_success_at, chat_request_next_at
			   FROM accounts
			   WHERE chat_request_status = 'success' AND chat_request_last_success_at IS NOT NULL''',
		).fetchall()
		for row in rows:
			if not chatflows.matches_site(row['base_url']):
				continue
			try:
				last_success = datetime.fromisoformat(row['chat_request_last_success_at'])
			except (TypeError, ValueError):
				continue
			next_at = _next_chat_request_slot(last_success)
			if row['chat_request_next_at'] != next_at:
				conn.execute(
					'UPDATE accounts SET chat_request_next_at = ?, updated_at = ? WHERE id = ?',
					(next_at, _now(), row['id']),
				)

	@staticmethod
	def _migrate_v1(conn: sqlite3.Connection) -> None:
		"""provider+custom_domain+cookies+email -> base_url+session+username."""
		from panel.newapi import parse_session

		rows = [dict(r) for r in conn.execute("SELECT * FROM accounts WHERE status != 'removed'")]
		conn.execute('ALTER TABLE accounts RENAME TO accounts_v1')
		conn.executescript(_SCHEMA)
		for row in rows:
			base_url = (row.get('custom_domain') or _LEGACY_SITES.get(row.get('provider'), '')).rstrip('/')
			session = parse_session(row.get('cookies'))
			method = 'password' if row.get('password') else ('session' if session else 'password')
			conn.execute(
				'''INSERT INTO accounts (id, name, base_url, login_method, username, password,
				       session, api_user, enabled, created_at, updated_at)
				   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)''',
				(
					row['id'], row['name'], base_url, method, row.get('email'), row.get('password'),
					session, row.get('api_user'), row.get('created_at') or _now(), _now(),
				),
			)
		conn.execute('DROP TABLE accounts_v1')

	def create(self, *, name: str, base_url: str, **fields) -> Account:
		from panel import ninek
		values = {k: v for k, v in fields.items() if k in _FIELDS}
		values['name'] = name
		values['base_url'] = base_url.rstrip('/')
		if ninek.matches_site(values['base_url']):
			values['chat_request_prompt'] = NINEK_REQUEST_PROMPT
		values.setdefault('login_method', 'password')
		values['enabled'] = int(values.get('enabled', True))
		values['auto_recover'] = int(bool(values.get('auto_recover', False)))
		now = _now()
		columns = ', '.join(values) + ', created_at, updated_at'
		marks = ', '.join('?' * (len(values) + 2))
		with self._conn() as conn:
			cursor = conn.execute(
				f'INSERT INTO accounts ({columns}) VALUES ({marks})',
				(*values.values(), now, now),
			)
			row = conn.execute('SELECT * FROM accounts WHERE id = ?', (cursor.lastrowid,)).fetchone()
			return _to_account(row)

	def get(self, account_id: int) -> Optional[Account]:
		with self._conn() as conn:
			row = conn.execute('SELECT * FROM accounts WHERE id = ?', (account_id,)).fetchone()
			return _to_account(row) if row else None

	def list(self) -> list[Account]:
		with self._conn() as conn:
			return [_to_account(r) for r in conn.execute('SELECT * FROM accounts ORDER BY id')]

	def list_enabled(self) -> list[Account]:
		return [a for a in self.list() if a.enabled and a.base_url]

	@staticmethod
	def _announcement_sites(conn: sqlite3.Connection, account_ids: Optional[set[int]] = None) -> set[str]:
		"""Disabled accounts still own their site's shared announcements."""
		return {
			announcement_source_url(row['base_url'])
			for row in conn.execute("SELECT id, base_url FROM accounts WHERE base_url != ''")
			if account_ids is None or row['id'] in account_ids
		}

	@classmethod
	def _prune_orphaned_sites(cls, conn: sqlite3.Connection) -> None:
		"""Run in the same transaction as the account change or legacy migration."""
		live_sites = cls._announcement_sites(conn)
		model_sites = conn.execute('SELECT base_url FROM model_sources UNION SELECT base_url FROM model_changes')
		orphaned = [(row[0],) for row in model_sites if row[0] not in live_sites]
		if orphaned:
			conn.executemany('DELETE FROM model_changes WHERE base_url = ?', orphaned)
			conn.executemany('DELETE FROM model_sources WHERE base_url = ?', orphaned)
		sites = conn.execute('''
			SELECT source_key, base_url FROM announcement_sources
			UNION SELECT source_key, base_url FROM announcements
		''')
		stale = [
			(row['source_key'],) for row in sites
			if announcement_source_url(row['base_url']) not in live_sites
		]
		if stale:
			conn.executemany('DELETE FROM announcements WHERE source_key = ?', stale)
			conn.executemany('DELETE FROM announcement_sources WHERE source_key = ?', stale)

	def update(self, account_id: int, **fields) -> None:
		from panel import chatflows, stellaisle
		values = {k: v for k, v in fields.items() if k in _FIELDS and v is not None}
		if 'base_url' in values:
			values['base_url'] = str(values['base_url']).rstrip('/')
			if not _luna_pot_origin(values['base_url']):
				values['luna_pot_enabled'] = 0
				values['luna_lasso_enabled'] = 0
		if 'enabled' in values:
			values['enabled'] = int(bool(values['enabled']))
		if 'auto_recover' in values:
			values['auto_recover'] = int(bool(values['auto_recover']))
		if not values:
			return
		with self._conn() as conn:
			if values.keys() & {'base_url', 'username', 'password', 'login_method'}:
				conn.execute('BEGIN IMMEDIATE')
				row = conn.execute(
					'SELECT base_url, username, login_method FROM accounts WHERE id = ?', (account_id,),
				).fetchone()
				if row is None:
					return
				previous = chatflows.gateway_for(row['base_url'])
				base_url = values.get('base_url', row['base_url'])
				current = chatflows.gateway_for(base_url)
				is_stellaisle = stellaisle.matches_site(base_url)
				changed_stellaisle = is_stellaisle != stellaisle.matches_site(row['base_url'])
				if previous != current:
					# A saved model key and its scheduled sends belong to one gateway only.
					values.update(
						chat_request_enabled=0, chat_request_api_key=None, chat_request_model='',
						chat_request_prompt=NINEK_REQUEST_PROMPT if current == chatflows.NINEK else DEFAULT_CHAT_REQUEST_PROMPT,
						chat_request_next_at=DEFAULT_CHAT_REQUEST_FIRST_RUN_AT, chat_request_status='idle',
						chat_request_last_attempt_at=None, chat_request_last_success_at=None,
						chat_request_last_error=None, chat_request_last_response_id=None,
						chat_request_last_model=None, chat_request_last_fallback=0, chat_request_failures=0,
					)
				if changed_stellaisle or (previous != current and chatflows.NINEK in (previous, current)):
					for key in ('password', 'access_token', 'session', 'api_user', 'username'):
						values.setdefault(key, None)
					values.setdefault('auto_recover', 0)
					values.update(last_quota=None, last_run_at=None, last_success=None, last_checked_in=None,
					              last_checkin_unavailable=0, last_skip_reason=None, last_error=None, failures=0)
				elif is_stellaisle and (
					values.get('username', row['username']) != row['username']
					or values.get('login_method', row['login_method']) != row['login_method']
					or values.get('password') == ''
				):
					# A different login needs its own explicit approval for the two declarations.
					values.setdefault('auto_recover', 0)
				if current == chatflows.NINEK and values.get('login_method', row['login_method']) == 'password':
					# A cached dashboard token must not validate a different login.
					if ('password' in values or values.get('username', row['username']) != row['username']
							or row['login_method'] != 'password'):
						values['access_token'] = None
			assignments = ', '.join(f'{k} = ?' for k in values)
			conn.execute(
				f'UPDATE accounts SET {assignments}, updated_at = ? WHERE id = ?',
				(*values.values(), _now(), account_id),
			)
			if 'base_url' in values and values['base_url'] != row['base_url']:
				self._prune_orphaned_sites(conn)
			if values.get('enabled') == 0:
				self._cancel_renewal(conn, account_id)

	@staticmethod
	def _cancel_renewal(conn: sqlite3.Connection, account_id: int) -> None:
		conn.execute(
			"""UPDATE twelvezx_renewals SET renewal_status = 'skipped', renewal_message = '已停用，续期任务已取消'
			   WHERE account_id = ? AND renewal_status = 'running'""", (account_id,),
		)

	@staticmethod
	def _renewal_account_current(conn: sqlite3.Connection, account: Account) -> bool:
		from panel.twelvezx_renewal import matches_site
		return account.enabled and matches_site(account.base_url) and conn.execute(
			'''SELECT 1 FROM accounts WHERE id = ? AND enabled = 1 AND base_url = ?
			   AND username IS ? AND api_user IS ? AND login_method = ?''',
			(account.id, account.base_url, account.username, account.api_user, account.login_method),
		).fetchone() is not None

	def renewal_state(self, account_id: int) -> dict:
		with self._conn() as conn:
			row = conn.execute(
				'''SELECT auto_enabled, next_run_at, last_attempt_at, renewal_status, renewal_message
				   FROM twelvezx_renewals WHERE account_id = ?''', (account_id,),
			).fetchone()
		if row is None:
			return {
				'auto_enabled': False, 'next_run_at': None, 'last_attempt_at': None,
				'renewal_status': 'idle', 'renewal_message': None,
			}
		state = {**row, 'auto_enabled': bool(row['auto_enabled'])}
		# A shutdown can leave a reservation without a receipt. Allow the panel
		# to offer a manual retry, keeping the next automatic slot unchanged.
		if state['renewal_status'] == 'running':
			started = datetime.fromisoformat(state['last_attempt_at'])
			if datetime.now(timezone.utc) - started >= _RENEWAL_TIMEOUT:
				state.update(renewal_status='error', renewal_message='上次续期任务超时，请刷新确认有效期后重试')
		return state

	def set_renewal_enabled(self, account: Account, enabled: bool) -> bool:
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			if not self._renewal_account_current(conn, account):
				return False
			changed = conn.execute(
				'''INSERT INTO twelvezx_renewals (account_id, auto_enabled) VALUES (?, ?)
				   ON CONFLICT(account_id) DO UPDATE SET auto_enabled = excluded.auto_enabled, next_run_at = NULL
				   WHERE auto_enabled != excluded.auto_enabled''', (account.id, int(enabled)),
			)
			if changed.rowcount and not enabled:
				self._cancel_renewal(conn, account.id)
		return True

	def reserve_renewal(self, account: Account, now: datetime, *, manual: bool, interval_s: int) -> Optional[str]:
		"""Claim a due or manual attempt across processes before opening the official page."""
		if now.tzinfo is None:
			now = now.replace(tzinfo=timezone.utc)
		now = now.astimezone(timezone.utc)
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			if not self._renewal_account_current(conn, account):
				return None
			row = conn.execute('SELECT * FROM twelvezx_renewals WHERE account_id = ?', (account.id,)).fetchone()
			auto = bool(row and row['auto_enabled'])
			if not manual and (not auto or (row['next_run_at'] and datetime.fromisoformat(row['next_run_at']) > now)):
				return None
			last = datetime.fromisoformat(row['last_attempt_at']) if row and row['last_attempt_at'] else None
			if last and row['renewal_status'] == 'running' and now - last < _RENEWAL_TIMEOUT:
				return None
			# Consecutive manual clicks can see the same clock value. Never reuse
			# the previous attempt ID after cancellation or completion.
			stamp = (last + timedelta(microseconds=1) if last and last >= now else now).isoformat()
			next_at = (now + timedelta(seconds=interval_s)).isoformat() if auto else None
			conn.execute(
				"""INSERT INTO twelvezx_renewals (account_id, next_run_at, last_attempt_at, renewal_status)
				   VALUES (?, ?, ?, 'running')
				   ON CONFLICT(account_id) DO UPDATE SET next_run_at = excluded.next_run_at,
				       last_attempt_at = excluded.last_attempt_at, renewal_status = 'running', renewal_message = NULL""",
				(account.id, next_at, stamp),
			)
			return stamp

	def finish_renewal(self, account: Account, attempt_at: str, status: str, message: str, *,
					   next_at: Optional[datetime] = None) -> bool:
		"""Accept only local outcome text for the still-active reservation."""
		if status not in ('success', 'partial', 'needs_verification', 'error', 'skipped'):
			raise ValueError('Invalid 12ZX renewal status')
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			if not self._renewal_account_current(conn, account):
				return False
			return conn.execute(
				"""UPDATE twelvezx_renewals SET renewal_status = ?, renewal_message = ?,
				       next_run_at = CASE WHEN auto_enabled THEN COALESCE(?, next_run_at) END
				   WHERE account_id = ? AND last_attempt_at = ? AND renewal_status = 'running'""",
				(status, message[:500], next_at.isoformat() if next_at else None, account.id, attempt_at),
			).rowcount == 1

	def update_lucky_card_settings(
		self,
		account_id: int,
		*,
		enabled: bool,
		title: str,
		content: str,
		auto_draw_enabled: bool = True,
		timezone: str = 'UTC',
	) -> None:
		"""Persist per-account forum opt-in, reusable text, and scheduled draw preference."""
		with self._conn() as conn:
			conn.execute(
				'''UPDATE accounts
				   SET lucky_forum_enabled = ?, lucky_forum_title = ?, lucky_forum_content = ?,
				       lucky_auto_draw_enabled = ?, lucky_timezone = ?, updated_at = ?
				   WHERE id = ?''',
				(int(enabled), title, content, int(auto_draw_enabled), timezone, _now(), account_id),
			)

	def update_chat_request_settings(
		self,
		account_id: int,
		*,
		enabled: bool,
		model: str,
		prompt: str,
		api_key: Optional[str] = None,
		clear_api_key: bool = False,
		expected_base_url: Optional[str] = None,
	) -> bool:
		"""Persist one account's model-request settings without returning its key."""
		from panel import chatflows
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute(
				'''SELECT base_url, access_token, chat_request_api_key, chat_request_enabled, chat_request_next_at
				   FROM accounts WHERE id = ?''', (account_id,),
			).fetchone()
			if row is None or not chatflows.matches_site(row['base_url']):
				return False
			if expected_base_url is not None and row['base_url'] != expected_base_url:
				return False
			if clear_api_key:
				stored_key = ''
			elif api_key and api_key.strip():
				stored_key = api_key.strip()
				chatflows.validate_api_key(stored_key)
			else:
				stored_key = row['chat_request_api_key'] or ''
			if stored_key and stored_key == (row['access_token'] or '').strip():
				raise ValueError('请使用中转站的模型 API Key，官网登录令牌仅用于账号操作')
			if enabled and (not stored_key or not model.strip() or not prompt.strip()):
				raise ValueError('启用自动请求需要 API Key、模型和请求内容')
			if stored_key != (row['chat_request_api_key'] or ''):
				# A different key may see another group. Do not count that as a delisting.
				conn.execute(
					"DELETE FROM model_sources WHERE source_type = 'gateway' AND account_id = ? AND api_key IS NULL",
					(account_id,),
				)
			next_at = row['chat_request_next_at']
			if enabled and not row['chat_request_enabled'] and chatflows.gateway_for(row['base_url']) == chatflows.NINEK:
				# Never bill a fresh opt-in for old schedule slots.
				next_at = _next_chat_request_slot(datetime.now(timezone.utc))
			conn.execute(
				'''UPDATE accounts
				   SET chat_request_enabled = ?, chat_request_api_key = ?, chat_request_model = ?,
				       chat_request_prompt = ?, chat_request_next_at = ?, updated_at = ?
				   WHERE id = ?''',
				(int(bool(enabled)), stored_key or None, model.strip(), prompt.strip(), next_at, _now(), account_id),
			)
		return True

	def reserve_chat_request(self, account_id: int, now: Optional[datetime] = None) -> Optional[Account]:
		"""Atomically reserve one due send so overlapping scheduler ticks cannot duplicate it."""
		from panel import chatflows
		now = now or datetime.now(timezone.utc)
		if now.tzinfo is None:
			now = now.replace(tzinfo=timezone.utc)
		now = now.astimezone(timezone.utc)
		stamp = now.isoformat()
		retry_at = (now + timedelta(minutes=15)).isoformat()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute('SELECT * FROM accounts WHERE id = ?', (account_id,)).fetchone()
			if row is None or not row['enabled'] or not row['chat_request_enabled']:
				return None
			if not chatflows.matches_site(row['base_url']):
				return None
			if not row['chat_request_api_key'] or not row['chat_request_model'] or not row['chat_request_prompt']:
				return None
			try:
				due_at = datetime.fromisoformat(row['chat_request_next_at'] or DEFAULT_CHAT_REQUEST_FIRST_RUN_AT)
			except (ValueError, TypeError):
				due_at = datetime.fromisoformat(DEFAULT_CHAT_REQUEST_FIRST_RUN_AT)
			if due_at.tzinfo is None:
				due_at = due_at.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
			if due_at.astimezone(timezone.utc) > now:
				return None
			conn.execute(
				'''UPDATE accounts SET chat_request_next_at = ?, chat_request_last_attempt_at = ?,
				       chat_request_status = 'pending', chat_request_last_error = NULL, updated_at = ?
				   WHERE id = ?''',
				(retry_at, stamp, stamp, account_id),
			)
			reserved = conn.execute('SELECT * FROM accounts WHERE id = ?', (account_id,)).fetchone()
			return _to_account(reserved)

	def reserve_chat_request_retry(self, account_id: int, now: Optional[datetime] = None) -> Optional[Account]:
		"""Atomically reserve a failed request for an explicit user retry.

		The scheduler's backoff is deliberately bypassed here, while the same
		reservation fields keep a manual click from racing an automatic tick.
		Only a failed request can be retried from the panel. This prevents a second
		billable request from being started after a confirmed success or while the
		previous request is still pending.
		"""
		from panel import chatflows
		now = now or datetime.now(timezone.utc)
		if now.tzinfo is None:
			now = now.replace(tzinfo=timezone.utc)
		now = now.astimezone(timezone.utc)
		stamp = now.isoformat()
		retry_at = (now + timedelta(minutes=15)).isoformat()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute('SELECT * FROM accounts WHERE id = ?', (account_id,)).fetchone()
			if (
				row is None
				or not row['enabled']
				or not row['chat_request_enabled']
				or row['chat_request_status'] != 'failed'
				or not chatflows.matches_site(row['base_url'])
				or not row['chat_request_api_key']
				or not row['chat_request_model']
				or not row['chat_request_prompt']
			):
				return None
			conn.execute(
				'''UPDATE accounts SET chat_request_next_at = ?, chat_request_last_attempt_at = ?,
				       chat_request_status = 'pending', chat_request_last_error = NULL, updated_at = ?
				   WHERE id = ? AND chat_request_status = 'failed' ''',
				(retry_at, stamp, stamp, account_id),
			)
			reserved = conn.execute('SELECT * FROM accounts WHERE id = ?', (account_id,)).fetchone()
			return _to_account(reserved) if reserved and reserved['chat_request_status'] == 'pending' else None

	def record_chat_request_result(
		self,
		account_id: int,
		*,
		success: bool,
		error: Optional[str] = None,
		response_id: Optional[str] = None,
		model: Optional[str] = None,
		fallback_used: bool = False,
		expected_attempt_at: Optional[str] = None,
		now: Optional[datetime] = None,
	) -> None:
		"""Persist the confirmed result and schedule the next send or retry."""
		now = now or datetime.now(timezone.utc)
		if now.tzinfo is None:
			now = now.replace(tzinfo=timezone.utc)
		now = now.astimezone(timezone.utc)
		stamp = now.isoformat()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute(
				'SELECT chat_request_failures, chat_request_last_attempt_at FROM accounts WHERE id = ?', (account_id,),
			).fetchone()
			if row is None or (expected_attempt_at is not None and row['chat_request_last_attempt_at'] != expected_attempt_at):
				return
			if success:
				next_at = _next_chat_request_slot(now)
				conn.execute(
					'''UPDATE accounts SET chat_request_status = 'success', chat_request_last_success_at = ?,
					       chat_request_last_error = NULL, chat_request_last_response_id = ?,
					       chat_request_last_model = ?, chat_request_last_fallback = ?,
					       chat_request_failures = 0, chat_request_next_at = ?, updated_at = ?
					   WHERE id = ?''',
					(stamp, response_id, model, int(fallback_used), next_at, stamp, account_id),
				)
			else:
				failures = int(row['chat_request_failures'] or 0) + 1
				delay_s = min(15 * 60 * (2 ** (failures - 1)), 4 * 60 * 60)
				next_at = (now + timedelta(seconds=delay_s)).isoformat()
				conn.execute(
					'''UPDATE accounts SET chat_request_status = 'failed', chat_request_last_error = ?,
					       chat_request_last_response_id = ?, chat_request_last_model = ?,
					       chat_request_last_fallback = ?, chat_request_failures = ?,
					       chat_request_next_at = ?, updated_at = ?
				   WHERE id = ?''',
					((error or '请求失败')[:500], response_id, model, int(fallback_used), failures, next_at, stamp, account_id),
				)

	def set_luna_pot_enabled(self, account_id: int, enabled: bool) -> bool:
		"""Persist the explicit pool-play opt-in for an account on the Luna origin."""
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute('SELECT base_url FROM accounts WHERE id = ?', (account_id,)).fetchone()
			if row is None or (enabled and not _luna_pot_origin(row['base_url'])):
				return False
			conn.execute(
				'UPDATE accounts SET luna_pot_enabled = ?, updated_at = ? WHERE id = ?',
				(int(bool(enabled)), _now(), account_id),
			)
		return True

	def set_luna_lasso_enabled(self, account_id: int, enabled: bool) -> bool:
		"""Persist the explicit lasso-game opt-in for an account on the Luna origin."""
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute('SELECT base_url FROM accounts WHERE id = ?', (account_id,)).fetchone()
			if row is None or (enabled and not _luna_pot_origin(row['base_url'])):
				return False
			conn.execute(
				'UPDATE accounts SET luna_lasso_enabled = ?, updated_at = ? WHERE id = ?',
				(int(bool(enabled)), _now(), account_id),
			)
		return True

	def reserve_luna_lasso_auto(self, account_id: int, day: str) -> bool:
		"""Reserve one automated lasso run per account and China calendar day."""
		_validate_pot_day(day)
		now = _now()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute(
				'''SELECT base_url, enabled, luna_lasso_enabled, luna_lasso_auto_day
				   FROM accounts WHERE id = ?''',
				(account_id,),
			).fetchone()
			if (
				row is None or not row['enabled'] or not row['luna_lasso_enabled']
				or not _luna_pot_origin(row['base_url']) or row['luna_lasso_auto_day'] == day
			):
				return False
			conn.execute(
				'''UPDATE accounts SET luna_lasso_auto_day = ?, luna_lasso_auto_result = NULL, updated_at = ?
				   WHERE id = ?''',
				(day, now, account_id),
			)
		return True

	def reserve_luna_lasso_retry(
		self, account_id: int, day: str, *, used: int | None, remaining: int,
	) -> bool:
		"""Reserve one explicit retry when the site still reports no used attempts."""
		_validate_pot_day(day)
		if type(used) is not int or used != 0 or type(remaining) is not int or remaining <= 0:
			return False
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute(
				'''SELECT base_url, enabled, luna_lasso_enabled, luna_lasso_auto_day,
				          luna_lasso_auto_result
				   FROM accounts WHERE id = ?''',
				(account_id,),
			).fetchone()
			if (
				row is None or not row['enabled'] or not row['luna_lasso_enabled']
				or not _luna_pot_origin(row['base_url']) or row['luna_lasso_auto_day'] != day
				or not row['luna_lasso_auto_result']
			):
				return False
			try:
				previous = json.loads(row['luna_lasso_auto_result'])
			except (TypeError, ValueError):
				return False
			if not isinstance(previous, dict):
				return False
			retry_count = previous.get('retry_count', 0)
			if (
				not previous.get('error') or previous.get('attempts') != []
				or previous.get('remaining') != remaining
				or type(retry_count) is not int or retry_count >= 1
			):
				return False
			previous['retry_count'] = retry_count + 1
			conn.execute(
				'''UPDATE accounts SET luna_lasso_auto_result = ?, updated_at = ?
				   WHERE id = ? AND luna_lasso_auto_day = ?''',
				(json.dumps(previous, ensure_ascii=False, separators=(',', ':')), _now(), account_id, day),
			)
		return True

	def save_luna_lasso_auto_result(self, account_id: int, day: str, result: dict) -> bool:
		"""Keep the most recent automatic run summary for the panel."""
		_validate_pot_day(day)
		serialized = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
		with self._conn() as conn:
			cursor = conn.execute(
				'''UPDATE accounts SET luna_lasso_auto_result = ?, updated_at = ?
				   WHERE id = ? AND luna_lasso_auto_day = ?''',
				(serialized, _now(), account_id, day),
			)
		return cursor.rowcount > 0

	def luna_lasso_auto_result(self, account_id: int) -> tuple[Optional[str], Optional[dict]]:
		with self._conn() as conn:
			row = conn.execute(
				'SELECT luna_lasso_auto_day, luna_lasso_auto_result FROM accounts WHERE id = ?',
				(account_id,),
			).fetchone()
		if row is None:
			return None, None
		try:
			result = json.loads(row['luna_lasso_auto_result']) if row['luna_lasso_auto_result'] else None
		except (TypeError, ValueError):
			result = None
		return row['luna_lasso_auto_day'], result if isinstance(result, dict) else None

	def reserve_luna_pot(self, account_id: int, day: str) -> bool:
		"""Atomically reserve this account's one pool entry for a China calendar day.

		The unique day row and immediate transaction serialize concurrent scheduler ticks.
		A state read never sets or clears ``attempted_at``. Confirmed manual participation
		also blocks a reservation, even if it was observed before this panel attempted one.
		"""
		_validate_pot_day(day)
		now = _now()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			account = conn.execute(
				'SELECT base_url, enabled, luna_pot_enabled FROM accounts WHERE id = ?', (account_id,),
			).fetchone()
			if account is None or not account['enabled'] or not account['luna_pot_enabled']:
				return False
			origin = _luna_pot_origin(account['base_url'])
			if origin is None:
				return False
			cursor = conn.execute(
				'''INSERT INTO luna_pot_history
				   (account_id, day, origin, attempted_at, participation, result, created_at, updated_at)
				   VALUES (?, ?, ?, ?, 'pending', 'open', ?, ?)
				   ON CONFLICT(account_id, day) DO UPDATE SET attempted_at = excluded.attempted_at,
				       participation = 'pending', message = NULL, updated_at = excluded.updated_at
				   WHERE origin = excluded.origin AND attempted_at IS NULL
				     AND participation IN ('unknown', 'not_joined') AND result = 'open' ''',
				(account_id, day, origin, now, now, now),
			)
			return cursor.rowcount == 1

	def save_luna_pot_round(
		self,
		account_id: int,
		day: str,
		*,
		participation: str,
		result: str,
		prize: Optional[float] = None,
		message: Optional[str] = None,
	) -> bool:
		"""Merge a remote pool read into the durable local record without touching reservation."""
		_validate_pot_day(day)
		if participation not in _LUNA_POT_PARTICIPATION:
			raise ValueError('invalid Luna pool participation state')
		if result not in _LUNA_POT_RESULTS:
			raise ValueError('invalid Luna pool result state')
		if prize is not None and (type(prize) not in (int, float) or not math.isfinite(prize) or prize < 0):
			raise ValueError('invalid Luna pool prize')
		now = _now()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			account = conn.execute('SELECT base_url FROM accounts WHERE id = ?', (account_id,)).fetchone()
			origin = _luna_pot_origin(account['base_url']) if account else None
			if origin is None:
				return False
			row = conn.execute(
				'''SELECT origin, attempted_at, participation, result, prize, message FROM luna_pot_history
				   WHERE account_id = ? AND day = ?''',
				(account_id, day),
			).fetchone()
			if row is None:
				conn.execute(
					'''INSERT INTO luna_pot_history
					   (account_id, day, origin, participation, result, prize, message, created_at, updated_at)
					   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
					(account_id, day, origin, participation, result, prize, message, now, now),
				)
				return True
			if row['origin'] != origin:
				return False

			if row['result'] in _LUNA_POT_TERMINAL_RESULTS:
				if row['result'] != result:
					return True
				if prize is None:
					prize = row['prize']
			if row['participation'] == 'joined' and participation != 'joined':
				# A snapshot collected before entry was confirmed can arrive afterwards.
				if result == 'not_entered':
					return True
				participation = 'joined'
				if result == 'open':
					message = row['message']
			elif row['attempted_at'] and participation in ('unknown', 'not_joined') and result == 'open':
				participation = 'pending'
				if message is None:
					message = row['message']
			conn.execute(
				'''UPDATE luna_pot_history
				   SET participation = ?, result = ?, prize = ?, message = ?, updated_at = ?
				   WHERE account_id = ? AND day = ?''',
				(participation, result, prize, message, now, account_id, day),
			)
			return True

	def luna_pot_rounds(self, account_id: int, day: str) -> tuple[Optional[dict], Optional[dict]]:
		"""Return the requested day and nearest preceding saved day for the active origin."""
		_validate_pot_day(day)
		with self._conn() as conn:
			account = conn.execute('SELECT base_url FROM accounts WHERE id = ?', (account_id,)).fetchone()
			origin = _luna_pot_origin(account['base_url']) if account else None
			if origin is None:
				return None, None
			rows = conn.execute(
				'''SELECT day, participation, result, prize, message FROM luna_pot_history
				   WHERE account_id = ? AND day <= ? AND origin = ? ORDER BY day DESC LIMIT 2''',
				(account_id, day, origin),
			)
			latest = next(rows, None)
			if latest is None:
				return None, None
			if latest['day'] < day:
				return None, dict(latest)
			previous = next(rows, None)
			return dict(latest), dict(previous) if previous else None

	def record_lucky_auto_run(self, account_id: int, *, success: bool) -> None:
		"""Record one scheduled draw attempt independently from check-in history."""
		now = _now()
		with self._conn() as conn:
			conn.execute(
				'''UPDATE accounts
				   SET last_lucky_auto_run_at = ?, last_lucky_auto_success = ?,
				       lucky_auto_failures = CASE WHEN ? THEN 0 ELSE lucky_auto_failures + 1 END,
				       updated_at = ?
				   WHERE id = ?''',
				(now, int(success), int(success), now, account_id),
			)

	def delete(self, account_id: int) -> None:
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			conn.execute('DELETE FROM luna_pot_history WHERE account_id = ?', (account_id,))
			conn.execute('DELETE FROM twelvezx_renewals WHERE account_id = ?', (account_id,))
			conn.execute('DELETE FROM accounts WHERE id = ?', (account_id,))
			self._prune_orphaned_sites(conn)

	def record_result(
		self,
		account_id: int,
		*,
		success: bool,
		checked_in: Optional[bool] = None,
		checkin_unavailable: bool = False,
		skip_reason: Optional[str] = None,
		quota: Optional[float] = None,
		error: Optional[str] = None,
	) -> None:
		"""Store one run's result. An unknown quota keeps the last known one — blanking
		the balance column because a WAF ate one reading is worse than a stale number."""
		now = _now()
		with self._conn() as conn:
			conn.execute(
				'''UPDATE accounts
				   SET last_success = ?, last_checked_in = ?, last_quota = COALESCE(?, last_quota),
				       last_error = ?, last_checkin_unavailable = ?, last_skip_reason = ?,
				       last_run_at = ?, updated_at = ?,
				       failures = CASE WHEN ? THEN 0 ELSE failures + 1 END
				   WHERE id = ?''',
				(
					int(success),
					None if checked_in is None else int(checked_in),
					quota,
					error,
					int(checkin_unavailable),
					skip_reason,
					now,
					now,
					int(success or checkin_unavailable),
					account_id,
				),
			)

	def reset_result(self, account_id: int) -> None:
		"""Forget what the last check-in concluded, without claiming a new one.

		After a credential is renewed by hand — the panel's 浏览器登录 — the stored result
		describes a run made with the *old* credential, and the list went on showing its
		error (「refresh 凭据已失效」) beside an account that had since logged in fine. The
		honest replacement is "nobody could tell us": `last_success` and `last_checked_in`
		back to NULL (the three-valued meaning `App.tsx:statusChip` renders), the error
		cleared, and the consecutive-failure count dropped because a renewed credential is
		exactly what the backoff was waiting on.

		A separate method rather than `update(..., last_error=None)`: `update()` drops None
		on purpose, so a caller cannot blank a column by omission, and that must stay true.
		`last_run_at` and `last_quota` are untouched — no run happened, and the last known
		balance is still the last known balance.
		"""
		with self._conn() as conn:
			conn.execute(
				'''UPDATE accounts SET last_success = NULL, last_checked_in = NULL,
				       last_error = NULL, last_checkin_unavailable = 0, last_skip_reason = NULL,
				       failures = 0, updated_at = ? WHERE id = ?''',
				(_now(), account_id),
			)

	def reserve_action_slot(self, rate_key: str, interval: float) -> float:
		"""Reserve a persistent, ordered send time for a rate-limited site action."""
		if not rate_key or interval <= 0:
			raise ValueError('rate key and positive interval are required')
		now = time.time()
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			row = conn.execute(
				'SELECT next_at FROM action_rate_limits WHERE rate_key = ?', (rate_key,),
			).fetchone()
			send_at = max(now, float(row['next_at']) if row else now)
			conn.execute(
				'''INSERT INTO action_rate_limits (rate_key, next_at) VALUES (?, ?)
				   ON CONFLICT(rate_key) DO UPDATE SET next_at = excluded.next_at''',
				(rate_key, send_at + interval),
			)
		return send_at

	def update_quota(self, account_id: int, quota: float) -> None:
		"""Refresh only the displayed balance without rewriting check-in history."""
		with self._conn() as conn:
			conn.execute(
				'UPDATE accounts SET last_quota = ?, updated_at = ? WHERE id = ?',
				(quota, _now(), account_id),
			)

	def record_lucky_cards(self, account_id: int, cards: list[dict], *, timezone_name: str = 'UTC') -> None:
		"""Accumulate today's confirmed card results for the account."""
		if not cards:
			return
		local_zone = ZoneInfo(timezone_name)
		now_local = datetime.now(local_zone)
		now = _now()
		with self._conn() as conn:
			row = conn.execute(
				'SELECT last_lucky_cards, last_lucky_cards_at FROM accounts WHERE id = ?',
				(account_id,),
			).fetchone()
			previous_cards = []
			same_local_day = False
			if row and row['last_lucky_cards_at']:
				try:
					previous_at = datetime.fromisoformat(row['last_lucky_cards_at'])
					if previous_at.tzinfo is None:
						previous_at = previous_at.replace(tzinfo=timezone.utc)
					same_local_day = previous_at.astimezone(local_zone).date() == now_local.date()
					decoded_cards = json.loads(row['last_lucky_cards'] or '[]')
					if isinstance(decoded_cards, list):
						previous_cards = decoded_cards
				except (TypeError, ValueError):
					pass
			all_cards = previous_cards + cards if same_local_day else cards
			serialized = json.dumps(all_cards, ensure_ascii=False, separators=(',', ':'))
			conn.execute(
				'''UPDATE accounts SET last_lucky_cards = ?, last_lucky_cards_at = ?, updated_at = ?
				   WHERE id = ?''',
				(serialized, now, now, account_id),
			)

	def promo_state(self) -> dict[str, dict]:
		"""Per-card display state, keyed by the card id the manifest gave it."""
		with self._conn() as conn:
			return {r['promo_id']: dict(r) for r in conn.execute('SELECT * FROM promo_state')}

	def model_targets(self) -> dict[str, ModelTarget]:
		"""Group enabled accounts by site in stable order, retaining disabled sites for the UI."""
		with self._conn() as conn:
			conn.execute('BEGIN')
			sources = {r['base_url']: r for r in conn.execute(
				'SELECT base_url, api_key, source_type, account_id, last_checked_at FROM model_sources',
			)}
			sites = {}
			for row in conn.execute("SELECT * FROM accounts WHERE base_url != '' ORDER BY id"):
				url = announcement_source_url(row['base_url'])
				if url not in sites:
					source = sources.get(url)
					sites[url] = ModelTarget(
						url, [], source['api_key'] if source else None, source['source_type'] if source else 'unknown',
						source['account_id'] if source else None, source['last_checked_at'] if source else None,
					)
				if row['enabled']:
					sites[url].accounts.append(_to_account(row))
		return sites

	def set_model_key(self, base_url: str, api_key: Optional[str]) -> bool:
		"""Changing the site-specific key resets only the baseline, never scheduled sends."""
		from panel import chatflows, sub2api_calendar
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			if base_url not in self._announcement_sites(conn):
				return False
			if api_key is not None:
				if not (chatflows.gateway_for(base_url) or sub2api_calendar.is_https_root(base_url)):
					raise ValueError('请使用站点的 HTTPS 根地址配置监测 Key')
				api_key = api_key.strip()
				chatflows.validate_api_key(api_key)
				if conn.execute(
					'SELECT 1 FROM accounts WHERE ? IN (trim(access_token), trim(session), password) LIMIT 1',
					(api_key,),
				).fetchone():
					raise ValueError('请使用模型 API Key，不能使用官网登录凭据')
			current = conn.execute('SELECT api_key FROM model_sources WHERE base_url = ?', (base_url,)).fetchone()
			if (current['api_key'] if current else None) != api_key:
				conn.execute('DELETE FROM model_sources WHERE base_url = ?', (base_url,))
				if api_key:
					conn.execute("INSERT INTO model_sources (base_url, api_key, source_type) VALUES (?, ?, 'custom')",
					             (base_url, api_key))
			return True

	def save_model_scan(
		self, target: ModelTarget, source_type: str, status: str, *,
		models: tuple[str, ...] = (), account_id: Optional[int] = None, error: Optional[str] = None,
	) -> Optional[int]:
		"""Compare only like-for-like successful catalogs. Return None for a superseded poll."""
		url = target.base_url
		now = _now()
		changed = 0
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			old = conn.execute('SELECT * FROM model_sources WHERE base_url = ?', (url,)).fetchone()
			if (old['api_key'] if old else None) != target.api_key or (
				old['last_checked_at'] if old else None
			) != target.last_checked_at:
				return None
			# The chosen account must still be enabled at this site after the network wait.
			owner = next((a for a in target.accounts if a.id == account_id), None) if account_id else target.accounts[0]
			row = conn.execute(
				'SELECT base_url, chat_request_api_key FROM accounts WHERE id = ? AND enabled = 1', (owner.id,),
			).fetchone() if owner else None
			if not row or announcement_source_url(row['base_url']) != url:
				return None
			if source_type == 'gateway' and row['chat_request_api_key'] != owner.chat_request_api_key:
				return None
			if status != 'success':
				# Keep the source and timestamp attached to the last usable list.
				conn.execute(
					'''INSERT INTO model_sources (base_url, source_type, account_id, status, last_checked_at, last_error)
					   VALUES (?, ?, ?, ?, ?, ?)
					   ON CONFLICT(base_url) DO UPDATE SET status = excluded.status,
					       last_checked_at = excluded.last_checked_at, last_error = excluded.last_error''',
					(url, source_type, account_id, status, now, error),
				)
				return 0
			if not models:
				raise ValueError('A successful model scan must contain a valid catalog')
			current = set(models)
			if old and old['last_success_at'] and old['source_type'] == source_type and old['account_id'] == account_id:
				previous = set(json.loads(old['models']))
				if current != previous:
					conn.execute(
						'''INSERT INTO model_changes (base_url, source_type, added, removed, detected_at)
						   VALUES (?, ?, ?, ?, ?)''',
						(url, source_type, json.dumps(sorted(current - previous)), json.dumps(sorted(previous - current)), now),
					)
					changed = 1
			conn.execute(
				'''INSERT INTO model_sources (base_url, source_type, account_id, status, models, last_checked_at, last_success_at)
				   VALUES (?, ?, ?, 'success', ?, ?, ?)
				   ON CONFLICT(base_url) DO UPDATE SET source_type = excluded.source_type,
				       account_id = excluded.account_id, status = 'success', models = excluded.models,
				       last_checked_at = excluded.last_checked_at, last_success_at = excluded.last_success_at, last_error = NULL''',
				(url, source_type, account_id, json.dumps(sorted(current)), now, now),
			)
		return changed

	def model_snapshot(self) -> dict:
		"""Only local, non-secret fields. Show newly added sites even before the next poll."""
		with self._conn() as conn:
			conn.execute('BEGIN')
			enabled = {}
			for row in conn.execute("SELECT base_url, enabled FROM accounts WHERE base_url != '' ORDER BY id"):
				url = announcement_source_url(row['base_url'])
				enabled[url] = enabled.get(url, False) or bool(row['enabled'])
			saved = {r['base_url']: dict(r) for r in conn.execute(
				'''SELECT s.base_url, s.source_type, s.status, s.models, s.last_checked_at, s.last_success_at,
				          s.last_error, s.api_key IS NOT NULL AS has_custom_key, a.name AS account_name, a.base_url AS account_url
				   FROM model_sources s LEFT JOIN accounts a ON s.account_id = a.id''',
			)}
			items = [dict(r) for r in conn.execute(
				'''SELECT id, base_url, source_type, added, removed, detected_at, read_at IS NOT NULL AS is_read
				   FROM model_changes WHERE read_at IS NULL OR id IN
				   (SELECT id FROM model_changes ORDER BY id DESC LIMIT 100) ORDER BY id DESC''',
			)]
		sources = []
		for url, active in enabled.items():
			source = saved.get(url) or dict(
				base_url=url, source_type='unknown', status='pending', models='[]', last_checked_at=None,
				last_success_at=None, last_error=None, has_custom_key=False, account_name=None,
			)
			source['models'] = json.loads(source['models'])
			source['has_custom_key'] = bool(source['has_custom_key'])
			owner_url = source.pop('account_url', None)
			if owner_url and announcement_source_url(owner_url) != url:
				source['account_name'] = None
			if not active:
				source.update(status='disabled', last_error=None)
			sources.append(source)
		for item in items:
			item.update(added=json.loads(item['added']), removed=json.loads(item['removed']), is_read=bool(item['is_read']))
		return {'sources': sources, 'items': items, 'unread_count': sum(not i['is_read'] for i in items)}

	def mark_model_changes_read(self, change_id: Optional[int] = None) -> int:
		with self._conn() as conn:
			if change_id is None:
				return conn.execute('UPDATE model_changes SET read_at = ? WHERE read_at IS NULL', (_now(),)).rowcount
			return conn.execute(
				'UPDATE model_changes SET read_at = COALESCE(read_at, ?) WHERE id = ?', (_now(), change_id),
			).rowcount

	def save_announcement_scan(
		self,
		base_url: str,
		source_name: str,
		source_type: str,
		announcements: list[dict],
		*,
		polled_ids: Optional[set[int]] = None,
	) -> Optional[int]:
		"""Return newly unread count, or None if the polled accounts left the site."""
		now = _now()
		new_count = 0
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			# A slow poll must not recreate a deleted site's feed, even if a new
			# account was added at the same URL before this response arrived.
			if polled_ids is not None and base_url not in self._announcement_sites(conn, polled_ids):
				return None
			source = conn.execute(
				'SELECT last_success_at FROM announcement_sources WHERE source_key = ?', (base_url,),
			).fetchone()
			first_scan = source is None or source['last_success_at'] is None
			for item in announcements:
				external_id = str(item.get('external_id') or '').strip()
				content = str(item.get('content') or '').strip()
				if not external_id or not content:
					continue
				title = str(item.get('title') or '')
				published_at = item.get('published_at')
				silent = item.get('notify') is False
				cursor = conn.execute(
					'''INSERT INTO announcements
					   (source_key, base_url, external_id, title, content, published_at, first_seen_at, read_at)
					   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
					   ON CONFLICT(source_key, external_id) DO NOTHING''',
					(
						base_url, base_url, external_id, title, content, published_at, now,
						now if first_scan or silent else None,
					),
				)
				if cursor.rowcount:
					new_count += int(not first_scan and not silent)
				else:
					conn.execute(
						'''UPDATE announcements SET title = ?, content = ?, published_at = ?,
						       read_at = COALESCE(read_at, ?)
						   WHERE source_key = ? AND external_id = ?''',
						(title, content, published_at, now if silent else None, base_url, external_id),
					)
			conn.execute(
				'''INSERT INTO announcement_sources
				   (source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error)
				   VALUES (?, ?, ?, ?, 'success', ?, ?, NULL)
				   ON CONFLICT(source_key) DO UPDATE SET
				       base_url = excluded.base_url,
				       source_name = excluded.source_name,
				       source_type = excluded.source_type,
				       status = 'success',
				       last_checked_at = excluded.last_checked_at,
				       last_success_at = excluded.last_success_at,
				       last_error = NULL''',
				(base_url, base_url, source_name, source_type, now, now),
			)
		return new_count

	def record_announcement_source(
		self,
		base_url: str,
		source_name: str,
		source_type: str,
		status: str,
		error: Optional[str],
		*,
		polled_ids: Optional[set[int]] = None,
	) -> bool:
		"""Save a failed or unsupported poll without losing the last successful timestamp."""
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			if polled_ids is not None and base_url not in self._announcement_sites(conn, polled_ids):
				return False
			conn.execute(
				'''INSERT INTO announcement_sources
				   (source_key, base_url, source_name, source_type, status, last_checked_at, last_success_at, last_error)
				   VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
				   ON CONFLICT(source_key) DO UPDATE SET
				       base_url = excluded.base_url,
				       source_name = excluded.source_name,
				       source_type = excluded.source_type,
				       status = excluded.status,
				       last_checked_at = excluded.last_checked_at,
				       last_error = excluded.last_error''',
				(base_url, base_url, source_name, source_type, status, _now(), error),
			)
			return True

	def announcement_snapshot(self, limit: int = 100) -> dict:
		"""Read persisted notification cards and per-site polling status."""
		limit = max(1, min(int(limit), 500))
		with self._conn() as conn:
			conn.execute('BEGIN IMMEDIATE')
			self._prune_orphaned_sites(conn)
			unread_count = conn.execute(
				'SELECT COUNT(*) FROM announcements WHERE read_at IS NULL',
			).fetchone()[0]
			items = [dict(row) for row in conn.execute(
				'''SELECT a.id, a.base_url, s.source_name, s.source_type, a.external_id,
				          a.title, a.content, a.published_at, a.first_seen_at, a.read_at
				   FROM announcements AS a
				   LEFT JOIN announcement_sources AS s ON s.source_key = a.source_key
				   ORDER BY a.id DESC LIMIT ?''',
				(limit,),
			)]
			sources = [dict(row) for row in conn.execute(
				'''SELECT source_key, base_url, source_name, source_type, status,
				          last_checked_at, last_success_at, last_error
				   FROM announcement_sources ORDER BY source_name, base_url''',
			)]
		for item in items:
			item['is_read'] = item.pop('read_at') is not None
		return {'items': items, 'unread_count': unread_count, 'sources': sources}

	def mark_announcement_read(self, announcement_id: int) -> bool:
		with self._conn() as conn:
			cursor = conn.execute(
				'UPDATE announcements SET read_at = COALESCE(read_at, ?) WHERE id = ?',
				(_now(), announcement_id),
			)
		return cursor.rowcount > 0

	def mark_all_announcements_read(self) -> int:
		with self._conn() as conn:
			cursor = conn.execute(
				'UPDATE announcements SET read_at = ? WHERE read_at IS NULL', (_now(),),
			)
		return cursor.rowcount

	def promo_seen(self, promo_id: str) -> None:
		"""Record one impression. UPSERT rather than read-modify-write, and `first_seen_at`
		is written only by the INSERT — it answers "since when has this been offered", which
		a later show must not move."""
		now = _now()
		with self._conn() as conn:
			conn.execute(
				'''INSERT INTO promo_state (promo_id, first_seen_at, last_shown_at, shows)
				   VALUES (?, ?, ?, 1)
				   ON CONFLICT(promo_id) DO UPDATE
				   SET shows = shows + 1, last_shown_at = excluded.last_shown_at''',
				(promo_id, now, now),
			)

	def promo_dismiss(self, promo_id: str) -> None:
		"""The user closed this card. The cooldown is measured from `dismissed_at` and doubled
		per `dismissals`, so the count has to be the running total and not a flag."""
		now = _now()
		with self._conn() as conn:
			conn.execute(
				'''INSERT INTO promo_state (promo_id, first_seen_at, dismissed_at, dismissals)
				   VALUES (?, ?, ?, 1)
				   ON CONFLICT(promo_id) DO UPDATE
				   SET dismissed_at = excluded.dismissed_at, dismissals = promo_state.dismissals + 1''',
				(promo_id, now, now),
			)
