"""Paginated API ingestion with validation, bounded retries and atomic database writes."""
from __future__ import annotations
import json
from contextlib import closing
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import dataclass, asdict
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

MAX_BODY = 2 * 1024 * 1024

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def origin(url):
    p = urlsplit(url)
    if p.username or p.password or p.fragment or not p.hostname:
        raise ValueError("URL must not contain credentials or fragments")
    if p.scheme not in ("http", "https"):
        raise ValueError("Use an HTTP(S) source")
    if p.scheme == "http" and p.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("HTTP is allowed only for local demonstrations; use HTTPS for remote APIs")
    return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)

class ApiClient:
    def __init__(self, source, token=None, sleep=time.sleep, max_pages=100):
        self.source, self.allowed_origin = source, origin(source)
        self.token, self.sleep, self.max_pages = token, sleep, max_pages
        self.opener = build_opener(NoRedirect())

    def page(self, url):
        if origin(url) != self.allowed_origin:
            raise ValueError("Pagination cannot leave the source origin")
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(3):
            try:
                with self.opener.open(Request(url, headers=headers), timeout=15) as response:
                    raw = response.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise ValueError("API page exceeds 2 MiB")
                data = json.loads(raw)
                if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                    raise ValueError("API page must contain an items array")
                return data
            except HTTPError as error:
                retry = error.code == 429 or 500 <= error.code <= 599
                if not retry or attempt == 2:
                    raise ValueError(f"API returned HTTP {error.code}") from error
                wait = error.headers.get("Retry-After", "")
                delay = min(int(wait), 30) if wait.isdigit() else 2 ** attempt
                self.sleep(delay)
            except (URLError, TimeoutError) as error:
                if attempt == 2:
                    raise ValueError("API unavailable after three attempts") from error
                self.sleep(2 ** attempt)

    def fetch(self):
        url, seen, rows, pages = self.source, set(), [], 0
        while url:
            if url in seen or pages >= self.max_pages:
                raise ValueError("Pagination loop or page limit exceeded")
            seen.add(url)
            data = self.page(url)
            rows.extend(data["items"])
            if len(rows) > 100000:
                raise ValueError("Record limit exceeded")
            pages += 1
            next_page = data.get("next_page")
            if next_page is not None and (not isinstance(next_page, str) or not next_page.strip()):
                raise ValueError("next_page must be a non-empty URL or null")
            url = urljoin(url, next_page) if next_page else None
        return rows, pages

@dataclass(frozen=True)
class Metric:
    campaign_id: str
    day: str
    impressions: int
    clicks: int
    cost_micros: int

    @classmethod
    def parse(cls, row):
        if not isinstance(row, dict):
            raise ValueError("Each metric must be an object")
        campaign = row.get("campaign_id")
        day = row.get("date")
        if not isinstance(campaign, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", campaign):
            raise ValueError("Invalid campaign_id")
        if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            raise ValueError("Dates must use YYYY-MM-DD")
        date.fromisoformat(day)
        values = [row.get(name) for name in ("impressions", "clicks", "cost_micros")]
        if any(type(v) is not int or v < 0 or v > 2**63 - 1 for v in values):
            raise ValueError("Metrics must be non-negative 64-bit integers")
        if values[1] > values[0]:
            raise ValueError("Clicks cannot exceed impressions")
        return cls(campaign, day, *values)

def validate(rows):
    unique = {}
    for row in rows:
        metric = Metric.parse(row)
        key = metric.campaign_id, metric.day
        if key in unique and unique[key] != metric:
            raise ValueError("Conflicting records for the same campaign and date")
        unique[key] = metric
    return list(unique.values())

def persist(database, metrics):
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS metrics (campaign_id TEXT NOT NULL, day TEXT NOT NULL, impressions INTEGER NOT NULL, clicks INTEGER NOT NULL, cost_micros INTEGER NOT NULL, PRIMARY KEY(campaign_id, day))")
        db.execute("BEGIN IMMEDIATE")
        for metric in metrics:
            key = metric.campaign_id, metric.day
            value = metric.impressions, metric.clicks, metric.cost_micros
            old = db.execute("SELECT impressions, clicks, cost_micros FROM metrics WHERE campaign_id=? AND day=?", key).fetchone()
            if old == value:
                counts["unchanged"] += 1
                continue
            db.execute("INSERT INTO metrics VALUES(?,?,?,?,?) ON CONFLICT(campaign_id,day) DO UPDATE SET impressions=excluded.impressions, clicks=excluded.clicks, cost_micros=excluded.cost_micros", (*key, *value))
            counts["inserted" if old is None else "updated"] += 1
    return counts

def write_report(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
            json.dump(report, f, indent=2)
            f.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()

def synchronize(client, database, report_path):
    rows, pages = client.fetch()
    metrics = validate(rows)  # validate the entire batch before modifying the database
    counts = persist(database, metrics)
    report = {"status": "ok", "pages": pages, "received": len(rows), "unique": len(metrics), **counts}
    write_report(report_path, report)
    return report
