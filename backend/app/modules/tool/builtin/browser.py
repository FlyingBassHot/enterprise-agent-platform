"""Headless Chromium automation for the platform_browser tool.

One browser session per tool call with a fresh temporary profile. Navigation is
restricted to http(s); file://, chrome:// and other schemes are rejected before
a driver starts. Downloads are denied both by preference and by CDP. The tool is
high risk: the policy layer requires human approval before the handler runs.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from typing import Any
from urllib.parse import urlsplit

from app.core.config import get_settings
from app.core.contracts import ToolContext
from app.core.exceptions import ToolError

TOOL_NAME = "platform_browser"
MAX_ACTIONS = 20
MIN_TEXT_CHARS = 500
HARD_MAX_TEXT_CHARS = 30_000
MAX_URL_CHARS = 4096
MAX_SELECTOR_CHARS = 500
MAX_TYPE_CHARS = 4000
MAX_KEY_CHARS = 50
_ACTION_TYPES = {"click", "type", "wait", "press"}
_TEXT_SCRIPT = "return document.body ? document.body.innerText : ''"


def _validate_url(value: str) -> str:
    url = value.strip()
    if not url:
        raise ToolError("url is required")
    if len(url) > MAX_URL_CHARS:
        raise ToolError(f"url exceeds {MAX_URL_CHARS} characters")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ToolError(f"Invalid URL: {exc}") from exc
    if parts.scheme.lower() not in {"http", "https"}:
        raise ToolError(
            "Only http and https URLs are allowed; file://, chrome:// and "
            "other schemes are blocked"
        )
    if not parts.hostname:
        raise ToolError("URL must include a host")
    if parts.username or parts.password:
        raise ToolError("URL credentials are not allowed")
    return url


def _normalize_actions(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ToolError("actions must be a list")
    if len(raw) > MAX_ACTIONS:
        raise ToolError(f"actions may contain at most {MAX_ACTIONS} entries")
    actions: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ToolError(f"action {index} must be an object")
        kind = str(item.get("type") or "").strip().lower()
        if kind not in _ACTION_TYPES:
            raise ToolError(
                f"action {index} has unsupported type {kind!r}; "
                f"allowed: {', '.join(sorted(_ACTION_TYPES))}"
            )
        selector = str(item.get("selector") or "").strip()
        if kind in {"click", "type", "wait"} and not selector:
            raise ToolError(f"action {index} ({kind}) requires a CSS selector")
        if len(selector) > MAX_SELECTOR_CHARS:
            raise ToolError(f"action {index} selector is too long")
        action: dict[str, Any] = {"type": kind}
        if selector:
            action["selector"] = selector
        if kind == "type":
            text = item.get("text")
            if not isinstance(text, str):
                raise ToolError(f"action {index} (type) requires a text string")
            if len(text) > MAX_TYPE_CHARS:
                raise ToolError(f"action {index} text is too long")
            action["text"] = text
        if kind == "press":
            key = str(item.get("key") or "").strip()
            if not key:
                raise ToolError(f"action {index} (press) requires a key")
            if len(key) > MAX_KEY_CHARS:
                raise ToolError(f"action {index} key is too long")
            action["key"] = key
        actions.append(action)
    return actions


def _text_limit(arguments: dict[str, Any], ceiling: int) -> int:
    requested = arguments.get("max_chars")
    if requested is None:
        limit = ceiling
    else:
        try:
            limit = int(requested)
        except (TypeError, ValueError) as exc:
            raise ToolError("max_chars must be an integer") from exc
    return max(MIN_TEXT_CHARS, min(limit, ceiling, HARD_MAX_TEXT_CHARS))


async def browser_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    settings = get_settings()
    if not settings.browser_enabled:
        raise ToolError(
            "Browser automation is disabled; set APP_BROWSER_ENABLED=true"
        )
    url = _validate_url(str(arguments.get("url") or ""))
    actions = _normalize_actions(arguments.get("actions"))
    timeout = max(1, int(settings.browser_timeout_seconds))
    ceiling = max(MIN_TEXT_CHARS, int(settings.browser_max_text_chars))
    limit = _text_limit(arguments, ceiling)
    return await asyncio.to_thread(
        _run_browser_session, url, actions, limit, timeout
    )


def _run_browser_session(
    url: str, actions: list[dict[str, Any]], limit: int, timeout: int
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="platform-browser-") as profile_dir:
        driver = None
        try:
            driver = _create_driver(profile_dir, timeout)
            try:
                driver.execute_cdp_cmd(
                    "Page.setDownloadBehavior", {"behavior": "deny"}
                )
            except Exception:  # noqa: BLE001 - not every driver supports CDP
                pass
            _navigate(driver, url, timeout)
            action_errors = _run_actions(driver, actions, timeout)
            final_url = _final_url(driver, url)
            title = _page_title(driver)
            text = _visible_text(driver)
            return {
                "url": final_url,
                "final_url": final_url,
                "title": title,
                "text": text[:limit],
                "truncated": len(text) > limit,
                "total_chars": len(text),
                "action_errors": action_errors,
            }
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:  # noqa: BLE001 - cleanup must never mask the result
                    pass


def _create_driver(profile_dir: str, timeout: int) -> Any:
    """Build a headless Chrome driver. Tests monkeypatch this seam."""

    try:
        from selenium import webdriver
        from selenium.common.exceptions import WebDriverException
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise ToolError(
            "Selenium is not installed; install project dependencies or set "
            "APP_BROWSER_ENABLED=false"
        ) from exc

    driver_path = shutil.which("chromedriver")
    if not driver_path:
        raise ToolError(
            "chromedriver was not found on PATH; install a ChromeDriver matching "
            "the installed Chromium or set APP_BROWSER_ENABLED=false"
        )
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-background-networking")
    options.add_argument("--disable-sync")
    options.add_argument("--metrics-recording-only")
    options.add_argument("--mute-audio")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--no-first-run")
    options.add_argument(f"--user-data-dir={profile_dir}")
    binary = (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("google-chrome")
        or shutil.which("google-chrome-stable")
    )
    if binary:
        options.binary_location = binary
    options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": profile_dir,
            "download.prompt_for_download": False,
            "profile.default_content_setting_values.automatic_downloads": 2,
        },
    )
    try:
        driver = webdriver.Chrome(
            service=Service(executable_path=driver_path), options=options
        )
    except WebDriverException as exc:
        detail = getattr(exc, "msg", None) or str(exc)
        raise ToolError(f"Failed to start headless Chromium: {detail}") from exc
    try:
        driver.set_page_load_timeout(timeout)
        driver.set_script_timeout(timeout)
    except Exception:
        try:
            driver.quit()
        except Exception:  # noqa: BLE001 - cleanup must not mask the setup error
            pass
        raise
    return driver


def _navigate(driver: Any, url: str, timeout: int) -> None:
    from selenium.common.exceptions import TimeoutException, WebDriverException

    try:
        driver.set_page_load_timeout(timeout)
        driver.set_script_timeout(timeout)
        driver.get(url)
    except TimeoutException as exc:
        raise ToolError(
            f"Page did not finish loading within {timeout}s: {url}"
        ) from exc
    except WebDriverException as exc:
        detail = getattr(exc, "msg", None) or str(exc)
        raise ToolError(f"Browser navigation failed for {url}: {detail}") from exc


def _run_actions(
    driver: Any, actions: list[dict[str, Any]], timeout: int
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        try:
            _perform_action(driver, action, timeout)
        except Exception as exc:  # noqa: BLE001 - action failures are reported
            errors.append(
                {
                    "index": index,
                    "type": action["type"],
                    "error": _short_error(exc),
                }
            )
    return errors


def _perform_action(driver: Any, action: dict[str, Any], timeout: int) -> None:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    kind = action["type"]
    selector = action.get("selector")
    wait = WebDriverWait(driver, timeout)
    if kind == "click":
        wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector))).click()
    elif kind == "type":
        element = wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, selector))
        )
        element.clear()
        element.send_keys(action["text"])
    elif kind == "wait":
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))
    elif kind == "press":
        key = _key_constant(action["key"])
        if selector:
            element = wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, selector))
            )
            element.send_keys(key)
        else:
            driver.switch_to.active_element.send_keys(key)


def _key_constant(value: str) -> str:
    from selenium.webdriver.common.keys import Keys

    mapping = {
        "enter": Keys.ENTER,
        "return": Keys.ENTER,
        "tab": Keys.TAB,
        "escape": Keys.ESCAPE,
        "esc": Keys.ESCAPE,
        "space": Keys.SPACE,
        "backspace": Keys.BACKSPACE,
        "delete": Keys.DELETE,
        "arrowup": Keys.ARROW_UP,
        "arrowdown": Keys.ARROW_DOWN,
        "arrowleft": Keys.ARROW_LEFT,
        "arrowright": Keys.ARROW_RIGHT,
        "home": Keys.HOME,
        "end": Keys.END,
        "pageup": Keys.PAGE_UP,
        "pagedown": Keys.PAGE_DOWN,
    }
    return mapping.get(value.strip().lower(), value)


def _final_url(driver: Any, fallback: str) -> str:
    try:
        value = str(driver.current_url or fallback)
    except Exception:  # noqa: BLE001 - fall back to the requested URL
        value = fallback
    return _validate_url(value)


def _page_title(driver: Any) -> str:
    try:
        return str(driver.title or "").strip()[:500]
    except Exception:  # noqa: BLE001 - title is best effort
        return ""


def _visible_text(driver: Any) -> str:
    try:
        text = driver.execute_script(_TEXT_SCRIPT)
    except Exception:  # noqa: BLE001 - fall back to the rendered body text
        try:
            from selenium.webdriver.common.by import By

            text = driver.find_element(By.TAG_NAME, "body").text
        except Exception:  # noqa: BLE001 - no readable text is not fatal
            text = ""
    return str(text or "").strip()


def _short_error(exc: Exception, limit: int = 300) -> str:
    detail = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
    return " ".join(str(detail).split())[:limit]


__all__ = ["TOOL_NAME", "browser_tool"]
