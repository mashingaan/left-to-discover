"""Capture documentation screenshots from a running coordinator.

Usage: python scripts/capture_screens.py http://127.0.0.1:8000 docs/screenshots

The script prefers an already-installed Chrome or Edge so no browser download is
required. Pass --executable to name one explicitly.
"""

import argparse
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PAGES = (
    ("home", "/", 1440, 900),
    ("home-mobile", "/", 390, 844),
    ("support", "/support", 1440, 900),
    ("support-mobile", "/support", 390, 844),
    ("sponsors", "/sponsors", 1440, 900),
    ("results", "/results", 1440, 900),
    ("report", None, 1440, 900),
    ("handbook", "/handbook", 1440, 900),
    ("handbook-mobile", "/handbook", 390, 844),
)

CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def installed_browser():
    for path in CANDIDATES:
        if Path(path).is_file():
            return path
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:8000")
    parser.add_argument("destination", nargs="?", default="docs/screenshots")
    parser.add_argument("--executable", default=os.environ.get("LTD_BROWSER"))
    options = parser.parse_args()
    base = options.base.rstrip("/")
    destination = Path(options.destination)
    destination.mkdir(parents=True, exist_ok=True)
    executable = options.executable or installed_browser()

    with sync_playwright() as runner:
        if executable:
            browser = runner.chromium.launch(executable_path=executable)
        else:
            try:
                browser = runner.chromium.launch()
            except Exception as error:
                print(f"No browser available: {error}", file=sys.stderr)
                return 1
        for name, path, width, height in PAGES:
            if path is None:
                path = first_report(browser, base)
                if path is None:
                    continue
            context = browser.new_context(viewport={"width": width, "height": height},
                                          device_scale_factor=2 if width < 500 else 1)
            page = context.new_page()
            page.goto(base + path, wait_until="networkidle")
            page.wait_for_timeout(600)
            page.screenshot(path=str(destination / f"{name}.png"), full_page=True)
            context.close()
            print(f"{name}.png  {path}")
        browser.close()
    return 0


def first_report(browser, base):
    """Use a real published report page so the screenshot shows actual evidence."""
    context = browser.new_context()
    page = context.new_page()
    page.goto(base + "/results", wait_until="networkidle")
    link = page.query_selector('a[href^="/results/"]')
    href = link.get_attribute("href") if link else None
    context.close()
    return href


if __name__ == "__main__":
    raise SystemExit(main())
