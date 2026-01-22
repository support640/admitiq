import os

import pytest


BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:5000")
ADMIN_EMAIL = os.getenv("DEMO_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.getenv("DEMO_PASSWORD", "Password123!")


@pytest.mark.e2e
def test_smoke_login_and_view_report(page):
    page.goto(f"{BASE_URL}/login")
    page.fill('input[name="email"]', ADMIN_EMAIL)
    page.fill('input[name="password"]', PASSWORD)
    page.click('button[type="submit"]')

    page.wait_for_url(f"{BASE_URL}/")
    page.get_by_text("Recent reports").wait_for()

    page.get_by_role("link", name="View").first.click()
    page.get_by_text("Decision audit").wait_for()
