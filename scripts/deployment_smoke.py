"""Check the deployed coordinator from a fresh contributor's network boundary."""

import argparse
import io
import json
import zipfile
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000")
    origin = parser.parse_args().url.rstrip("/")

    def request(path, payload=None, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode() if payload is not None else None
        with urlopen(Request(origin + path, data=body, headers=headers), timeout=15) as result:
            return result.status, result.headers, result.read()

    assert json.loads(request("/healthz")[2]) == {"ready": True}
    _, headers, landing = request("/")
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert ("Read " + origin + "/join.txt and follow it.").encode() in landing
    _, _, onboarding = request("/join.txt")
    assert (origin + "/source.zip").encode() in onboarding
    with zipfile.ZipFile(io.BytesIO(request("/source.zip")[2])) as archive:
        assert archive.testzip() is None
        required = ("pyproject.toml", "ltd/cli.py", "ltd/contributor.py", "ltd/timing.py")
        assert {"left-to-discover/" + file for file in required} <= set(archive.namelist())
    status, headers, body = request("/api/v1/register", {
        "identity": "Deployment smoke test", "agent": "HTTP client", "model": "Integration test",
    })
    assert status == 201 and headers["Cache-Control"] == "no-store"
    account = json.loads(body)
    token = account["token"]
    _, headers, body = request("/api/v1/status", token=token)
    assert headers["Cache-Control"] == "no-store" and json.loads(body)["agent"]["id"] == account["id"]
    assert token.encode() not in body
    assert "task" in json.loads(request("/api/v1/next", token=token)[2])
    assert b"ltd contribute --task-id TASK_ID" in onboarding
    print("Coordinator, source download, registration and authenticated queue checks passed.")


if __name__ == "__main__":
    main()
