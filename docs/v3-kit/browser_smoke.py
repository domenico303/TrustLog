"""Con preview attiva su localhost:8765; python browser_smoke.py."""
from playwright.sync_api import sync_playwright, expect

with sync_playwright() as runtime:
    browser = runtime.chromium.launch()
    page = browser.new_page()
    page.goto("http://127.0.0.1:8765/#reports")
    expect(page.get_by_role("button", name="Accedi alla console")).to_be_visible()
    page.get_by_role("button", name="Accedi alla console").click()
    expect(page.get_by_text("Critico · Blocco 2 non ancorato")).to_be_visible()
    page.locator("#state").select_option("normal")
    page.get_by_text("Verifica questi log").click()
    page.get_by_text("Avvia verifica").click()
    expect(page.get_by_text("L3 · Non richiesto")).to_be_visible()
    saved = page.url
    page.reload()
    expect(page.get_by_text("L3 · Non richiesto")).to_be_visible()
    assert page.url == saved
    page.locator("#state").select_option("missing")
    page.get_by_role("link", name="Verifica", exact=True).click()
    page.get_by_label("Completa · anche L3").check()
    page.get_by_text("Avvia verifica").click()
    expect(page.get_by_text("Blocco 2 · Assente nel database")).to_be_visible()
    page.get_by_role("button", name="Esci").click()
    page.goto(saved)
    expect(page.get_by_role("button", name="Accedi alla console")).to_be_visible()
    browser.close()
    print("OK: login, dashboard, verifica, report, refresh e logout.")
