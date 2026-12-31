"""The real browser against a local page. Skipped where Chromium is not installed."""
import http.server
import os
import re
import threading

import pytest

from castellan.browser import Browser, BrowserError
from castellan.bus import Bus
from castellan.config import Config

PAGE = """<!doctype html><title>Harbour office</title><h1>Berth list</h1>
<form action=/found><label>Ship <input name=ship></label><select name=kind><option>tug<option>ferry</select><button>Look up</button></form>
<a href=/report.csv download>Report</a><a href=/second target=_blank>Second</a>"""


def chromium():
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            return os.path.exists(pw.chromium.executable_path)
    except Exception:
        return False


@pytest.fixture
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen = "yes" if "berth=7" in self.headers.get("Cookie", "") else "no"
            body = {"/": PAGE, "/second": "<title>Second</title>Pier two", "/report.csv": "ship,berth\nAda,7\n"}.get(self.path, f"<p>Asked for {self.path}; known visitor: {seen}")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv" if self.path.endswith("csv") else "text/html")
            self.send_header("Set-Cookie", "berth=7; Max-Age=9999")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


async def test_missing_browser_is_explained(home):
    cfg = Config(home, {"browser": {"enabled": False}})
    with pytest.raises(BrowserError, match="disabled"):
        await Browser(cfg, Bus()).act("open", url="http://127.0.0.1/")


@pytest.mark.skipif(not chromium(), reason="Chromium is not installed")
async def test_browsing(home, site):
    cfg = Config(home)
    cfg.ensure_dirs()
    browser = Browser(cfg, Bus())
    text, _, url = await browser.act("open", url=site)
    assert "Berth list" in text and "Harbour office" in text and url == site + "/"
    ref = lambda text, what: int(re.search(rf"\[?(\d+)\]?[^\n]*{what}", text).group(1))  # noqa: E731
    await browser.act("select", selector="select", text="ferry")
    text, _, url = await browser.act("fill", selector="input[name=ship]", text="Ada & Co", submit=True)
    assert "ship=Ada+%26+Co&kind=ferry" in url
    text, _, _ = await browser.act("back")
    await browser.act("click", ref=ref(text, "Second"))
    assert "Pier two" in (await browser.act("switch_tab", tab=1))[0]
    with pytest.raises(BrowserError, match="no tab 7"):
        await browser.act("switch_tab", tab=7)
    await browser.act("close_tab")
    _, shot, _ = await browser.act("screenshot")
    assert shot[:4] == b"\x89PNG" and await browser.screenshot("default")
    await browser.act("click", selector="a[download]")
    await browser.act("wait")
    saved = (await browser.act("downloads"))[0]
    assert open(saved).read() == "ship,berth\nAda,7\n"
    with pytest.raises(BrowserError):
        await browser.act("open", url="http://127.0.0.1:1/")
    await browser.stop()
    again = Browser(cfg, Bus())  # cookies survive a restart, so logins do too
    assert "known visitor: yes" in (await again.act("open", url=site + "/hello"))[0]
    await again.stop()


async def test_a_driver_that_does_not_start_is_explained(home, monkeypatch):
    """As on a minimal Debian, where a library for it is missing. `castellan doctor` used to end with a traceback."""
    api = pytest.importorskip("playwright.async_api")
    from castellan import doctor

    class Broken:
        async def start(self):
            raise Exception("Connection closed while reading from the driver")

        __aenter__ = start

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(api, "async_playwright", Broken)
    status, detail = await doctor._browser()
    assert status == "warn" and "libatomic1" in detail and "playwright install" in detail
    cfg = Config(home)
    cfg.ensure_dirs()
    with pytest.raises(BrowserError, match="libatomic1"):
        await Browser(cfg, Bus())._session("x")
