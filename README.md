# API Metrics Sync

A Python integration that pulls paginated campaign metrics from an HTTP API, validates the complete batch and upserts records into SQLite. Designed to demonstrate repeatable automation, API failure handling and data quality rules.

## Features

- Pagination with cycle detection, page limits and a 100,000-record limit.
- Bounded retries for rate limits (429), server errors and connection failures.
- Same-origin pagination and blocked redirects to protect bearer credentials.
- ISO date, identifier and non-negative integer validation.
- Idempotent upserts keyed by campaign and date; later metrics update existing rows.
- Transactional database writes and a machine-readable run report.
- Standard library only; no external Python dependencies.

## Quick start

Requires Python 3.11+.

Start the included local demonstration API in one terminal:

```bash
python examples/demo_server.py
```

In another terminal, run the sync twice:

```bash
python -m metrics_sync --source "http://127.0.0.1:8090/metrics?page=1"
python -m metrics_sync --source "http://127.0.0.1:8090/metrics?page=1"
```

The first run reports two inserts. The second reports two unchanged records and zero inserts. The SQLite database is `data/metrics.db`; the JSON report is `reports/latest.json`.

## Source contract

```json
{
  "items": [
    {"campaign_id": "search-brand", "date": "2026-11-01", "impressions": 1200, "clicks": 84, "cost_micros": 158000000}
  ],
  "next_page": "/metrics?page=2"
}
```

The last page uses `"next_page": null`. Relative pagination links are resolved against the current page. Absolute links must retain the same scheme, host and port. HTTP is accepted only for localhost; remote sources must use HTTPS. All redirects are rejected.

`campaign_id` accepts 1-80 ASCII letters, digits, underscores or hyphens. Dates use `YYYY-MM-DD`. Metric fields must be non-negative signed 64-bit integers; clicks cannot exceed impressions. Cost is stored as integer micros to avoid floating-point rounding. Identical duplicate records are collapsed; conflicting duplicates abort the batch.

This project uses a generic campaign-metrics contract. Connecting Google Ads or another provider requires an adapter for that provider's API and authorization flow.

## Authentication

For a compatible API, set `METRICS_API_TOKEN` in the environment. It is read at runtime, never stored in the repository or run report. The local demo needs no token.

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests include a real local HTTP server, pagination, 429 retries, 401 behavior, retry exhaustion, redirect blocking, cross-origin credential protection, invalid batches, late metric updates, idempotent reruns and transaction rollback after a mid-batch database failure.

## Docker

```bash
docker build -t api-metrics-sync .
docker volume create metrics-data
docker run --rm --mount source=metrics-data,target=/data api-metrics-sync --source "https://your-api.example/metrics" --db /data/metrics.db --report /data/latest.json
```

Replace the example source with a compatible HTTPS API. For the local demo server, run the Python commands above directly. The Docker build runs the tests; the runtime runs as a non-root user. The GitHub Actions workflow tests Python 3.11-3.13 and builds the image.

## Scope and tradeoffs

The complete batch is fetched and validated before writing, so invalid data cannot partially update the database. The database transaction is atomic, but the report is written after the database commit; a report-write failure can therefore follow a successful database update. Rerunning safely regenerates the report. The report records counts, not credentials or source payloads.

Retries are bounded to three attempts per page, with exponential delay or an integer Retry-After capped at 30 seconds. There is no scheduler, distributed lock or provider-specific OAuth implementation. The included demo is a standalone portfolio example, not a deployed customer integration.

## Author

[Saymon Cruz](https://saymoncruz.pages.dev/en/) | [LinkedIn](https://www.linkedin.com/in/saymon-cruz-a19065216/)
