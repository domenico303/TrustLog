"""Optional Chromium smoke test. Start the security preview before running."""
import os
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8767/security-assets/login/preview.html"
with sync_playwright() as driver:
    browser = driver.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                                     args=["--disable-gpu"])
    page = browser.new_page()
    for route in ("dashboard", "verify", "reports"):
        page.goto(f"{URL}#{route}")
        page.wait_for_url("**/preview.html#login")
        page.locator("form.loginform").wait_for()
    page.locator('[name="login"]').fill("demo-admin")
    page.locator('[name="password"]').fill("wrong")
    page.get_by_role("button", name="Accedi").click()
    page.get_by_text("Credenziali non valide.").wait_for()
    page.locator('[name="password"]').fill("trustlog-demo")
    page.get_by_role("button", name="Accedi").click()
    page.get_by_role("heading", name="Dashboard", exact=True).wait_for()
    page.reload()
    page.get_by_role("heading", name="Dashboard", exact=True).wait_for()
    page.get_by_role("button", name="Esci").click()
    page.locator("form.loginform").wait_for()
    assert page.request.get("http://127.0.0.1:8767/api/v2/admin/session").status == 401
    page.locator('[name="login"]').fill("demo-admin")
    page.locator('[name="password"]').fill("trustlog-demo")
    page.get_by_role("button", name="Accedi").click()
    page.get_by_role("heading", name="Dashboard", exact=True).wait_for()
    csrf = page.request.get("http://127.0.0.1:8767/api/v2/admin/session").json()["csrf_token"]
    page.request.post("http://127.0.0.1:8767/auth/logout", form={"csrf": csrf})
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.locator("form.loginform").wait_for()
    browser.close()
    print("OK: 3 accessi diretti, credenziali errate, login, refresh, logout e API revocata")
