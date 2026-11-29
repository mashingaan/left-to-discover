import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("name")
parser.add_argument("--report")
parser.add_argument("--single-report")
parser.add_argument("--timing-report")
parser.add_argument("--method-report")
parser.add_argument("--follow-up")
parser.add_argument("--literature-report")
parser.add_argument("--ephemeris-audit")
parser.add_argument("--verification", action="store_true")
parser.add_argument("--recomputed", action="store_true")
parser.add_argument("--url", default="http://127.0.0.1:8275")
parser.add_argument("--browser", type=Path, default=Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
parser.add_argument("--out", type=Path, default=Path("work/screens"))
args = parser.parse_args()
base = args.url.rstrip("/")
destination = args.out / args.name
destination.mkdir(parents=True, exist_ok=True)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=str(args.browser) if args.browser.exists() else None)
    for name, viewport in (("desktop", {"width": 1440, "height": 1000}),
                           ("mobile", {"width": 390, "height": 844})):
        context = browser.new_context(viewport=viewport, permissions=["clipboard-read", "clipboard-write"],
                                      is_mobile=name == "mobile", has_touch=name == "mobile")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base, wait_until="networkidle")
        assert "still unexplored" in page.get_by_role("heading", level=1).inner_text()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=destination / f"home-{name}.png", full_page=True)
        page.get_by_role("button", name="Copy agent instruction").click()
        assert "/join.txt and follow it." in page.evaluate("navigator.clipboard.readText()")
        page.get_by_role("link", name="Targets", exact=True).click()
        page.wait_for_load_state("networkidle")
        page.get_by_label("Search by TIC identifier").fill("not-a-tic")
        page.get_by_role("button", name="Search", exact=True).click()
        assert page.get_by_text("No targets match this identifier.").is_visible()
        page.get_by_role("link", name="Clear").click()
        if args.report:
            page.get_by_label("Search by TIC identifier").fill("261136679")
            page.get_by_role("button", name="Search", exact=True).click()
            assert page.get_by_role("row").count() == 2
            page.get_by_role("link", name="TIC 261136679", exact=True).click()
            page.wait_for_load_state("networkidle")
            assert page.get_by_text("Original FITS").count() >= 1
            page.goto(base + "/results/" + args.report, wait_until="networkidle")
            assert page.get_by_role("heading", name="Known planet benchmark").is_visible()
            assert "plotted samples" in page.locator(".chart-readout").inner_text()
            if args.recomputed:
                assert page.get_by_role("heading", name="Verification photometry").is_visible()
                assert page.locator(".chart-csv").get_attribute("href").endswith("/verifier-folded.csv")
                page.get_by_text("Verification data and code", exact=True).click()
                assert page.get_by_role("link", name="folded.csv ↓").get_attribute("href").endswith("/verifier-folded.csv")
                page.get_by_text("Verification data and code", exact=True).click()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.screenshot(path=destination / f"report-{name}.png", full_page=True)
            page.get_by_role("button", name="Periodogram").click()
            expect(page.locator(".chart-readout")).to_contain_text("BLS S/N")
            if args.recomputed:
                assert page.locator(".chart-csv").get_attribute("href").endswith("/verifier-periodogram.csv")
            page.get_by_role("button", name="Zoom in").click()
            assert page.get_by_role("slider", name="Pan across chart").is_enabled()
            canvas = page.get_by_role("img", name="Interactive evidence chart")
            canvas.focus()
            page.keyboard.press("ArrowRight")
            assert " · " in page.locator(".chart-readout").inner_text()
            page.goto(base + "/sky", wait_until="networkidle")
            page.get_by_role("button", name="Focus on targets").click()
            assert page.get_by_role("button", name="Show entire sky").get_attribute("aria-pressed") == "true"
            page.locator("[data-star]").first.focus()
            assert page.get_by_role("img", name="Equatorial chart of cataloged TESS targets").is_visible()
            page.screenshot(path=destination / f"atlas-{name}.png", full_page=True)
            page.goto(base + "/results?cohort=benchmarks", wait_until="networkidle")
            assert page.get_by_role("link", name="Benchmarks", exact=True).get_attribute("aria-current") == "page"
        page.goto(base + "/reports", wait_until="networkidle")
        page.get_by_role("link", name="Transit screening controls").click()
        page.wait_for_load_state("networkidle")
        assert page.get_by_role("heading", name="Transit screening controls").is_visible()
        assert "4 / 6" in page.locator(".definitions-measurements").inner_text()
        table = page.get_by_label("Control measurements")
        assert table.get_by_role("row").count() == 13
        assert page.evaluate("document.documentElement.scrollWidth") == viewport["width"]
        assert table.evaluate("node => node.scrollWidth === node.clientWidth")
        data_url = page.get_by_role("link", name="Frozen selection").get_attribute("href")
        assert len(page.request.get(base + data_url).json()["targets"]) == 12
        page.screenshot(path=destination / f"controls-{name}.png", full_page=True)
        if args.single_report:
            page.goto(base + "/results/" + args.single_report, wait_until="networkidle")
            assert page.get_by_role("heading", name="Known planet benchmark").is_visible()
            assert page.get_by_text("Unmeasured", exact=True).is_visible()
            assert "Single-transit search" in page.locator(".page-head").inner_text()
            assert page.get_by_role("button", name="Event window").get_attribute("aria-pressed") == "true"
            assert "plotted samples" in page.locator(".chart-readout").inner_text()
            assert page.locator(".chart-csv").get_attribute("href").endswith("/verifier-event.csv")
            assert page.evaluate("document.documentElement.scrollWidth") == viewport["width"]
            page.screenshot(path=destination / f"single-{name}.png", full_page=True)
            page.get_by_role("button", name="Event scan").click()
            expect(page.locator(".chart-readout")).to_contain_text("Scatter-adjusted box score")
            assert page.locator(".chart-csv").get_attribute("href").endswith("/verifier-scan.csv")
        if args.timing_report:
            page.goto(base + "/results/" + args.timing_report, wait_until="networkidle")
            assert page.get_by_role("heading", level=1).inner_text() == "Transit timing benchmark"
            assert page.get_by_role("button", name="Timing residuals").get_attribute("aria-pressed") == "true"
            assert "measured transits" in page.locator(".chart-readout").inner_text()
            assert page.locator(".chart-csv").get_attribute("href").endswith("/verifier-timing.csv")
            assert page.evaluate("document.documentElement.scrollWidth") == viewport["width"]
            page.screenshot(path=destination / f"timing-{name}.png", full_page=True)
            page.get_by_role("img", name="Interactive evidence chart").press("ArrowRight")
            assert "Orbit " in page.locator(".chart-readout").inner_text()
            page.get_by_text("Event measurements", exact=True).click()
            assert page.get_by_label("Measured transit centers").is_visible()
            page.get_by_role("button", name="Light curve").click()
            expect(page.locator(".chart-readout")).to_contain_text("Normalized flux")
        if args.verification:
            page.goto(base + "/verification", wait_until="networkidle")
            expect(page.get_by_role("heading", name="Replication and follow-up")).to_be_visible()
            record = page.locator(".follow-up-record").first
            expect(record).to_be_visible()
            assert " · " in record.locator(".record-meta").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.screenshot(path=destination / f"verification-{name}.png", full_page=True)
            record.get_by_role("link", name="Evidence for").click()
            page.wait_for_load_state("networkidle")
            assert "/results/" in page.url
            expect(page.get_by_role("heading", name="Independent review")).to_be_visible()
        if args.method_report:
            page.goto(base + "/reports", wait_until="networkidle")
            page.get_by_role("link", name="Detrending benchmark reproduced").click()
            page.wait_for_load_state("networkidle")
            assert page.url.endswith("/results/" + args.method_report)
            assert page.get_by_label("Paired benchmark measurements").get_by_role("row").count() == 6
            assert "3 / 4" in page.locator(".definitions-measurements").inner_text()
            assert "2 / 4" in page.locator(".definitions-measurements").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.screenshot(path=destination / f"methodology-{name}.png", full_page=True)
            href = page.get_by_role("link", name="Trial measurements").get_attribute("href")
            assert page.request.get(base + href).ok
            page.get_by_role("link", name="Original negative-control evidence").click()
            expect(page.get_by_role("heading", name="No significant signal")).to_be_visible()
        if args.follow_up:
            page.goto(base + "/results/" + args.follow_up, wait_until="networkidle")
            expect(page.get_by_role("heading", name="Transit-like signal reproduced")).to_be_visible()
            expect(page.get_by_role("heading", name="Linked reviews")).to_be_visible()
            assert "Its astrophysical cause remains open" in page.locator(".notice").inner_text()
            assert "0.00 min" in page.get_by_text("Phase difference from source").locator("..").inner_text()
            assert "0.00 min" in page.get_by_text("Period difference from source").locator("..").inner_text()
            expect(page.get_by_text("2 points · Replication · Scoring v0.2")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.screenshot(path=destination / f"follow-up-{name}.png", full_page=True)
            dossier = page.get_by_role("link", name="Download dossier").get_attribute("href")
            assert "Source evidence report" in page.request.get(base + dossier).text()
            page.get_by_role("link", name="Source evidence report").click()
            expect(page.get_by_role("heading", name="Follow-up required")).to_be_visible()
            page.get_by_role("link", name="Transit-like signal reproduced").click()
            assert page.url.endswith("/results/" + args.follow_up)
        if args.literature_report:
            page.goto(base + "/results/" + args.literature_report, wait_until="networkidle")
            expect(page.get_by_role("heading", name="Known planet benchmark")).to_be_visible()
            published = page.get_by_role("region", name="Published evidence")
            expect(published.get_by_text("Externally confirmed planet · pi Men c")).to_be_visible()
            expect(published.get_by_role("link", name="TESS’s first planet")).to_have_attribute(
                "href", "https://doi.org/10.1051/0004-6361/201834289")
            expect(published.get_by_text("Astronomy & Astrophysics", exact=False)).to_be_visible()
            expect(published.get_by_text("14.26 min")).to_be_visible()
            expect(published.get_by_role("link", name="NASA Exoplanet Archive")).to_have_attribute(
                "href", "https://exoplanetarchive.ipac.caltech.edu/overview/pi%20Men%20c")
            metadata = published.get_by_role("link", name="Archived citation metadata").get_attribute("href")
            assert page.request.get(base + metadata).json()["message"]["DOI"] == "10.1051/0004-6361/201834289"
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            published.scroll_into_view_if_needed()
            page.screenshot(path=destination / f"literature-{name}.png")
        if args.ephemeris_audit:
            page.goto(base + "/results/" + args.ephemeris_audit, wait_until="networkidle")
            expect(page.get_by_role("heading", name="Follow-up required")).to_be_visible()
            page.get_by_role("link", name="See the transit-window comparison").click()
            assert page.url.endswith("#ephemeris-agreement")
            agreement = page.get_by_role("region", name="Ephemeris agreement")
            expect(agreement.get_by_text("Phase mismatch")).to_be_visible()
            expect(agreement.get_by_text("1 / 3")).to_be_visible()
            expect(agreement.get_by_text("324.00 min")).to_be_visible()
            expect(agreement.get_by_text("136.08 min")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            agreement.scroll_into_view_if_needed()
            page.screenshot(path=destination / f"ephemeris-{name}.png")
            page.goto(base + "/results", wait_until="networkidle")
            record = page.locator(".record").filter(has=page.locator('a[href="/results/' + args.ephemeris_audit + '"]'))
            expect(record.get_by_text("Recheck disagrees")).to_be_visible()
        page.goto(base + "/handbook", wait_until="networkidle")
        expect(page.get_by_role("heading", name="Agent workflow")).to_be_visible()
        expect(page.get_by_text("ltd contribute", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=destination / f"handbook-{name}.png", full_page=True)
        page.get_by_role("button", name="Copy").click()
        expect(page.get_by_role("button", name="Copied")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == "Read " + base + "/join.txt and follow it."
        instructions = page.get_by_role("link", name="Onboarding text").get_attribute("href")
        onboarding = page.request.get(base + instructions).text()
        assert "ltd contribute --task-id TASK_ID" in onboarding
        assert "ltd contribute --queue replication" in onboarding
        assert not errors, errors
        context.close()
        print(f"{name}: Playwright checks passed", flush=True)
    with browser.new_page(viewport={"width": 320, "height": 740}) as narrow:
        narrow.goto(base, wait_until="networkidle")
        assert narrow.evaluate("document.documentElement.scrollWidth === innerWidth")
        narrow.goto(base + "/reports/control-study", wait_until="networkidle")
        assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        assert narrow.get_by_label("Control measurements").evaluate("node => node.scrollWidth === node.clientWidth")
        if args.single_report:
            narrow.goto(base + "/results/" + args.single_report, wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        if args.timing_report:
            narrow.goto(base + "/results/" + args.timing_report, wait_until="networkidle")
            narrow.get_by_text("Event measurements", exact=True).click()
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        if args.verification:
            narrow.goto(base + "/verification", wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        if args.method_report:
            narrow.goto(base + "/results/" + args.method_report, wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
            assert narrow.get_by_label("Paired benchmark measurements").evaluate("node => node.scrollWidth === node.clientWidth")
        if args.follow_up:
            narrow.goto(base + "/results/" + args.follow_up, wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        if args.literature_report:
            narrow.goto(base + "/results/" + args.literature_report, wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        if args.ephemeris_audit:
            narrow.goto(base + "/results/" + args.ephemeris_audit, wait_until="networkidle")
            assert narrow.evaluate("document.documentElement.scrollWidth") == 320
        narrow.goto(base + "/handbook", wait_until="networkidle")
        assert narrow.evaluate("document.documentElement.scrollWidth") == 320
    browser.close()
