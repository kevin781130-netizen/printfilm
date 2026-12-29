"""Per-job FL2VA route events in SQLite, with UTC calendar-day queries.

Coexists with fl2va_route_log.RouteLog (JSONL dispatch log); different API, different name.
"""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


class RouteDayLog:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS route_events ("
                "id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, "
                "occurred_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS route_events_job ON route_events(job_id, occurred_at)")
            db.execute("CREATE INDEX IF NOT EXISTS route_events_date ON route_events(occurred_at)")

    def append(self, job_id: str, event: dict[str, Any], *, at: datetime | None = None) -> None:
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        timestamp = at if at is not None else datetime.now(timezone.utc)
        if timestamp.utcoffset() is None:
            raise ValueError("route event timestamp must include a timezone")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO route_events (job_id, occurred_at, payload) VALUES (?, ?, ?)",
                (job_id, timestamp.astimezone(timezone.utc).isoformat(), json.dumps(event, allow_nan=False)),
            )

    def query(self, *, job_id: str | None = None, date: date | None = None) -> list[dict[str, Any]]:
        filters, params = [], []
        if job_id is not None:
            filters.append("job_id = ?")
            params.append(job_id)
        if date is not None:
            filters.append("occurred_at >= ? AND occurred_at < ?")
            params.extend((date.isoformat(), (date + timedelta(days=1)).isoformat()))
        where = " WHERE " + " AND ".join(filters) if filters else ""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT job_id, occurred_at, payload FROM route_events" + where + " ORDER BY id", params
            ).fetchall()
        return [{**json.loads(payload), "job_id": job, "occurred_at": at} for job, at, payload in rows]
