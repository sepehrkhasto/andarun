from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .invites import ALPHABET, generate_code, hash_code, normalize_code
from .models import Invite, User

PASSWORD = "a-long-Test-passphrase-42"


def make_invite(hours=48):
    code = generate_code()
    Invite.objects.create(code_hash=hash_code(code), expires_at=timezone.now() + timedelta(hours=hours))
    return code


class InviteCodeTests(TestCase):
    def test_format_and_alphabet(self):
        code = generate_code()
        self.assertRegex(code, r"^[A-Z0-9]{4}(-[A-Z0-9]{4}){3}$")
        self.assertTrue(set(code.replace("-", "")) <= set(ALPHABET))

    def test_normalize_accepts_lowercase_and_spaces(self):
        self.assertEqual(hash_code("abcd efgh-jkmn pqrs"), hash_code("ABCD-EFGH-JKMN-PQRS"))
        self.assertEqual(normalize_code(" ab-cd "), "ABCD")

    def test_command_prints_code_and_stores_only_hash(self):
        out = StringIO()
        call_command("create_invite", stdout=out)
        code = out.getvalue().splitlines()[0]
        invite = Invite.objects.get()
        self.assertEqual(invite.code_hash, hash_code(code))
        self.assertNotIn(normalize_code(code), invite.code_hash)

    @override_settings(ROOM_MAX_MEMBERS=1)
    def test_command_refuses_when_room_is_full(self):
        User.objects.create_user("owner", PASSWORD)
        with self.assertRaises(Exception):
            call_command("create_invite", stdout=StringIO())


class SignupTests(TestCase):
    url = reverse("accounts:signup")

    def post(self, code, username="ali"):
        return self.client.post(self.url, {
            "invite_code": code, "username": username,
            "password1": PASSWORD, "password2": PASSWORD, "pseudonym": "on",
        })

    def test_valid_invite_creates_user_and_logs_in(self):
        code = make_invite()
        response = self.post(code.lower(), username="Ali")
        self.assertRedirects(response, reverse("chat:room"))
        user = User.objects.get(username="ali")
        invite = Invite.objects.get()
        self.assertEqual(invite.used_by, user)
        self.assertEqual(invite.status, "used")

    def test_code_works_only_once(self):
        code = make_invite()
        self.post(code)
        self.client.logout()
        response = self.post(code, username="reza")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="reza").exists())

    def test_expired_code_is_rejected(self):
        code = make_invite(hours=-1)
        self.post(code)
        self.assertFalse(User.objects.exists())

    def test_bad_code_hides_username_errors(self):
        User.objects.create_user("taken", PASSWORD)
        response = self.post("WRONG-CODE", username="taken")
        errors = response.context["form"].errors
        self.assertEqual(list(errors), ["invite_code"])

    @override_settings(ROOM_MAX_MEMBERS=1)
    def test_full_room_rejects_signup(self):
        User.objects.create_user("owner", PASSWORD)
        code = make_invite()
        self.post(code)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Invite.objects.get().status, "open")


class LoginTests(TestCase):
    def test_login_is_case_insensitive(self):
        User.objects.create_user("ali", PASSWORD)
        response = self.client.post(reverse("accounts:login"), {"username": "ALI", "password": PASSWORD})
        self.assertRedirects(response, reverse("chat:room"))

    def test_room_needs_login(self):
        response = self.client.get(reverse("chat:room"))
        self.assertEqual(response.status_code, 302)


class PseudonymTests(TestCase):
    def test_signup_needs_pseudonym_confirmation(self):
        code = make_invite()
        response = self.client.post(reverse("accounts:signup"), {
            "invite_code": code, "username": "ali",
            "password1": PASSWORD, "password2": PASSWORD,
        })
        self.assertIn("pseudonym", response.context["form"].errors)
        self.assertFalse(User.objects.exists())
        self.assertEqual(Invite.objects.get().status, "open")

