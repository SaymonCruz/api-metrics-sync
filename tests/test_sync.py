from contextlib import closing
import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from metrics_sync.sync import ApiClient, Metric, origin, persist, synchronize, validate

ROW = {"campaign_id": "search-brand", "date": "2026-11-01", "impressions": 100, "clicks": 10, "cost_micros": 1990000}
class FakeClient:
    def __init__(self, rows): self.rows = rows
    def fetch(self): return self.rows, 1

class ValidationTests(unittest.TestCase):
    def test_valid_row_keeps_integer_precision(self):
        self.assertEqual(Metric.parse(ROW).cost_micros, 1990000)
    def test_invalid_values(self):
        cases = [("date", "2026-02-30"), ("date", "20261101"), ("campaign_id", ""), ("clicks", 101), ("impressions", -1), ("cost_micros", True), ("cost_micros", 2**63), ("cost_micros", 1.5)]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError): Metric.parse({**ROW, field: value})
    def test_identical_duplicates_are_collapsed(self):
        self.assertEqual(len(validate([ROW, dict(ROW)])), 1)
    def test_conflicting_duplicates_are_rejected(self):
        with self.assertRaises(ValueError): validate([ROW, {**ROW, "clicks": 11}])
    def test_remote_http_credentials_and_fragments_are_rejected(self):
        for url in ["http://example.org/api", "https://user:secret@example.org/api", "https://example.org/api#part", "file:///tmp/data"]:
            with self.subTest(url=url):
                with self.assertRaises(ValueError): origin(url)

class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "metrics.db"
        self.report = Path(self.directory.name) / "report.json"
    def test_retry_is_idempotent(self):
        first = synchronize(FakeClient([ROW]), self.db, self.report)
        second = synchronize(FakeClient([ROW]), self.db, self.report)
        self.assertEqual(first["inserted"], 1)
        self.assertEqual(second["unchanged"], 1)
        self.assertEqual(second["inserted"], 0)
        self.assertEqual(json.loads(self.report.read_text())["status"], "ok")
    def test_late_metrics_update_the_same_primary_key(self):
        persist(self.db, validate([ROW]))
        result = persist(self.db, validate([{**ROW, "clicks": 15}]))
        self.assertEqual(result["updated"], 1)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*), clicks FROM metrics").fetchone(), (1, 15))
    def test_invalid_batch_leaves_previous_data_unchanged(self):
        synchronize(FakeClient([ROW]), self.db, self.report)
        with self.assertRaises(ValueError):
            synchronize(FakeClient([{**ROW, "clicks": 20}, {**ROW, "campaign_id": "other", "clicks": -1}]), self.db, self.report)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT clicks FROM metrics").fetchone()[0], 10)
    def test_database_transaction_rolls_back_mid_batch_failure(self):
        persist(self.db, validate([ROW]))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TRIGGER deny_bad BEFORE INSERT ON metrics WHEN NEW.campaign_id='bad' BEGIN SELECT RAISE(ABORT, 'rejected'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            persist(self.db, validate([{**ROW, "clicks": 20}, {**ROW, "campaign_id": "bad"}]))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT clicks FROM metrics").fetchone()[0], 10)

class HttpTests(unittest.TestCase):
    def setUp(self):
        self.responses = {}
        self.calls = []
        outer = self
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.calls.append((self.path, self.headers.get("Authorization")))
                choices = outer.responses.get(self.path, [(404, {}, {})])
                status, payload, headers = choices.pop(0) if len(choices) > 1 else choices[0]
                self.send_response(status)
                for k,v in headers.items(): self.send_header(k,v)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
            def log_message(self, *args): pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.stop)
    def stop(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()
    def test_real_http_pagination_and_retry(self):
        self.responses["/one"] = [(429, {}, {"Retry-After": "0"}), (200, {"items": [ROW], "next_page": "/two"}, {})]
        self.responses["/two"] = [(200, {"items": [{**ROW, "campaign_id": "second"}], "next_page": None}, {})]
        delays = []
        rows, pages = ApiClient(self.base + "/one", token="test-only-token", sleep=delays.append).fetch()
        self.assertEqual((len(rows), pages, delays), (2, 2, [0]))
        self.assertTrue(all(token == "Bearer test-only-token" for _, token in self.calls))
    def test_cross_origin_pagination_is_blocked_before_a_request(self):
        self.responses["/one"] = [(200, {"items": [ROW], "next_page": "https://example.org/steal"}, {})]
        with self.assertRaises(ValueError): ApiClient(self.base + "/one", token="test-only-token").fetch()
        self.assertEqual(len(self.calls), 1)
    def test_redirect_is_not_followed(self):
        self.responses["/one"] = [(302, {}, {"Location": "/two"})]
        with self.assertRaisesRegex(ValueError, "302"): ApiClient(self.base + "/one").fetch()
        self.assertEqual(len(self.calls), 1)
    def test_pagination_cycle_is_rejected(self):
        self.responses["/one"] = [(200, {"items": [], "next_page": "/one"}, {})]
        with self.assertRaises(ValueError): ApiClient(self.base + "/one").fetch()
    def test_unauthorized_is_not_retried(self):
        self.responses["/one"] = [(401, {}, {})]
        with self.assertRaisesRegex(ValueError, "401"): ApiClient(self.base + "/one").fetch()
        self.assertEqual(len(self.calls), 1)
    def test_server_errors_stop_after_three_attempts(self):
        self.responses["/one"] = [(503, {}, {})]
        delays = []
        with self.assertRaises(ValueError): ApiClient(self.base + "/one", sleep=delays.append).fetch()
        self.assertEqual((len(self.calls), delays), (3, [1,2]))
    def test_malformed_payload_is_rejected(self):
        self.responses["/one"] = [(200, {"items": "not-an-array"}, {})]
        with self.assertRaises(ValueError): ApiClient(self.base + "/one").fetch()

if __name__ == "__main__": unittest.main()
