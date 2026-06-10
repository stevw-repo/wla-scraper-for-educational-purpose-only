"""WlaSession — the transport kernel.

Owns one persistent Playwright (Chromium) context so the real browser carries the
OnePass/SAML session and its cookies (Cloudflare ``__cf_bm`` / AWS-ALB stickiness
included — we never strip them). The short-lived ``x-umu-token`` JWT is read from
the SPA's ``sessionStorage`` and replayed as a header on each JSON API call;
when it nears expiry we reload the app once to re-mint it (the SAML cookies are
still alive), falling back to interactive re-login only if that fails.

Playwright is imported lazily inside ``start()`` so the rest of the package
(urls, models, manifest, parser, writer, jwt) imports without Playwright.
"""

from __future__ import annotations

import os
import random
import threading
import time

from .. import config
from . import jwt
from .exceptions import BlockedError, ContentNotFound, NotFound, SessionExpired


class WlaSession:
    def __init__(self, headless: bool = False, profile_dir=None):
        self.headless = headless
        self.profile_dir = profile_dir or config.PROFILE_DIR
        self._pw = None
        self._context = None
        self._page = None
        self._last_request = 0.0

    # --- lifecycle --------------------------------------------------------

    def start(self) -> "WlaSession":
        if self._context is not None:
            return self
        from playwright.sync_api import sync_playwright

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        try:
            self._context = self._launch_context()
        except Exception as exc:
            if self._is_profile_locked_error(exc) and self._clear_stale_singleton_lock():
                self._context = self._launch_context()  # stale lock cleared -> retry once
            else:
                self._pw.stop()
                self._pw = None
                raise RuntimeError(self._locked_message()) from exc
        self._context.set_default_navigation_timeout(config.NAV_TIMEOUT_MS)
        self._page = (
            self._context.pages[0] if self._context.pages else self._context.new_page()
        )
        return self

    def _launch_context(self):
        return self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            viewport={"width": 1400, "height": 1000},
            args=["--disable-blink-features=AutomationControlled"],
        )

    @staticmethod
    def _is_profile_locked_error(exc: Exception) -> bool:
        s = str(exc).lower()
        return any(k in s for k in ("already in use", "existing browser session", "singleton"))

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _clear_stale_singleton_lock(self) -> bool:
        """Remove Chromium's Singleton* lock files iff the owning pid is dead.
        Returns True if a stale lock was cleared (safe to retry the launch)."""
        lock = self.profile_dir / "SingletonLock"
        try:
            owner_pid = int(os.readlink(lock).rsplit("-", 1)[-1])
        except (OSError, ValueError):
            owner_pid = None
        if owner_pid is not None and self._pid_alive(owner_pid):
            return False  # a live instance holds the profile — don't touch it
        cleared = False
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            try:
                (self.profile_dir / name).unlink()
                cleared = True
            except OSError:
                pass
        return cleared

    def _locked_message(self) -> str:
        return (
            f"Browser profile {self.profile_dir} is in use by another live Chromium "
            "instance. Close any open 'Chrome for Testing' window, or run "
            "`pkill -f '.state/profile'`, then retry."
        )

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        finally:
            if self._pw is not None:
                self._pw.stop()
            self._context = self._pw = self._page = None

    @property
    def page(self):
        if self._page is None:
            self.start()
        return self._page

    # --- pacing -----------------------------------------------------------

    def _throttle(self) -> None:
        wait = random.uniform(config.REQUEST_DELAY_MIN, config.REQUEST_DELAY_MAX)
        elapsed = time.time() - self._last_request
        if elapsed < wait:
            time.sleep(wait - elapsed)
        self._last_request = time.time()

    def _goto(self, url: str, wait_until: str = "domcontentloaded"):
        """Navigate and swallow nav timeouts (heavy SPA pages may never reach
        'load'); callers verify readiness via a selector or the URL afterwards."""
        page = self.page
        try:
            page.goto(url, wait_until=wait_until, timeout=config.NAV_TIMEOUT_MS)
        except Exception:
            pass
        return page

    @staticmethod
    def _safe_title(page) -> str:
        try:
            return page.title()
        except Exception:
            return ""

    # --- auth detection ---------------------------------------------------

    def cookies(self) -> dict[str, str]:
        if self._context is None:
            return {}
        return {c["name"]: c["value"] for c in self._context.cookies()}

    @staticmethod
    def _looks_like_login(url: str, title: str) -> bool:
        u = (url or "").lower()
        t = (title or "").lower()
        return any(h in u for h in config.LOGIN_URL_HINTS) or "sign in" in t

    def _authed_page(self):
        """Any open page on the Westlaw app host that is NOT a login/SSO host.
        Scanning all pages handles SSO flows that finish in a new tab."""
        if self._context is None:
            return None
        for pg in self._context.pages:
            low = (pg.url or "").lower()
            if config.APP_HOST in low and not any(
                h in low for h in config.LOGIN_URL_HINTS
            ):
                return pg
        return None

    def _on_app(self) -> bool:
        """Passively adopt an open authenticated app page (never navigates)."""
        pg = self._authed_page()
        if pg is not None:
            self._page = pg
            return True
        return False

    def is_authed(self) -> bool:
        """Passive check (no navigation): an app page is open AND a token is present.
        Safe to call frequently / from a loop."""
        if self._on_app():
            return self.read_token() is not None
        return False

    def _entry_urls(self) -> list[str]:
        """Where to navigate to (re)establish a session: the app (fast re-mint via
        live cookies) first, then the HKU institutional launch link (deterministic
        auto-auth via the HKU session/IP)."""
        out = [config.BASE_URL]
        if config.LOGIN_ENTRY_URL and config.LOGIN_ENTRY_URL not in out:
            out.append(config.LOGIN_ENTRY_URL)
        return out

    def _navigate_for_token(self, url: str) -> str | None:
        """Navigate to ``url`` (an app or institutional-launch URL), let the
        redirect chain settle, and return the x-umu-token if one appears."""
        self._throttle()
        pg = self._authed_page() or self.page
        try:
            pg.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        except Exception:
            pass
        try:
            pg.wait_for_function(
                f"() => !!sessionStorage.getItem({config.TOKEN_STORAGE_KEY!r})",
                timeout=config.NAV_TIMEOUT_MS,
            )
        except Exception:
            pass
        return self.read_token()

    def is_logged_in(self) -> bool:
        """One-shot active check: try the app, then the HKU launch link; True if we
        land authenticated with a live token. Do NOT call in a polling loop."""
        for url in self._entry_urls():
            tok = self._navigate_for_token(url)
            if tok and jwt.token_status(
                    tok, skew_seconds=config.TOKEN_SKEW_SECONDS)["valid"]:
                self._on_app()
                return True
        return False

    def begin_login(self) -> None:
        """Start the browser and open the HKU launch link once to kick off the
        institutional flow (no waiting)."""
        self.start()
        url = (self.page.url or "").lower()
        mid_sso = bool(url) and url != "about:blank" and config.APP_HOST not in url
        if not self._on_app() and not mid_sso:
            self._goto(config.LOGIN_ENTRY_URL)

    def wait_for_login(self, poll_seconds: int = 2) -> None:
        """Open the app once to trigger SSO, then wait passively until the user
        finishes (or presses Enter). Does not re-navigate while waiting."""
        self.begin_login()
        print(
            "\n>>> A browser window is open at the HKU Library Westlaw Asia launch "
            "link. If it doesn't sign you in automatically, complete the HKU login "
            "(or open your own library link) in that window.\n>>> I'll continue "
            "automatically once you're in — or press Enter here to continue now.  "
            "(Ctrl+C to cancel.)"
        )
        signal = {"enter": False}

        def _watch_enter() -> None:
            try:
                input()
                signal["enter"] = True
            except (EOFError, RuntimeError):
                pass  # no stdin (non-interactive) — rely on auto-detection

        threading.Thread(target=_watch_enter, daemon=True).start()
        waited = 0
        while not self.is_authed() and not signal["enter"]:
            time.sleep(poll_seconds)
            waited += poll_seconds
            if waited % 20 == 0:
                cur = ((self._page.url if self._page else "") or "")[:70]
                print(f"    …still waiting ({waited}s). Current page: {cur}  "
                      f"(or press Enter to continue)")
        print(">>> Login detected. Continuing.\n" if self.is_authed()
              else ">>> Continuing on your signal.\n")

    # --- token ------------------------------------------------------------

    def read_token(self) -> str | None:
        """The x-umu-token from sessionStorage on an authed app page (or None)."""
        pg = self._authed_page()
        if pg is None:
            return None
        try:
            return pg.evaluate(
                f"() => sessionStorage.getItem({config.TOKEN_STORAGE_KEY!r})"
            )
        except Exception:
            return None

    def token_status(self) -> dict:
        tok = self.read_token()
        return (jwt.token_status(tok, skew_seconds=config.TOKEN_SKEW_SECONDS)
                if tok else {"valid": None, "reason": "no_token", "expires_at": None})

    def ensure_token_fresh(self) -> str:
        """Return a currently-valid x-umu-token, re-minting without interaction if it
        is missing or within the skew window of expiry: first by reloading the app
        (live cookies), then via the HKU launch link (institutional auto-auth).
        Raises SessionExpired if a fresh token cannot be obtained (re-login needed)."""
        tok = self.read_token()
        if tok and jwt.token_status(tok, skew_seconds=config.TOKEN_SKEW_SECONDS)["valid"]:
            return tok
        for url in self._entry_urls():
            tok = self._navigate_for_token(url)
            if tok and jwt.token_status(
                    tok, skew_seconds=config.TOKEN_SKEW_SECONDS)["valid"]:
                return tok
        raise SessionExpired("token could not be re-minted (re-login required)")

    # --- fetch ------------------------------------------------------------

    def request_json(self, url: str, *, method: str = "GET",
                     referer: str | None = None) -> dict:
        """Authenticated JSON API call via the browser request context (reuses the
        logged-in cookies + replays the x-umu-token). Returns parsed JSON; raises
        SessionExpired / BlockedError / ContentNotFound on auth/challenge/HTTP errors."""
        self.start()
        self._throttle()
        token = self.ensure_token_fresh()
        headers = {
            config.TOKEN_HEADER: token,
            config.DISABLE_TRAIL_HEADER: "false",
            "accept": config.API_ACCEPT,
        }
        if referer:
            headers["referer"] = referer
        resp = self._context.request.fetch(
            url, method=method, headers=headers, timeout=config.API_TIMEOUT_MS
        )
        if resp.status in (401, 403):
            raise SessionExpired(f"HTTP {resp.status} from {url}")
        if resp.status in (429, 503) or self._looks_blocked(resp):
            raise BlockedError(f"HTTP {resp.status} (challenge/rate-limit) from {url}")
        if resp.status == 404:
            raise NotFound(f"HTTP 404 from {url}")
        if not resp.ok:
            raise ContentNotFound(f"HTTP {resp.status} from {url}")
        try:
            return resp.json()
        except Exception as exc:
            raise ContentNotFound(f"non-JSON response from {url}: {exc}") from exc

    def get_page_html(self, url: str) -> str:
        """Navigate to a page and return its full rendered HTML (DOM TOC fallback)."""
        self._throttle()
        page = self._goto(url)
        if self._looks_like_login(page.url, self._safe_title(page)):
            raise SessionExpired(f"redirected to login while loading {url}")
        return page.content()

    @staticmethod
    def _looks_blocked(resp) -> bool:
        ct = (resp.headers.get("content-type") or "").lower()
        if "application/json" in ct:
            return False
        if "text/html" in ct:                       # a JSON endpoint returning HTML == challenge
            try:
                body = (resp.text() or "").lower()
            except Exception:
                return False
            return any(h in body for h in config.BLOCK_TEXT_HINTS)
        return False
