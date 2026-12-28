"""Test a loopback-only Compose or kubectl port-forward listener with sample data."""
import argparse
import concurrent.futures
import http.client
import json
import time
from collections import Counter
from pathlib import Path

SAMPLE = json.dumps({"name": "Ada Vale", "title": "Support",
                     "email": "ada@example.org", "website": "https://example.org"})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--load", type=int, default=0, help="seconds of concurrent requests")
    args = parser.parse_args()
    key = Path(".humanize/card-token").read_text().strip()

    def request(path, authenticated=True):
        conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=20)
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer " + key
        try:
            if path.startswith("/v1/"):
                conn.request("POST", path, SAMPLE, headers)
            else:
                conn.request("GET", path)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def check(path, expected, marker, authenticated=True):
        status, body = request(path, authenticated)
        if status != expected or marker not in body:
            raise RuntimeError(f"{path} expected {expected} and valid content, got {status}")
        print(f"{path} {status} OK")

    check("/live", 200, b"ok")
    check("/ready", 200, b"ready")
    check("/v1/card.vcf", 401, b"unauthorized", False)
    check("/v1/card.vcf", 200, b"FN:Ada Vale")
    check("/v1/card.pdf", 200, b"%PDF")
    check("/metrics", 200, b"humanize_card_requests_total")
    if args.load:
        end = time.monotonic() + args.load

        def loop(path):
            counts = Counter()
            while time.monotonic() < end:
                status, data = request(path)
                counts[path, status] += 1
                if status == 429 and path.endswith(".pdf"):
                    time.sleep(1)
                elif status != 200 or not data:
                    raise RuntimeError(f"{path} returned {status}")
            return {f"{path} {code}": value for (path, code), value in counts.items()}

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            counts = Counter()
            for batch in pool.map(loop, ["/v1/card.pdf", "/v1/card.pdf", "/v1/card.vcf"]):
                counts.update(batch)
        print(json.dumps(dict(counts), sort_keys=True))


if __name__ == "__main__":
    main()
