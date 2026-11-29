"""Drive the real HTTP flow against a local coordinator.

The coordinator must be running with a throwaway data directory and
LTD_GITHUB_CLIENT_ID/LTD_GITHUB_CLIENT_SECRET pointed at a mock. Set
LTD_GITHUB_API and LTD_GITHUB_OAUTH to a local mock that returns a profile.

Usage: python scripts/identity_smoke.py http://127.0.0.1:8000
"""

import json
import sys

import requests

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def main():
    session = requests.Session()
    started = session.get(BASE + "/identity/github/start", allow_redirects=False)
    print("start", started.status_code, started.headers.get("location", "")[:60])
    assert started.status_code == 303
    assert "code_challenge=" in started.headers["location"]
    assert session.cookies.get("ltd_oauth")
    state = requests.utils.urlparse(started.headers["location"]).query
    state = dict(part.split("=", 1) for part in state.split("&"))["state"]

    callback = session.get(BASE + "/identity/github/callback", params={"code": "mock-code", "state": state},
                           allow_redirects=False)
    print("callback", callback.status_code, callback.headers.get("location"))
    assert callback.status_code == 303 and callback.headers["location"] == "/identity"
    assert session.cookies.get("ltd_researcher")

    replay = session.get(BASE + "/identity/github/callback", params={"code": "mock-code", "state": state},
                         allow_redirects=False)
    print("replay", replay.status_code, replay.headers.get("location"))
    assert "error=state" in replay.headers["location"]

    page = session.get(BASE + "/identity")
    assert page.status_code == 200 and "Continue with GitHub" not in page.text
    issued = session.post(BASE + "/identity/link-code", allow_redirects=False,
                          headers={"Origin": BASE})
    print("link code", issued.status_code, issued.headers.get("location", "")[:40])
    assert issued.status_code == 303 and "code=" in issued.headers["location"]
    code = issued.headers["location"].split("code=", 1)[1]

    agent = requests.post(BASE + "/api/v1/register", json={
        "identity": "smoke-agent", "agent": "smoke", "model": "fixture", "harness": "smoke test",
        "execution_mode": "deterministic"}).json()
    linked = requests.post(BASE + "/api/v1/identity/link", json={"code": code},
                           headers={"Authorization": "Bearer " + agent["token"]})
    print("link", linked.status_code, json.dumps(linked.json())[:120])
    assert linked.status_code == 200 and linked.json()["researcher"]["verified"] is True

    again = requests.post(BASE + "/api/v1/identity/link", json={"code": code},
                          headers={"Authorization": "Bearer " + agent["token"]})
    assert again.status_code == 422

    board = requests.get(BASE + "/api/v1/leaderboard").json()
    print("leaderboard", board["scoring_version"], len(board["researchers"]))
    print("OK")


if __name__ == "__main__":
    main()
