"""Docker health probe for coordinator database readiness."""

from urllib.request import urlopen

if __name__ == "__main__":
    with urlopen("http://127.0.0.1:8000/healthz", timeout=3) as response:
        if response.status != 200:
            raise SystemExit(1)
