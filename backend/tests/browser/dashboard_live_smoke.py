"""Run directly on Windows with Playwright and Microsoft Edge installed."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


STATIC = Path(__file__).resolve().parents[2] / "app/static/v3"
ORIGIN = "http://trustlog.test"
NOW = "2026-12-04T17:00:00Z"


def anchor(block_id, status, reason=None):
    return {
        "block_id": block_id,
        "submission_id": f"invio-{block_id}",
        "source_id": "pam-demo",
        "event_count": 2,
        "anchor_status": status,
        "confirmed_at": NOW if status == "confirmed" else None,
        "reason": reason,
        "attempts": 5 if status == "failed" else 1,
        "next_retry_at": NOW,
    }


def main():
    summary = {
        "acquisition_open": False,
        "updated_at": NOW,
        "recent_blocks": [anchor(1, "confirmed")],
        "incidents": [
            anchor(2, "failed", "Tentativi esauriti"),
            anchor(3, "pending", "Timeout temporaneo"),
        ],
    }
    modules = {
        f"/dashboard/{name}": STATIC / "dashboard" / name
        for name in ("page.mjs", "live.mjs", "api.mjs")
    }

    def serve(route):
        path = route.request.url.removeprefix(ORIGIN)
        if path == "/":
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <!doctype html><html lang="it"><meta charset="utf-8">
                <link rel="stylesheet" href="/shared/style.css">
                <main id="view"></main>
                <script type="module">
                    import { dashboard } from "/dashboard/page.mjs";
                    dashboard(document.querySelector("#view"), {dashboardMode: "live"});
                </script></html>
            """)
        elif path == "/api/v3/admin/dashboard":
            route.fulfill(json=summary)
        elif path in modules:
            route.fulfill(path=modules[path], content_type="text/javascript")
        elif path == "/shared/style.css":
            route.fulfill(path=STATIC / "shared/style.css", content_type="text/css")
        else:
            route.fulfill(status=404, body="")

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            page.route(f"{ORIGIN}/**", serve)
            page.goto(ORIGIN)
            expect(page.get_by_text("Sospese", exact=True)).to_be_visible()

            critical = page.locator("section.alert").filter(has_text="Blocco 2")
            expect(critical.get_by_text("Critico", exact=True)).to_be_visible()
            expect(critical.get_by_text("Tentativi esauriti")).to_be_visible()
            expect(critical.get_by_text("Prossimo tentativo previsto", exact=False)).to_have_count(0)

            pending = page.locator("section.card").filter(has_text="Blocco 3")
            expect(pending.get_by_text("In attesa", exact=True)).to_be_visible()
            expect(pending.get_by_text("Timeout temporaneo")).to_be_visible()
            expect(pending.get_by_text("Prossimo tentativo previsto", exact=False)).to_be_visible()
            expect(pending.get_by_text("Critico", exact=True)).to_have_count(0)

            confirmed = page.locator("article").filter(has_text="Blocco 1")
            expect(confirmed.get_by_text("Blocco 1 · pam-demo")).to_be_visible()
            expect(confirmed.get_by_text("2 log · Confermato il", exact=False)).to_be_visible()
            expect(confirmed.get_by_role("link", name="Verifica questi log")).to_have_attribute(
                "href", "#verify?block_id=1"
            )
        finally:
            browser.close()


if __name__ == "__main__":
    main()
