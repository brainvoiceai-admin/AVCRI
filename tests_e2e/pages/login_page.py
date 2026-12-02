"""Page Object for `/authentication/login/` (`templates/login.html`)."""

from playwright.sync_api import Page, expect


class LoginPage:
    URL_PATH = "/authentication/login/"

    def __init__(self, page: Page, base_url: str):
        self.page = page
        self.base_url = base_url.rstrip("/")

    @property
    def form(self):
        return self.page.locator("#loginForm")

    @property
    def username_input(self):
        return self.page.locator("#username")

    @property
    def password_input(self):
        return self.page.locator("#password")

    @property
    def submit_button(self):
        return self.page.locator("#loginForm button.login-btn[type='submit']")

    @property
    def error_messages(self):
        return self.page.locator("#messageContainer .message.error")

    def open(self, next_path: str | None = None):
        url = f"{self.base_url}{self.URL_PATH}"
        if next_path:
            url = f"{url}?next={next_path}"
        self.page.goto(url, wait_until="domcontentloaded")
        expect(self.form).to_be_visible()

    def submit_credentials(self, username: str, password: str):
        self.username_input.fill(username)
        self.password_input.fill(password)
        self.submit_button.click()

    def login_and_expect_profile_redirect(self, username: str, password: str):
        self.submit_credentials(username, password)
        self.page.wait_for_url(f"{self.base_url}/authentication/profile/**")
