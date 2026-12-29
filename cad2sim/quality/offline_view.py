"""Playwright access to both single-page and multi-page offline deliveries."""
from pathlib import Path
from urllib.parse import quote


def open_view(browser_page, path, kind, page_id=None):
    browser_page.goto(Path(path).resolve().as_uri() + "#" + quote(page_id or kind, safe=""), timeout=90000)
    if browser_page.locator("nav[aria-label='仿真页面']").count():
        selector = f'iframe[data-kind="{kind}"][data-ready]'
        browser_page.locator(selector).wait_for(timeout=90000)
        if page_id and browser_page.locator(selector).get_attribute("data-page-id") != page_id:
            raise ValueError("未找到指定交付页")
        return browser_page.frame(name="cad2sim-view")
    return browser_page.main_frame
