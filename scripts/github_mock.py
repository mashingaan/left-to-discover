"""Minimal GitHub OAuth and API mock for local identity smoke tests.

Run with: python scripts/github_mock.py 9099
Then start the coordinator with:
  LTD_GITHUB_API=http://127.0.0.1:9099
  LTD_GITHUB_OAUTH=http://127.0.0.1:9099/login/oauth
  LTD_GITHUB_CLIENT_ID=mock-id LTD_GITHUB_CLIENT_SECRET=mock-secret
  LTD_PUBLIC_URL=http://127.0.0.1:8000

The mock never touches GitHub and stores nothing. It exists only to exercise the
local redirect, state and cookie handling.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PROFILE = {"id": 900001, "login": "smoke-researcher", "name": "Smoke Researcher",
           "avatar_url": "https://avatars.githubusercontent.com/u/900001?v=4"}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.startswith("/login/oauth/access_token"):
            self.reply({"access_token": "mock-token", "token_type": "bearer", "scope": "read:user"})
        else:
            self.send_error(404)

    def do_GET(self):
        if self.path.startswith("/user"):
            if self.headers.get("Authorization") != "Bearer mock-token":
                self.send_error(401)
                return
            self.reply(PROFILE)
        else:
            self.send_error(404)

    def reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9099
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
