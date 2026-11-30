"""Local two-page API for reproducible integration demos; no external credentials."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PAGES = {
    "/metrics?page=1": {"items": [{"campaign_id": "search-brand", "date": "2026-11-01", "impressions": 1200, "clicks": 84, "cost_micros": 158000000}], "next_page": "/metrics?page=2"},
    "/metrics?page=2": {"items": [{"campaign_id": "search-generic", "date": "2026-11-01", "impressions": 2400, "clicks": 120, "cost_micros": 310000000}], "next_page": None},
}
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = PAGES.get(self.path)
        self.send_response(200 if data else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data or {"error": "Not found"}).encode())
    def log_message(self, *args):
        pass
if __name__ == "__main__":
    print("Demo API: http://127.0.0.1:8090/metrics?page=1", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", 8090), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
