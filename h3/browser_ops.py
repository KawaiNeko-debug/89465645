"""Small Playwright helpers that enforce an outer timeout on page JS."""


def evaluate_with_timeout(page, script, arg=None, timeout_ms: int = 20000):
    """Run page JavaScript with a hard timeout.

    ``page.evaluate`` has no timeout argument in Playwright.  If the renderer
    blocks or a page-level promise never settles, the Python call can hang
    until the whole Actions job is killed.  ``locator.evaluate`` does accept
    a timeout and raises TimeoutError instead, letting the caller mark the
    component incomplete and continue.  Fake pages in unit tests only provide
    ``page.evaluate``, so keep that as the compatibility fallback.
    """
    locator_factory = getattr(page, "locator", None)
    is_real_playwright_page = type(page).__module__.startswith("playwright.")
    if is_real_playwright_page and callable(locator_factory):
        try:
            locator = locator_factory("html")
        except Exception:
            locator = None
        evaluate = getattr(locator, "evaluate", None)
        if callable(evaluate):
            return evaluate(script, arg, timeout=max(1, int(timeout_ms)))
    return page.evaluate(script, arg)
