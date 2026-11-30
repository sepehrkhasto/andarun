"""Security tests that cover the whole site: headers, rate limits, access."""
import json

from django.contrib.auth.hashers import identify_hasher
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from chat.models import Room
from accounts.models import RateLimit, User

PASSWORD = "a-long-Test-passphrase-42"


class HeaderTests(TestCase):
    def test_security_headers_on_every_page(self):
        response = self.client.get(reverse("accounts:login"))
        csp = response["Content-Security-Policy"]
        for directive in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "base-uri 'none'"):
            self.assertIn(directive, csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("camera=()", response["Permissions-Policy"])
        self.assertEqual(response["Cross-Origin-Resource-Policy"], "same-origin")

    def test_room_page_requires_trusted_types(self):
        user = User.objects.create_user("ali", PASSWORD)
        self.client.force_login(user)
        response = self.client.get(reverse("chat:room"))
        self.assertIn("require-trusted-types-for 'script'", response["Content-Security-Policy"])
        # no inline script on the page that holds the key
        self.assertNotIn("<script>", response.content.decode())


class AuthHardeningTests(TestCase):
    def test_new_passwords_use_argon2(self):
        user = User.objects.create_user("ali", PASSWORD)
        self.assertEqual(identify_hasher(user.password).algorithm, "argon2")

    def test_short_passwords_are_allowed_down_to_four(self):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError
        validate_password("1234")                 # the group's choice
        with self.assertRaises(ValidationError):
            validate_password("123")

    def test_login_is_rate_limited(self):
        User.objects.create_user("ali", PASSWORD)
        url = reverse("accounts:login")
        for _ in range(5):
            self.assertEqual(self.client.post(url, {"username": "ali", "password": "wrong"}).status_code, 200)
        response = self.client.post(url, {"username": "ali", "password": PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)

    def test_successful_login_resets_the_counter(self):
        User.objects.create_user("ali", PASSWORD)
        url = reverse("accounts:login")
        for _ in range(4):
            self.client.post(url, {"username": "ali", "password": "wrong"})
        self.client.post(url, {"username": "ali", "password": PASSWORD})
        self.client.logout()
        for _ in range(4):
            self.assertEqual(self.client.post(url, {"username": "ali", "password": "wrong"}).status_code, 200)

    def test_rate_limit_table_holds_no_identifiers(self):
        self.client.post(reverse("accounts:login"), {"username": "ali", "password": "x"})
        for row in RateLimit.objects.all():
            self.assertNotIn("ali", row.key)
            self.assertNotIn("127.0.0.1", row.key)
            self.assertEqual(len(row.key), 64)

    def test_signup_is_rate_limited(self):
        url = reverse("accounts:signup")
        for _ in range(10):
            self.client.post(url, {"invite_code": "x"})
        self.assertEqual(self.client.post(url, {"invite_code": "x"}).status_code, 429)

    def test_disabled_account_loses_access_at_once(self):
        user = User.objects.create_user("ali", PASSWORD)
        self.client.force_login(user)
        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertEqual(self.client.get(reverse("chat:api_messages", args=[1])).status_code, 401)
        self.assertEqual(self.client.get(reverse("chat:room")).status_code, 302)

    def test_logout_needs_post(self):
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)

    def test_large_bodies_are_refused(self):
        user = User.objects.create_user("ali", PASSWORD)
        self.client.force_login(user)
        room = Room.objects.create(name="r")
        room.members.add(user)
        body = json.dumps({"ciphertext": "A" * 70_000})
        response = self.client.post(reverse("chat:api_messages", args=[room.id]), body, content_type="application/json")
        self.assertIn(response.status_code, (400, 413))


class ApiRateLimitTests(TestCase):
    def test_sending_is_rate_limited(self):
        user = User.objects.create_user("ali", PASSWORD)
        self.client.force_login(user)
        url = reverse("chat:api_messages", args=[1])
        codes = [self.client.post(url, "{}", content_type="application/json").status_code for _ in range(61)]
        self.assertEqual(codes[-1], 429)
        self.assertNotIn(429, codes[:-1])


@override_settings(CLIENT_IP_HEADER="HTTP_X_REAL_IP")
class ClientIpTests(TestCase):
    def test_limits_are_per_real_ip(self):
        url = reverse("accounts:login")
        a, b = Client(HTTP_X_REAL_IP="203.0.113.1"), Client(HTTP_X_REAL_IP="203.0.113.2")
        for _ in range(20):
            a.post(url, {"username": f"u{_}", "password": "x"})
        self.assertEqual(a.post(url, {"username": "z", "password": "x"}).status_code, 429)
        self.assertEqual(b.post(url, {"username": "z", "password": "x"}).status_code, 200)
