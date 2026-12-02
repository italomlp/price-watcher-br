from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Optional

from price_watcher.models import (
    AlertRecord,
    CheckStatus,
    DiscoveredUrl,
    DomainHealth,
    SnapshotRecord,
    WatchCreate,
    WatchItem,
    WatchMode,
    utcnow,
)
from price_watcher.parser import extract_domain


def _dt_to_str(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _str_to_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _dec_to_str(val: Optional[Decimal]) -> Optional[str]:
    return str(val) if val is not None else None


def _str_to_dec(raw: Optional[str]) -> Optional[Decimal]:
    return Decimal(raw) if raw not in (None, "") else None


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    query_or_url TEXT NOT NULL,
    ean TEXT,
    target_price TEXT NOT NULL,
    min_price TEXT,
    include_keywords TEXT NOT NULL DEFAULT '[]',
    exclude_keywords TEXT NOT NULL DEFAULT '[]',
    allowed_stores TEXT NOT NULL DEFAULT '[]',
    blocked_stores TEXT NOT NULL DEFAULT '[]',
    interval_minutes INTEGER NOT NULL DEFAULT 10,
    discovery_interval_minutes INTEGER NOT NULL DEFAULT 180,
    cooldown_hours INTEGER NOT NULL DEFAULT 12,
    auto_track_discovered_urls INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked_at TEXT,
    last_discovered_at TEXT,
    last_price TEXT,
    last_store TEXT,
    last_url TEXT,
    last_status TEXT,
    last_error TEXT,
    lowest_price TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discovered_urls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    pinned INTEGER NOT NULL DEFAULT 0,
    last_price TEXT,
    last_status TEXT,
    last_checked_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(watch_id, url),
    FOREIGN KEY(watch_id) REFERENCES watches(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER NOT NULL,
    price TEXT,
    store TEXT,
    title TEXT,
    url TEXT,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    error_message TEXT,
    checked_at TEXT NOT NULL,
    FOREIGN KEY(watch_id) REFERENCES watches(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_snapshots_watch_time ON snapshots(watch_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER NOT NULL,
    alert_type TEXT NOT NULL,
    price TEXT,
    store TEXT,
    url TEXT,
    message TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    FOREIGN KEY(watch_id) REFERENCES watches(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_alerts_watch_time ON alerts(watch_id, sent_at DESC);

CREATE TABLE IF NOT EXISTS domain_health (
    domain TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT 'OK',
    last_error TEXT,
    backoff_until TEXT,
    updated_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA_SQL)

    def _row_to_watch(self, row: sqlite3.Row) -> WatchItem:
        return WatchItem(
            id=row["id"],
            name=row["name"],
            mode=WatchMode(row["mode"]),
            query_or_url=row["query_or_url"],
            ean=row["ean"],
            target_price=Decimal(row["target_price"]),
            min_price=_str_to_dec(row["min_price"]),
            include_keywords=json.loads(row["include_keywords"]),
            exclude_keywords=json.loads(row["exclude_keywords"]),
            allowed_stores=json.loads(row["allowed_stores"]),
            blocked_stores=json.loads(row["blocked_stores"]),
            interval_minutes=row["interval_minutes"],
            discovery_interval_minutes=row["discovery_interval_minutes"],
            cooldown_hours=row["cooldown_hours"],
            auto_track_discovered_urls=bool(row["auto_track_discovered_urls"]),
            enabled=bool(row["enabled"]),
            last_checked_at=_str_to_dt(row["last_checked_at"]),
            last_discovered_at=_str_to_dt(row["last_discovered_at"]),
            last_price=_str_to_dec(row["last_price"]),
            last_store=row["last_store"],
            last_url=row["last_url"],
            last_status=CheckStatus(row["last_status"]) if row["last_status"] else None,
            last_error=row["last_error"],
            lowest_price=_str_to_dec(row["lowest_price"]),
            created_at=_str_to_dt(row["created_at"]) or utcnow(),
        )

    def create_watch(self, data: WatchCreate) -> WatchItem:
        now = _dt_to_str(utcnow())
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO watches (
                    name, mode, query_or_url, ean, target_price, min_price,
                    include_keywords, exclude_keywords, allowed_stores, blocked_stores,
                    interval_minutes, discovery_interval_minutes, cooldown_hours,
                    auto_track_discovered_urls, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.name,
                    data.mode.value,
                    data.query_or_url,
                    data.ean,
                    _dec_to_str(data.target_price),
                    _dec_to_str(data.min_price),
                    json.dumps(data.include_keywords),
                    json.dumps(data.exclude_keywords),
                    json.dumps(data.allowed_stores),
                    json.dumps(data.blocked_stores),
                    data.interval_minutes,
                    data.discovery_interval_minutes,
                    data.cooldown_hours,
                    int(data.auto_track_discovered_urls),
                    int(data.enabled),
                    now,
                ),
            )
            watch_id = cur.lastrowid
            row = conn.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()
            assert row is not None
            return self._row_to_watch(row)

    def seed_watches_from_config(self, watches: list[WatchCreate]) -> int:
        """Insere watches do config.yaml caso ainda não existam com mesmo modo + query_or_url."""
        added = 0
        with self._conn() as conn:
            existing = {
                (r["mode"], r["query_or_url"])
                for r in conn.execute("SELECT mode, query_or_url FROM watches").fetchall()
            }
        for w in watches:
            key = (w.mode.value, w.query_or_url)
            if key not in existing:
                self.create_watch(w)
                existing.add(key)
                added += 1
        return added

    def list_watches(self, only_enabled: bool = False) -> list[WatchItem]:
        sql = "SELECT * FROM watches"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id ASC"
        with self._conn() as conn:
            rows = conn.execute(sql).fetchall()
            return [self._row_to_watch(r) for r in rows]

    def get_watch(self, watch_id: int) -> Optional[WatchItem]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()
            return self._row_to_watch(row) if row else None

    def set_watch_enabled(self, watch_id: int, enabled: bool) -> Optional[WatchItem]:
        with self._conn() as conn:
            conn.execute(
                "UPDATE watches SET enabled = ? WHERE id = ?", (int(enabled), watch_id)
            )
            row = conn.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()
            return self._row_to_watch(row) if row else None

    def delete_watch(self, watch_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM watches WHERE id = ?", (watch_id,))
            return cur.rowcount > 0

    def update_watch_check_state(
        self,
        watch_id: int,
        status: CheckStatus,
        price: Optional[Decimal] = None,
        store: Optional[str] = None,
        url: Optional[str] = None,
        error: Optional[str] = None,
        discovered: bool = False,
    ) -> None:
        now = _dt_to_str(utcnow())
        with self._conn() as conn:
            row = conn.execute(
                "SELECT lowest_price FROM watches WHERE id = ?", (watch_id,)
            ).fetchone()
            if not row:
                return
            current_lowest = _str_to_dec(row["lowest_price"])
            new_lowest = current_lowest
            if price is not None and (current_lowest is None or price < current_lowest):
                new_lowest = price

            if price is not None:
                conn.execute(
                    """
                    UPDATE watches
                    SET last_checked_at = ?,
                        last_discovered_at = CASE WHEN ? THEN ? ELSE last_discovered_at END,
                        last_price = ?,
                        last_store = ?,
                        last_url = ?,
                        last_status = ?,
                        last_error = ?,
                        lowest_price = ?
                    WHERE id = ?
                    """,
                    (
                        now,
                        int(discovered),
                        now,
                        _dec_to_str(price),
                        store,
                        url,
                        status.value,
                        error,
                        _dec_to_str(new_lowest),
                        watch_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE watches
                    SET last_checked_at = ?,
                        last_discovered_at = CASE WHEN ? THEN ? ELSE last_discovered_at END,
                        last_status = ?,
                        last_error = ?
                    WHERE id = ?
                    """,
                    (now, int(discovered), now, status.value, error, watch_id),
                )

    # --- Discovered URLs ---

    def upsert_discovered_url(
        self, watch_id: int, url: str, title: Optional[str] = None
    ) -> DiscoveredUrl:
        domain = extract_domain(url)
        now = _dt_to_str(utcnow())
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO discovered_urls (watch_id, url, domain, title, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(watch_id, url) DO UPDATE SET
                    title = COALESCE(excluded.title, discovered_urls.title)
                """,
                (watch_id, url, domain, title, now),
            )
            row = conn.execute(
                "SELECT * FROM discovered_urls WHERE watch_id = ? AND url = ?",
                (watch_id, url),
            ).fetchone()
            assert row is not None
            return self._row_to_discovered(row)

    def list_discovered_urls(
        self, watch_id: int, only_enabled: bool = False
    ) -> list[DiscoveredUrl]:
        sql = "SELECT * FROM discovered_urls WHERE watch_id = ?"
        if only_enabled:
            sql += " AND enabled = 1"
        sql += (
            " ORDER BY pinned DESC, "
            "CASE last_status "
            "WHEN 'OK' THEN 0 "
            "WHEN 'OUT_OF_STOCK' THEN 1 "
            "WHEN 'BLOCKED' THEN 3 "
            "WHEN 'PARSE_ERROR' THEN 4 "
            "WHEN 'ERROR' THEN 4 "
            "ELSE 2 END ASC, "
            "id ASC"
        )
        with self._conn() as conn:
            rows = conn.execute(sql, (watch_id,)).fetchall()
            return [self._row_to_discovered(r) for r in rows]

    def prune_unpinned_discovered_urls(self, watch_id: int, keep_urls: set[str]) -> int:
        """Remove URLs descobertas não-fixadas que não pertencem ao conjunto recém-descoberto."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, url FROM discovered_urls WHERE watch_id = ? AND pinned = 0",
                (watch_id,),
            ).fetchall()
            to_delete = [r["id"] for r in rows if r["url"] not in keep_urls]
            if not to_delete:
                return 0
            placeholders = ",".join("?" for _ in to_delete)
            cur = conn.execute(
                f"DELETE FROM discovered_urls WHERE id IN ({placeholders})",
                to_delete,
            )
            return cur.rowcount

    def update_discovered_url_result(
        self,
        discovered_id: int,
        status: CheckStatus,
        price: Optional[Decimal] = None,
        title: Optional[str] = None,
        clear_price: bool = False,
    ) -> None:
        now = _dt_to_str(utcnow())
        with self._conn() as conn:
            if clear_price:
                conn.execute(
                    """
                    UPDATE discovered_urls
                    SET last_status = ?,
                        last_price = NULL,
                        title = COALESCE(?, title),
                        last_checked_at = ?
                    WHERE id = ?
                    """,
                    (status.value, title, now, discovered_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE discovered_urls
                    SET last_status = ?,
                        last_price = COALESCE(?, last_price),
                        title = COALESCE(?, title),
                        last_checked_at = ?
                    WHERE id = ?
                    """,
                    (status.value, _dec_to_str(price), title, now, discovered_id),
                )

    def toggle_discovered_url(
        self, discovered_id: int, enabled: Optional[bool] = None, pinned: Optional[bool] = None
    ) -> Optional[DiscoveredUrl]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM discovered_urls WHERE id = ?", (discovered_id,)
            ).fetchone()
            if not row:
                return None
            new_enabled = int(enabled) if enabled is not None else row["enabled"]
            new_pinned = int(pinned) if pinned is not None else row["pinned"]
            conn.execute(
                "UPDATE discovered_urls SET enabled = ?, pinned = ? WHERE id = ?",
                (new_enabled, new_pinned, discovered_id),
            )
            updated = conn.execute(
                "SELECT * FROM discovered_urls WHERE id = ?", (discovered_id,)
            ).fetchone()
            assert updated is not None
            return self._row_to_discovered(updated)

    def _row_to_discovered(self, row: sqlite3.Row) -> DiscoveredUrl:
        return DiscoveredUrl(
            id=row["id"],
            watch_id=row["watch_id"],
            url=row["url"],
            domain=row["domain"],
            title=row["title"],
            enabled=bool(row["enabled"]),
            pinned=bool(row["pinned"]),
            last_price=_str_to_dec(row["last_price"]),
            last_status=CheckStatus(row["last_status"]) if row["last_status"] else None,
            last_checked_at=_str_to_dt(row["last_checked_at"]),
            created_at=_str_to_dt(row["created_at"]) or utcnow(),
        )

    # --- Snapshots ---

    def record_snapshot(
        self,
        watch_id: int,
        provider: str,
        status: CheckStatus,
        price: Optional[Decimal] = None,
        store: Optional[str] = None,
        title: Optional[str] = None,
        url: Optional[str] = None,
        in_stock: bool = True,
        error_message: Optional[str] = None,
    ) -> SnapshotRecord:
        now = utcnow()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO snapshots (
                    watch_id, price, store, title, url, provider, status,
                    in_stock, error_message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watch_id,
                    _dec_to_str(price),
                    store,
                    title,
                    url,
                    provider,
                    status.value,
                    int(in_stock),
                    error_message,
                    _dt_to_str(now),
                ),
            )
            snap_id = cur.lastrowid
            assert snap_id is not None
            return SnapshotRecord(
                id=snap_id,
                watch_id=watch_id,
                price=price,
                store=store,
                title=title,
                url=url,
                provider=provider,
                status=status,
                in_stock=in_stock,
                error_message=error_message,
                checked_at=now,
            )

    def list_snapshots(self, watch_id: int, limit: int = 50) -> list[SnapshotRecord]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshots WHERE watch_id = ? ORDER BY id DESC LIMIT ?",
                (watch_id, limit),
            ).fetchall()
            return [
                SnapshotRecord(
                    id=r["id"],
                    watch_id=r["watch_id"],
                    price=_str_to_dec(r["price"]),
                    store=r["store"],
                    title=r["title"],
                    url=r["url"],
                    provider=r["provider"],
                    status=CheckStatus(r["status"]),
                    in_stock=bool(r["in_stock"]),
                    error_message=r["error_message"],
                    checked_at=_str_to_dt(r["checked_at"]) or utcnow(),
                )
                for r in rows
            ]

    # --- Alerts ---

    def record_alert(
        self,
        watch_id: int,
        alert_type: str,
        message: str,
        price: Optional[Decimal] = None,
        store: Optional[str] = None,
        url: Optional[str] = None,
    ) -> AlertRecord:
        now = utcnow()
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts (watch_id, alert_type, price, store, url, message, sent_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watch_id,
                    alert_type,
                    _dec_to_str(price),
                    store,
                    url,
                    message,
                    _dt_to_str(now),
                ),
            )
            alert_id = cur.lastrowid
            assert alert_id is not None
            return AlertRecord(
                id=alert_id,
                watch_id=watch_id,
                alert_type=alert_type,
                price=price,
                store=store,
                url=url,
                message=message,
                sent_at=now,
            )

    def get_last_alert(self, watch_id: int, alert_type: str = "price_target") -> Optional[AlertRecord]:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT * FROM alerts
                WHERE watch_id = ? AND alert_type = ?
                ORDER BY id DESC LIMIT 1
                """,
                (watch_id, alert_type),
            ).fetchone()
            if not row:
                return None
            return AlertRecord(
                id=row["id"],
                watch_id=row["watch_id"],
                alert_type=row["alert_type"],
                price=_str_to_dec(row["price"]),
                store=row["store"],
                url=row["url"],
                message=row["message"],
                sent_at=_str_to_dt(row["sent_at"]) or utcnow(),
            )

    # --- Domain Health & Backoff ---

    def get_domain_health(self, domain: str) -> Optional[DomainHealth]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM domain_health WHERE domain = ?", (domain.lower(),)
            ).fetchone()
            if not row:
                return None
            return DomainHealth(
                domain=row["domain"],
                consecutive_failures=row["consecutive_failures"],
                last_status=CheckStatus(row["last_status"]),
                last_error=row["last_error"],
                backoff_until=_str_to_dt(row["backoff_until"]),
                updated_at=_str_to_dt(row["updated_at"]) or utcnow(),
            )

    def list_domain_health(self) -> list[DomainHealth]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM domain_health ORDER BY consecutive_failures DESC, domain ASC"
            ).fetchall()
            return [
                DomainHealth(
                    domain=r["domain"],
                    consecutive_failures=r["consecutive_failures"],
                    last_status=CheckStatus(r["last_status"]),
                    last_error=r["last_error"],
                    backoff_until=_str_to_dt(r["backoff_until"]),
                    updated_at=_str_to_dt(r["updated_at"]) or utcnow(),
                )
                for r in rows
            ]

    def record_domain_success(self, domain: str) -> None:
        now = _dt_to_str(utcnow())
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO domain_health (domain, consecutive_failures, last_status, last_error, backoff_until, updated_at)
                VALUES (?, 0, 'OK', NULL, NULL, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    consecutive_failures = 0,
                    last_status = 'OK',
                    last_error = NULL,
                    backoff_until = NULL,
                    updated_at = excluded.updated_at
                """,
                (domain.lower(), now),
            )

    def record_domain_failure(
        self,
        domain: str,
        status: CheckStatus,
        error: Optional[str] = None,
        base_backoff_minutes: int = 15,
    ) -> DomainHealth:
        now = utcnow()
        current = self.get_domain_health(domain)
        failures = (current.consecutive_failures if current else 0) + 1
        # Backoff exponencial limitado a 6 horas (15m, 30m, 60m, 120m, 240m, 360m)
        backoff_mins = min(base_backoff_minutes * (2 ** (failures - 1)), 360)
        backoff_until = (
            now + timedelta(minutes=backoff_mins)
            if status in (CheckStatus.BLOCKED, CheckStatus.ERROR)
            else None
        )

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO domain_health (domain, consecutive_failures, last_status, last_error, backoff_until, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    consecutive_failures = excluded.consecutive_failures,
                    last_status = excluded.last_status,
                    last_error = excluded.last_error,
                    backoff_until = excluded.backoff_until,
                    updated_at = excluded.updated_at
                """,
                (
                    domain.lower(),
                    failures,
                    status.value,
                    error,
                    _dt_to_str(backoff_until),
                    _dt_to_str(now),
                ),
            )
        return DomainHealth(
            domain=domain.lower(),
            consecutive_failures=failures,
            last_status=status,
            last_error=error,
            backoff_until=backoff_until,
            updated_at=now,
        )
