"""Synthetic user-journey prober for Online Boutique.

Every PERIOD seconds it runs five journeys against the frontend and exposes
Prometheus gauges:
  probe_success{endpoint}           1 if the journey succeeded, else 0
  probe_duration_seconds{endpoint}  how long it took
Standard library only.
"""
import http.cookiejar
import os
import random
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.environ.get("FRONTEND_URL", "http://frontend:80")
PERIOD = float(os.environ.get("PERIOD", "15"))
TIMEOUT = float(os.environ.get("TIMEOUT", "5"))
PRODUCTS = ["OLJCESPC7Z", "66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N",
            "0PUK6V6EV0", "LS4PSXUNUM", "9SIQT8TOJO", "6E92ZMYYFZ"]
CHECKOUT_FORM = {"email": "someone@example.com", "street_address": "1600 Amphitheatre Parkway",
                 "zip_code": "94043", "city": "Mountain View", "state": "CA", "country": "United States",
                 "credit_card_number": "4432-8015-6152-0454", "credit_card_expiration_month": "1",
                 "credit_card_expiration_year": str(time.gmtime().tm_year + 2), "credit_card_cvv": "672"}
results = {}
lock = threading.Lock()


def journey(opener, name, path, form=None):
    t = time.time()
    ok = 0
    try:
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        with opener.open(BASE + path, data=data, timeout=TIMEOUT) as r:
            ok = int(200 <= r.status < 400)
    except Exception:
        ok = 0
    with lock:
        results[name] = (ok, time.time() - t)


def loop():
    while True:
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        p = random.choice(PRODUCTS)
        journey(opener, "home", "/")
        journey(opener, "product", f"/product/{p}")
        journey(opener, "add_to_cart", "/cart", {"product_id": p, "quantity": "1"})
        journey(opener, "view_cart", "/cart")
        journey(opener, "checkout", "/cart/checkout", CHECKOUT_FORM)
        time.sleep(PERIOD)


class Metrics(BaseHTTPRequestHandler):
    def do_GET(self):
        with lock:
            snap = dict(results)
        lines = ["# TYPE probe_success gauge", "# TYPE probe_duration_seconds gauge"]
        for ep, (ok, dur) in sorted(snap.items()):
            lines += [f'probe_success{{endpoint="{ep}"}} {ok}', f'probe_duration_seconds{{endpoint="{ep}"}} {dur:.4f}']
        body = ("\n".join(lines) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    HTTPServer(("", 9100), Metrics).serve_forever()
