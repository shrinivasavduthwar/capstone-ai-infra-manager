"""Tiny HTTP/1.1 keep-alive server that counts requests and distinct client connections.
Used by reconnect_check.sh to prove that RECONNECT_EVERY makes Locust open new connections.
Prints one JSON line {"requests": N, "connections": M} on SIGTERM / after --seconds."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import time

CONNS, COUNT, LOCK = set(), [0], threading.Lock()
BINS = [0] * 10                       # requests per 100 ms slot within the second (after 10 s)
T0 = time.time()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_one(self):
        now = time.time()
        with LOCK:
            CONNS.add(self.client_address)
            COUNT[0] += 1
            if now - T0 > 10:
                BINS[int((now % 1) * 10)] += 1
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.handle_one()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.handle_one()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    srv = ThreadingHTTPServer(("127.0.0.1", 8099), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Event().wait(seconds)
    mean = sum(BINS) / 10 or 1
    print(json.dumps({"requests": COUNT[0], "connections": len(CONNS), "slots_100ms": BINS,
                      "max_slot_vs_mean": round(max(BINS) / mean, 2)}), flush=True)
