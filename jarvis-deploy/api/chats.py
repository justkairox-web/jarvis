"""Vercel function: GET /api/chats (list), POST /api/chats (rename or delete)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from http.server import BaseHTTPRequestHandler  # noqa: E402

from webapp import handle_chats, handle_manage, send_json  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        send_json(self, *handle_chats(self.headers))

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        send_json(self, *handle_manage(self.headers, self.rfile.read(n)))
