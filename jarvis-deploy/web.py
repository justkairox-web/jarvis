"""Local browser chat: python3 web.py  ->  http://localhost:8000
Uses the same handlers as the Vercel deployment. Listens on this computer only."""
import os
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from main import load_env
from webapp import (get_jarvis, handle_chat, handle_chats, handle_history, handle_manage,
                    handle_settings, handle_update_settings, send_json)

PUBLIC = Path(__file__).with_name("public")
# the only files served, mirroring what Vercel serves from public/
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/sw.js": ("sw.js", "text/javascript"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/icon-maskable.png": ("icon-maskable.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}


def make_server(jarvis=None, host="127.0.0.1", port=8000):
    factory = (lambda: jarvis) if jarvis else get_jarvis

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in STATIC:
                name, ctype = STATIC[self.path]
                data = (PUBLIC / name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path.startswith("/api/history?"):
                send_json(self, *handle_history(self.headers, self.path, factory))
            elif self.path == "/api/chats":
                send_json(self, *handle_chats(self.headers, factory))
            elif self.path == "/api/settings":
                send_json(self, *handle_settings(self.headers, factory))
            else:
                send_json(self, 404, {"error": "not found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(n)
            if self.path == "/api/chat":
                send_json(self, *handle_chat(self.headers, body, factory))
            elif self.path == "/api/chats":
                send_json(self, *handle_manage(self.headers, body, factory))
            elif self.path == "/api/settings":
                send_json(self, *handle_update_settings(self.headers, body, factory))
            else:
                send_json(self, 404, {"error": "not found"})

        def log_message(self, *args):
            pass

    return HTTPServer((host, port), Handler)


def main():
    load_env()
    port = int(os.environ.get("PORT", 8000))
    server = make_server(port=port)
    url = f"http://localhost:{port}"
    print(f"Jarvis chat running at {url}   (press Ctrl+C to stop)")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
