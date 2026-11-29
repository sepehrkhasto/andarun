import base64
import json
import os
from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from accounts import ratelimit
from . import models
from .models import Message, RoomKey, RoomSettings

PASSWORD = "a-long-Test-passphrase-42"
MESSAGES = reverse("chat:api_messages")
ROOM_KEY = reverse("chat:api_room_key")
SETTINGS = reverse("chat:api_settings")


def b64(n):
    return base64.b64encode(os.urandom(n)).decode()


def key_payload(**extra):
    return {"salt": b64(16), "iterations": 600_000, "check_iv": b64(12),
            "check_ciphertext": b64(48), **extra}


class ChatApiTests(TestCase):
    def setUp(self):
        ratelimit._local_counters.clear()   # the poll limiter lives in memory, not in the test database
        models._purge["at"] = 0.0
        self.owner = User.objects.create_user("owner", PASSWORD, is_staff=True)
        self.ali = User.objects.create_user("ali", PASSWORD)
        self.client.force_login(self.ali)
        self.key = RoomKey.objects.create(**key_payload())

    def post_json(self, url, data, client=None):
        return (client or self.client).post(url, json.dumps(data), content_type="application/json")

    def send(self, size=256, **extra):
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(size + 16), **extra}
        return self.post_json(MESSAGES, data)

    def test_needs_login(self):
        self.assertEqual(Client().get(MESSAGES).status_code, 401)
        self.assertEqual(Client().get(ROOM_KEY).status_code, 401)

    def test_csrf_is_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.ali)
        self.assertEqual(client.post(MESSAGES, "{}", content_type="application/json").status_code, 403)

    def test_send_and_poll(self):
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send(512).status_code, 201)
        data = self.client.get(MESSAGES).json()
        self.assertEqual(data["key_id"], self.key.id)
        self.assertEqual([m["sender"] for m in data["messages"]], ["ali", "ali"])
        first = data["messages"][0]["id"]
        newer = self.client.get(MESSAGES, {"after": first}).json()["messages"]
        self.assertEqual(len(newer), 1)
        self.assertEqual(self.client.get(MESSAGES)["Cache-Control"].count("no-store"), 1)

    def test_retried_send_is_not_stored_twice(self):
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(272)}
        first = self.post_json(MESSAGES, data)
        again = self.post_json(MESSAGES, data)          # the browser never got the first answer
        self.assertEqual(first.status_code, 201)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.json()["id"], again.json()["id"])
        self.assertEqual(Message.objects.count(), 1)

    def test_reused_iv_is_refused(self):
        iv = b64(12)
        self.assertEqual(self.send(iv=iv).status_code, 201)
        self.assertEqual(self.send(iv=iv).status_code, 400)       # same IV, other bytes: nonce reuse
        self.client.force_login(self.owner)
        data = {"key_id": self.key.id, "iv": iv, "ciphertext": Message.objects.get().ciphertext}
        self.assertEqual(self.post_json(MESSAGES, data).status_code, 400)   # not the sender
        self.assertEqual(Message.objects.count(), 1)

    def test_pagination(self):
        Message.objects.bulk_create(
            Message(sender=self.ali, iv=b64(12), ciphertext=b64(272)) for _ in range(105)
        )
        data = self.client.get(MESSAGES).json()
        self.assertEqual(len(data["messages"]), 100)
        self.assertTrue(data["has_more"])

    def test_rejects_bad_input(self):
        self.assertEqual(self.send(size=100).status_code, 400)        # not padded
        self.assertEqual(self.send(size=8192).status_code, 400)       # too large
        self.assertEqual(self.send(iv=b64(16)).status_code, 400)      # wrong IV size
        self.assertEqual(self.send(iv="not base64!").status_code, 400)
        self.assertEqual(self.send(key_id=999).status_code, 409)      # old key
        self.assertEqual(self.client.get(MESSAGES, {"after": "x"}).status_code, 400)
        self.assertEqual(Message.objects.count(), 0)

    def old_message(self, days):
        message = Message.objects.create(sender=self.ali, iv=b64(12), ciphertext=b64(272))
        Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(days=days))
        return message

    def test_default_retention_is_seven_days(self):
        self.assertEqual(self.client.get(SETTINGS).json()["retention_days"], 7)

    def test_old_messages_are_hidden_and_purged(self):
        old = self.old_message(days=8)
        self.assertEqual(self.client.get(MESSAGES).json()["messages"], [])
        models._purge["at"] = 0.0      # the purge on send runs at most once a minute
        self.send()
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())

    def test_purge_on_send_is_throttled(self):
        old = self.old_message(days=8)
        models._purge["at"] = 0.0
        self.send()
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())
        again = self.old_message(days=8)
        self.send()                    # within a minute: no second purge...
        self.assertTrue(Message.objects.filter(pk=again.pk).exists())
        ids = [m["id"] for m in self.client.get(MESSAGES).json()["messages"]]
        self.assertNotIn(again.id, ids)   # ...but it stays hidden

    def test_tail_and_before_page_through_history(self):
        ids = [self.send().json()["id"] for _ in range(7)]
        first = self.client.get(MESSAGES + "?tail=3").json()
        self.assertEqual([m["id"] for m in first["messages"]], ids[-3:])
        self.assertTrue(first["has_older"])
        second = self.client.get(f"{MESSAGES}?before={ids[-3]}&tail=3").json()
        self.assertEqual([m["id"] for m in second["messages"]], ids[-6:-3])
        last = self.client.get(f"{MESSAGES}?before={ids[-6]}").json()
        self.assertEqual([m["id"] for m in last["messages"]], ids[:1])
        self.assertFalse(last["has_older"])
        for bad in ("tail=0", "tail=101", "tail=x", "before=0", "before=x"):
            self.assertEqual(self.client.get(f"{MESSAGES}?{bad}").status_code, 400, bad)

    def test_poll_does_not_write_to_the_database(self):
        self.client.get(MESSAGES)      # the very first poll creates the settings row
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(MESSAGES).status_code, 200)
        writes = [q for q in queries.captured_queries
                  if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, [])

    def test_poll_flood_is_limited(self):
        for _ in range(120):
            self.assertEqual(self.client.get(MESSAGES).status_code, 200)
        self.assertEqual(self.client.get(MESSAGES).status_code, 429)

    def test_only_staff_sets_room_key(self):
        self.assertEqual(self.post_json(ROOM_KEY, key_payload()).status_code, 403)

    def test_new_room_key_clears_messages(self):
        self.send()
        owner = Client()
        owner.force_login(self.owner)
        response = self.post_json(ROOM_KEY, key_payload(), client=owner)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Message.objects.count(), 0)
        self.assertEqual(RoomKey.objects.count(), 1)
        self.assertEqual(self.client.get(ROOM_KEY).json()["key_id"], response.json()["key_id"])

    def test_room_key_rejects_weak_iterations(self):
        owner = Client()
        owner.force_login(self.owner)
        response = self.post_json(ROOM_KEY, key_payload(iterations=1000), client=owner)
        self.assertEqual(response.status_code, 400)

    def test_secure_delete_is_on(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA secure_delete")
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_only_staff_changes_retention(self):
        self.assertEqual(self.post_json(SETTINGS, {"retention_days": 1}).status_code, 403)
        self.assertFalse(self.client.get(SETTINGS).json()["can_edit"])

    def test_shorter_retention_purges_at_once(self):
        old = self.old_message(days=3)
        owner = Client()
        owner.force_login(self.owner)
        response = self.post_json(SETTINGS, {"retention_days": 1}, client=owner)
        self.assertEqual(response.json()["retention_days"], 1)
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())

    def test_keep_forever(self):
        old = self.old_message(days=400)
        RoomSettings.objects.update_or_create(pk=1, defaults={"retention_days": None})
        self.send()
        self.assertTrue(Message.objects.filter(pk=old.pk).exists())

    def test_retention_rejects_other_values(self):
        owner = Client()
        owner.force_login(self.owner)
        for bad in (5, "7", True, -1):
            response = self.post_json(SETTINGS, {"retention_days": bad}, client=owner)
            self.assertEqual(response.status_code, 400, bad)

    def test_room_key_before_setup(self):
        RoomKey.objects.all().delete()
        self.assertEqual(self.client.get(ROOM_KEY).json(), {"key_id": None})
