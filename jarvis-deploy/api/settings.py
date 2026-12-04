"""Vercel function: GET /api/settings (read), POST /api/settings (change)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from http.server import BaseHTTPRequestHandler  # noqa: E402

from webapp import handle_settings, handle_update_settings, send_json  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        send_json(self, *handle_settings(self.headers))

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        send_json(self, *handle_update_settings(self.headers, self.rfile.read(n)))
