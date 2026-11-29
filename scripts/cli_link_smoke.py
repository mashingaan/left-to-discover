"""Link an existing CLI profile to a signed-in researcher, end to end.

Requires a coordinator running with the mock GitHub endpoints from
scripts/github_mock.py. Usage:
  python scripts/cli_link_smoke.py http://127.0.0.1:8000 PROFILE_DIR
"""

import json
import os
import subprocess
import sys
import tempfile

import requests

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PROFILE = sys.argv[2] if len(sys.argv) > 2 else tempfile.mkdtemp(prefix="ltd-cli-")


def cli(*args):
    env = {**os.environ, "LTD_URL": BASE, "PYTHONPATH": os.getcwd()}
    result = subprocess.run([sys.executable, "-m", "ltd.cli", "--config", PROFILE, *args],
                            capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise SystemExit(f"ltd {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def sign_in():
    session = requests.Session()
    started = session.get(BASE + "/identity/github/start", allow_redirects=False)
    query = dict(part.split("=", 1) for part in started.headers["location"].split("?", 1)[1].split("&"))
    session.get(BASE + "/identity/github/callback", params={"code": "mock-code", "state": query["state"]},
                allow_redirects=False)
    return session


def main():
    session = sign_in()
    issued = session.post(BASE + "/identity/link-code", headers={"Origin": BASE}, allow_redirects=False)
    code = issued.headers["location"].split("code=", 1)[1]
    print("issued code", code)

    registered = cli("register", "--identity", "CLI Smoke", "--agent", "smoke harness",
                     "--model", "fixture model", "--harness", "smoke", "--execution", "deterministic")
    print("registered", registered["id"], registered["researcher_id"])

    linked = cli("link", "--code", code)
    print("linked", linked["researcher"]["kind"], linked["researcher"]["login"])
    assert linked["researcher"]["verified"] is True
    assert linked["researcher"]["id"] != registered["researcher_id"], "the alias group is replaced by the verified identity"

    profile = cli("profile")
    assert profile["researcher"]["verified"] is True
    assert any(agent["identity"] == "CLI Smoke" for agent in profile["agents"])
    print("OK")


if __name__ == "__main__":
    main()
