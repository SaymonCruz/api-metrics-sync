import argparse
import json
import os
import sys
import sqlite3
from .sync import ApiClient, synchronize

def main():
    parser = argparse.ArgumentParser(description="Sync paginated API metrics to SQLite")
    parser.add_argument("--source", required=True)
    parser.add_argument("--db", default="data/metrics.db")
    parser.add_argument("--report", default="reports/latest.json")
    args = parser.parse_args()
    try:
        result = synchronize(ApiClient(args.source, token=os.getenv("METRICS_API_TOKEN")), args.db, args.report)
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        print("Sync failed: " + str(error), file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
