import os

import pytest


BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:5000")
ADMIN_EMAIL = os.getenv("DEMO_ADMIN_EMAIL", "admin@example.com")
REVIEWER_EMAIL = os.getenv("DEMO_REVIEWER_EMAIL", "reviewer@example.com")
PASSWORD = os.getenv("DEMO_PASSWORD", "Password123!")


def login(page, email, password):
    page.goto(f"{BASE_URL}/login")
    page.fill('input[name="email"]', email)
    page.fill('input[name="password"]', password)
    page.click('button[type="submit"]')
    page.wait_for_url(f"{BASE_URL}/")


@pytest.mark.e2e
def test_smoke_login_and_view_report(page):
    login(page, ADMIN_EMAIL, PASSWORD)
    page.get_by_text("Recent reports").wait_for()
    page.get_by_role("link", name="View").first.click()
    page.get_by_text("Decision audit").wait_for()


@pytest.mark.e2e
def test_reviewer_submit_and_admin_verify(page):
    login(page, REVIEWER_EMAIL, PASSWORD)
    page.get_by_role("link", name="View").first.click()
    page.get_by_role("button", name="Accept / Decline").click()
    page.locator("#decisionModal").wait_for(state="visible")
    page.locator("#decisionModal").get_by_role("button", name="Accept").click()
    page.get_by_text("Decision submitted for admin verification.").wait_for()

    page.context.clear_cookies()
    login(page, ADMIN_EMAIL, PASSWORD)
    page.goto(f"{BASE_URL}/org/decisions")
    page.get_by_role("button", name="Verify").first.click()
    page.get_by_text("Decision verified.").wait_for()

    page.goto(f"{BASE_URL}/")
    page.get_by_text("Verified").first.wait_for()


@pytest.mark.e2e
def test_facility_filter(page):
    login(page, ADMIN_EMAIL, PASSWORD)
    page.get_by_label("Facility").select_option(label="North Campus")
    page.get_by_text("Jane Smith").wait_for()


@pytest.mark.e2e
def test_admin_add_facility_and_user_access(page):
    login(page, ADMIN_EMAIL, PASSWORD)
    page.goto(f"{BASE_URL}/org/facilities")
    page.fill('input[name="name"]', "East Campus")
    page.click('button[type="submit"]')
    page.get_by_text("Facility added.").wait_for()

    page.goto(f"{BASE_URL}/org/users")
    page.get_by_label("East Campus").first.check()
    page.get_by_role("button", name="Save access").first.click()
    page.get_by_text("User access updated.").wait_for()
