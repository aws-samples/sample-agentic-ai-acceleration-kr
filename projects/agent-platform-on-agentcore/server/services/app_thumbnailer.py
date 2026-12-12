"""A picture of a hosted app's first screen, for its card in the listing.

Most apps people publish here were made by an AI assistant: one self-contained
page, rendered in the browser, with no `og:image` or favicon of its own. So the
only picture that says what the app is, is the app itself. It is taken right
after a version is verified as served, with the same short-lived signed cookies
that verification used.

The page is someone's uploaded JavaScript, so it never runs in this process: it
runs in an AgentCore Browser session (an isolated, managed Chromium), driven
over CDP. Only the CDP client (Playwright, no bundled browser) lives here.
"""
import base64
import datetime
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Dict, Optional
from urllib.parse import urlparse

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

logger = logging.getLogger(__name__)

SYSTEM_BROWSER = "aws.browser.v1"
VIEWPORT = {"width": 1280, "height": 800}
# The whole capture, from session start to the last byte. The page is someone's
# code: a busy loop in it would otherwise hold a Playwright call forever.
DEADLINE_SECONDS = 60
# What AgentCore itself allows the session, should the stop below never arrive.
SESSION_SECONDS = 90


class CaptureError(Exception):
    """The page could not be photographed (or turned out to be somewhere else)."""


class AppThumbnailer:
    def __init__(
        self,
        *,
        region: str,
        enabled: bool = True,
        browser_id: str = SYSTEM_BROWSER,
        settle_seconds: float = 2.0,
        navigate_timeout_seconds: float = 30.0,
        deadline_seconds: float = DEADLINE_SECONDS,
        client=None,
    ):
        self.region = region
        self.enabled = enabled
        self.browser_id = browser_id
        self.settle_seconds = settle_seconds
        self.navigate_timeout_seconds = navigate_timeout_seconds
        self.deadline_seconds = deadline_seconds
        self._client = client

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.region)

    @property
    def client(self):
        if self._client is None:
            self._client = boto3.client("bedrock-agentcore", region_name=self.region)
        return self._client

    def _ws(self, session_id: str):
        """The automation stream's address and the SigV4 headers it takes."""
        host = f"bedrock-agentcore.{self.region}.amazonaws.com"
        path = f"/browser-streams/{self.browser_id}/sessions/{session_id}/automation"
        credentials = boto3.Session().get_credentials()
        if credentials is None:
            raise CaptureError("AWS 자격 증명이 없습니다.")
        frozen = credentials.get_frozen_credentials()
        request = AWSRequest(method="GET", url=f"https://{host}{path}", headers={
            "host": host,
            "x-amz-date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        })
        SigV4Auth(frozen, "bedrock-agentcore", self.region).add_auth(request)
        headers = {
            "Host": host,
            "X-Amz-Date": request.headers["x-amz-date"],
            "Authorization": request.headers["Authorization"],
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
        }
        if frozen.token:
            headers["X-Amz-Security-Token"] = frozen.token
        return f"wss://{host}{path}", headers

    def capture(self, url: str, cookies: Dict[str, str]) -> bytes:
        """A JPEG of `url`'s first screen, opened with `cookies` set on its host.

        Raises CaptureError when the page does not load, lands on another
        host (a redirect away, or the gate's sign-in page) — a picture of the
        wrong page is worse than none — or takes longer than the deadline.

        The deadline is enforced from outside the Playwright calls, which a
        page can stall (`evaluate` has no timeout of its own): the work runs in
        a worker, and on time-out the remote browser session is stopped, which
        closes the CDP connection and ends whatever call the worker is in.
        """
        host = urlparse(url).hostname or ""
        if not host:
            raise CaptureError("주소가 올바르지 않습니다.")
        session_id: Optional[str] = None
        try:
            session_id = self.client.start_browser_session(
                browserIdentifier=self.browser_id,
                name=f"app-thumb-{int(time.time())}",
                sessionTimeoutSeconds=SESSION_SECONDS,
                viewPort=VIEWPORT,
            )["sessionId"]
            worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="app-thumb")
            try:
                return worker.submit(self._shoot, session_id, url, host, cookies).result(
                    timeout=self.deadline_seconds)
            except FutureTimeout as exc:
                raise CaptureError(f"{self.deadline_seconds:.0f}초 안에 끝나지 않았습니다.") from exc
            finally:
                # Not waited for: stopping the session below is what ends it.
                worker.shutdown(wait=False)
        finally:
            if session_id:
                try:
                    self.client.stop_browser_session(browserIdentifier=self.browser_id, sessionId=session_id)
                except Exception:
                    logger.warning("Could not stop thumbnail browser session %s", session_id, exc_info=True)

    def _shoot(self, session_id: str, url: str, host: str, cookies: Dict[str, str]) -> bytes:
        from playwright.sync_api import sync_playwright  # heavy; only when capturing

        ws_url, headers = self._ws(session_id)
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(ws_url, headers=headers)
            try:
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                # Host-only, as /__gate/enter sets them: sent to this app and no other.
                context.add_cookies([
                    {"name": name, "value": value, "domain": host, "path": "/",
                     "secure": True, "httpOnly": True, "sameSite": "Lax"}
                    for name, value in cookies.items()
                ])
                page = context.new_page()
                page.set_default_timeout(15000)
                page.set_viewport_size(VIEWPORT)
                context.new_cdp_session(page).send("Emulation.setScrollbarsHidden", {"hidden": True})
                timeout_ms = int(self.navigate_timeout_seconds * 1000)
                response = page.goto(url, wait_until="load", timeout=timeout_ms)
                if response is None or response.status != 200:
                    raise CaptureError(f"페이지가 열리지 않았습니다 (HTTP {response.status if response else '-'}).")
                try:
                    page.wait_for_load_state("networkidle", timeout=5000)
                except Exception:
                    pass  # a page that keeps polling is still worth a picture
                # Charts and entrance animations draw after load.
                page.wait_for_timeout(int(self.settle_seconds * 1000))
                if (urlparse(page.url).hostname or "") != host:
                    raise CaptureError("페이지가 다른 주소로 이동했습니다.")
                # A scrollbar is the browser's, not the app's; it read as a grey
                # bar down every card. Set through the CSSOM, which the page's
                # content security policy does not govern (a <style> would be).
                page.evaluate(
                    "for (const el of [document.documentElement, document.body])"
                    " if (el) el.style.setProperty('scrollbar-width', 'none', 'important')"
                )
                return page.screenshot(type="jpeg", quality=78)
            finally:
                browser.close()
