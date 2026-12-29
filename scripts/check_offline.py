"""Optional D07 probe for an exported HTML using the verification machine's Playwright."""
import json
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright


def probe(html):
    failures = []
    with sync_playwright() as pw:
        opts = {"headless": True, "args": ["--enable-unsafe-swiftshader"]}
        if not Path(pw.chromium.executable_path).exists():
            opts["channel"] = "msedge"
        browser = pw.chromium.launch(**opts)
        try:
            page = browser.new_page(offline=True)
            page.set_default_timeout(12000)
            page.on("pageerror", lambda err: failures.append(str(err)))
            page.on("request", lambda req: failures.append(req.url) if req.url.startswith("http") else None)
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cad2sim" / "quality"))
            from offline_view import open_view
            browser_page = page
            page = open_view(browser_page, html, "html-bundle")
            page.locator("#seek").wait_for(state="visible")
            page.locator("#seek").press("Home")
            page.locator("#play").click()
            page.wait_for_function("Number(document.getElementById('seek').value) > 0")
            page.locator("#play").click()
            assert page.locator("#play").inner_text().strip() == "▶"
            counts = []
            for key in ("End", "Home", "End"):
                page.locator("#seek").press(key)
                page.wait_for_timeout(100)
                counts.append(int(page.locator("#stats b").first.inner_text().replace(",", "")))
            assert counts[0] == counts[2] > counts[1] == 0, counts
            assert not failures, failures
            return dict(offline=True, browser=browser.version, delivered=counts, paused=True)
        finally:
            browser.close()


if __name__ == "__main__":
    print(json.dumps(probe(sys.argv[1])))
