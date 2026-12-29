"""Playwright access to both single-page and multi-page offline deliveries."""
from pathlib import Path


def open_view(browser_page, path, kind):
    browser_page.goto(Path(path).resolve().as_uri() + "#" + kind, timeout=90000)
    if browser_page.locator("nav[aria-label='仿真页面']").count():
        selector = f'iframe[data-kind="{kind}"][data-ready]'
        browser_page.locator(selector).wait_for(timeout=90000)
        return browser_page.frame(name="cad2sim-view")
    return browser_page.main_frame
