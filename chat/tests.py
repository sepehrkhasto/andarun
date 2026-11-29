import base64
import json
import os
import tempfile
from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts import ratelimit
from accounts.invites import hash_code
from accounts.models import Invite, User

from . import models
from .models import Message, Room, RoomKey

PASSWORD = "a-long-Test-passphrase-42"
ROOMS = reverse("chat:api_rooms")
OWNER = reverse("chat:api_owner")
BACKUP = reverse("chat:backup")
ME = reverse("chat:api_me")


def url(name, room):
    return reverse(f"chat:{name}", args=[room.id])


def b64(n):
    return base64.b64encode(os.urandom(n)).decode()


def key_payload(**extra):
    return {"salt": b64(16), "iterations": 600_000, "check_iv": b64(12),
            "check_ciphertext": b64(48), **extra}


class RoomTestCase(TestCase):
    def setUp(self):
        ratelimit._local_counters.clear()   # the poll limiter lives in memory, not in the test database
        models._purge["at"] = 0.0
        models.invalidate_room_state()
        Room.objects.all().delete()     # the migration made a first room; the tests build their own
        self.owner = User.objects.create_user("owner", PASSWORD, is_staff=True)
        self.ali = User.objects.create_user("ali", PASSWORD)
        self.bob = User.objects.create_user("bob", PASSWORD)
        self.room = Room.objects.create(name="main", retention_days=7)
        self.room.members.set([self.owner, self.ali])      # bob is not a member
        self.key = RoomKey.objects.create(room=self.room, **key_payload())
        self.client.force_login(self.ali)
        self.messages = url("api_messages", self.room)
        self.key_url = url("api_room_key", self.room)
        self.settings_url = url("api_settings", self.room)
        self.photo_url = url("api_photo", self.room)

    def as_owner(self):
        client = Client()
        client.force_login(self.owner)
        return client

    def post_json(self, address, data, client=None):
        return (client or self.client).post(address, json.dumps(data), content_type="application/json")

    def send(self, size=256, room=None, key=None, **extra):
        room = room or self.room
        key = key or self.key
        data = {"key_id": key.id, "iv": b64(12), "ciphertext": b64(size + 16), **extra}
        return self.post_json(url("api_messages", room), data)


class ChatApiTests(RoomTestCase):
    def test_needs_login(self):
        self.assertEqual(Client().get(self.messages).status_code, 401)
        self.assertEqual(Client().get(self.key_url).status_code, 401)
        self.assertEqual(Client().get(ROOMS).status_code, 401)

    def test_csrf_is_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.ali)
        self.assertEqual(client.post(self.messages, "{}", content_type="application/json").status_code, 403)

    def test_send_and_poll(self):
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send(512).status_code, 201)
        data = self.client.get(self.messages).json()
        self.assertEqual(data["key_id"], self.key.id)
        self.assertEqual([m["sender"] for m in data["messages"]], ["ali", "ali"])
        first = data["messages"][0]["id"]
        newer = self.client.get(self.messages, {"after": first}).json()["messages"]
        self.assertEqual(len(newer), 1)
        self.assertEqual(self.client.get(self.messages)["Cache-Control"].count("no-store"), 1)

    def test_retried_send_is_not_stored_twice(self):
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(272)}
        first = self.post_json(self.messages, data)
        again = self.post_json(self.messages, data)          # the browser never got the first answer
        self.assertEqual(first.status_code, 201)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.json()["id"], again.json()["id"])
        self.assertEqual(Message.objects.count(), 1)

    def test_reused_iv_is_refused(self):
        iv = b64(12)
        self.assertEqual(self.send(iv=iv).status_code, 201)
        self.assertEqual(self.send(iv=iv).status_code, 400)       # same IV, other bytes: nonce reuse
        data = {"key_id": self.key.id, "iv": iv, "ciphertext": Message.objects.get().ciphertext}
        self.assertEqual(self.post_json(self.messages, data, client=self.as_owner()).status_code, 400)   # not the sender
        self.assertEqual(Message.objects.count(), 1)

    def test_pagination(self):
        Message.objects.bulk_create(
            Message(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272)) for _ in range(105)
        )
        data = self.client.get(self.messages).json()
        self.assertEqual(len(data["messages"]), 100)
        self.assertTrue(data["has_more"])

    def test_rejects_bad_input(self):
        self.assertEqual(self.send(size=100).status_code, 400)        # not padded
        self.assertEqual(self.send(size=8192).status_code, 400)       # too large
        self.assertEqual(self.send(iv=b64(16)).status_code, 400)      # wrong IV size
        self.assertEqual(self.send(iv="not base64!").status_code, 400)
        self.assertEqual(self.post_json(self.messages, {"key_id": 999, "iv": b64(12), "ciphertext": b64(272)}).status_code, 409)
        self.assertEqual(self.client.get(self.messages, {"after": "x"}).status_code, 400)
        self.assertEqual(Message.objects.count(), 0)

    def old_message(self, days):
        message = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(days=days))
        return message

    def test_default_retention_is_seven_days(self):
        self.assertEqual(self.client.get(self.settings_url).json()["retention_days"], 7)

    def test_old_messages_are_hidden_and_purged(self):
        old = self.old_message(days=8)
        self.assertEqual(self.client.get(self.messages).json()["messages"], [])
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
        ids = [m["id"] for m in self.client.get(self.messages).json()["messages"]]
        self.assertNotIn(again.id, ids)   # ...but it stays hidden

    def test_tail_and_before_page_through_history(self):
        ids = [self.send().json()["id"] for _ in range(7)]
        first = self.client.get(self.messages + "?tail=3").json()
        self.assertEqual([m["id"] for m in first["messages"]], ids[-3:])
        self.assertTrue(first["has_older"])
        second = self.client.get(f"{self.messages}?before={ids[-3]}&tail=3").json()
        self.assertEqual([m["id"] for m in second["messages"]], ids[-6:-3])
        last = self.client.get(f"{self.messages}?before={ids[-6]}").json()
        self.assertEqual([m["id"] for m in last["messages"]], ids[:1])
        self.assertFalse(last["has_older"])
        for bad in ("tail=0", "tail=101", "tail=x", "before=0", "before=x"):
            self.assertEqual(self.client.get(f"{self.messages}?{bad}").status_code, 400, bad)

    def test_poll_does_not_write_to_the_database(self):
        self.client.get(self.messages)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(self.messages).status_code, 200)
        writes = [q for q in queries.captured_queries
                  if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, [])

    def test_poll_flood_is_limited(self):
        for _ in range(120):
            self.assertEqual(self.client.get(self.messages).status_code, 200)
        self.assertEqual(self.client.get(self.messages).status_code, 429)

    def test_only_staff_sets_room_key(self):
        self.assertEqual(self.post_json(self.key_url, key_payload()).status_code, 403)

    def test_new_room_key_clears_messages_and_photo(self):
        self.send()
        Room.objects.filter(pk=self.room.pk).update(photo_iv=b64(12), photo_ciphertext=b64(100))
        response = self.post_json(self.key_url, key_payload(), client=self.as_owner())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Message.objects.count(), 0)
        self.assertEqual(RoomKey.objects.filter(room=self.room).count(), 1)
        self.room.refresh_from_db()
        self.assertEqual(self.room.photo_ciphertext, "")
        self.assertEqual(self.client.get(self.key_url).json()["key_id"], response.json()["key_id"])

    def test_room_key_rejects_weak_iterations(self):
        response = self.post_json(self.key_url, key_payload(iterations=1000), client=self.as_owner())
        self.assertEqual(response.status_code, 400)

    def test_secure_delete_is_on(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA secure_delete")
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_only_staff_changes_retention(self):
        self.assertEqual(self.post_json(self.settings_url, {"retention_days": 1}).status_code, 403)
        self.assertFalse(self.client.get(self.settings_url).json()["can_edit"])

    def test_shorter_retention_purges_at_once(self):
        old = self.old_message(days=3)
        response = self.post_json(self.settings_url, {"retention_days": 1}, client=self.as_owner())
        self.assertEqual(response.json()["retention_days"], 1)
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())

    def test_keep_forever(self):
        old = self.old_message(days=400)
        Room.objects.filter(pk=self.room.pk).update(retention_days=None)
        self.send()
        self.assertTrue(Message.objects.filter(pk=old.pk).exists())

    def test_retention_rejects_other_values(self):
        for bad in (5, "7", True, -1):
            response = self.post_json(self.settings_url, {"retention_days": bad}, client=self.as_owner())
            self.assertEqual(response.status_code, 400, bad)

    def test_room_key_before_setup(self):
        RoomKey.objects.all().delete()
        self.assertEqual(self.client.get(self.key_url).json(), {"key_id": None})


class RoomAccessTests(RoomTestCase):
    def test_non_member_sees_nothing_and_gets_404(self):
        self.client.force_login(self.bob)
        for address in (self.messages, self.key_url, self.settings_url, self.photo_url):
            self.assertEqual(self.client.get(address).status_code, 404, address)
        self.assertEqual(self.send().status_code, 404)
        self.assertEqual(self.client.get(ROOMS).json()["rooms"], [])

    def test_rooms_have_separate_keys_and_messages(self):
        other = Room.objects.create(name="other")
        other.members.set([self.ali, self.owner])
        other_key = RoomKey.objects.create(room=other, **key_payload())
        self.assertNotEqual(other_key.id, self.key.id)
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send(room=other, key=other_key).status_code, 201)
        # a key of one room does not work in the other
        self.assertEqual(self.send(room=other).status_code, 409)
        self.assertEqual(len(self.client.get(self.messages).json()["messages"]), 1)
        self.assertEqual(len(self.client.get(url("api_messages", other)).json()["messages"]), 1)
        # changing one room's password leaves the other room alone
        self.post_json(self.key_url, key_payload(), client=self.as_owner())
        self.assertEqual(Message.objects.filter(room=other).count(), 1)
        self.assertEqual(RoomKey.objects.filter(room=other).count(), 1)

    def test_rooms_list(self):
        self.send()
        row = self.client.get(ROOMS).json()["rooms"][0]
        self.assertEqual(row["name"], "main")
        self.assertTrue(row["has_key"])
        self.assertEqual(row["last_id"], Message.objects.get().id)

    def test_new_members_join_auto_join_rooms(self):
        self.room.auto_join = True
        self.room.save()
        other = Room.objects.create(name="private")
        newcomer = User.objects.create_user("newbie", PASSWORD)
        self.assertEqual(list(newcomer.rooms.all()), [self.room])
        self.assertNotIn(newcomer, other.members.all())


class PurgeTests(RoomTestCase):
    def test_purge_erases_only_own_message_and_stores_the_notice(self):
        mine = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        theirs = Message.objects.create(room=self.room, sender=self.owner, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.send(purge=mine.id).status_code, 201)
        self.assertFalse(Message.objects.filter(pk=mine.id).exists())
        self.assertEqual(Message.objects.count(), 2)            # the owner's message and the new notice
        self.assertEqual(self.send(purge=theirs.id).status_code, 201)
        self.assertTrue(Message.objects.filter(pk=theirs.id).exists())     # not his to erase

    def test_purge_cannot_reach_another_room(self):
        other = Room.objects.create(name="other")
        other.members.set([self.ali])
        elsewhere = Message.objects.create(room=other, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.send(purge=elsewhere.id).status_code, 201)
        self.assertTrue(Message.objects.filter(pk=elsewhere.id).exists())

    def test_purge_must_be_a_number(self):
        self.assertEqual(self.send(purge="1").status_code, 400)
        self.assertEqual(self.send(purge=True).status_code, 400)

    def test_retry_with_purge_is_safe(self):
        mine = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(272), "purge": mine.id}
        self.assertEqual(self.post_json(self.messages, data).status_code, 201)
        self.assertEqual(self.post_json(self.messages, data).status_code, 200)
        self.assertEqual(Message.objects.count(), 1)


class RoomDetailsTests(RoomTestCase):
    def test_owner_renames_room(self):
        self.assertEqual(self.post_json(self.settings_url, {"name": "x"}).status_code, 403)
        response = self.post_json(self.settings_url, {"name": "  دوستان  "}, client=self.as_owner())
        self.assertEqual(response.json()["name"], "دوستان")
        for bad in ("", "a" * 61, "two\nlines", 5):
            self.assertEqual(self.post_json(self.settings_url, {"name": bad}, client=self.as_owner()).status_code, 400, bad)

    def test_settings_list_members_with_colors(self):
        User.objects.filter(pk=self.ali.pk).update(color="#112233")
        members = {m["username"]: m["color"] for m in self.client.get(self.settings_url).json()["members"]}
        self.assertEqual(members, {"owner": "", "ali": "#112233"})

    def test_photo_roundtrip_and_limits(self):
        self.assertEqual(self.client.get(self.photo_url).json(), {"key_id": None})
        payload = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(2000)}
        self.assertEqual(self.post_json(self.photo_url, payload).status_code, 403)           # members cannot
        self.assertEqual(self.post_json(self.photo_url, payload, client=self.as_owner()).status_code, 201)
        got = self.client.get(self.photo_url).json()
        self.assertEqual((got["iv"], got["ciphertext"], got["key_id"]), (payload["iv"], payload["ciphertext"], self.key.id))
        self.assertEqual(self.client.get(self.settings_url).json()["photo_tag"], payload["iv"])
        too_big = {**payload, "ciphertext": b64(70_000)}
        self.assertEqual(self.post_json(self.photo_url, too_big, client=self.as_owner()).status_code, 400)
        stale = {**payload, "key_id": self.key.id + 99}
        self.assertEqual(self.post_json(self.photo_url, stale, client=self.as_owner()).status_code, 409)
        self.assertEqual(self.post_json(self.photo_url, {"clear": True}, client=self.as_owner()).status_code, 200)
        self.assertEqual(self.client.get(self.photo_url).json(), {"key_id": None})

    def test_profile_color(self):
        self.assertEqual(self.post_json(ME, {"color": "#0A6E7D"}).json(), {"color": "#0a6e7d"})
        self.ali.refresh_from_db()
        self.assertEqual(self.ali.color, "#0a6e7d")
        self.assertEqual(self.post_json(ME, {"color": ""}).json(), {"color": ""})
        for bad in ("red", "#12345", "#gggggg", "javascript:1", 5, "#0a6e7d; x"):
            self.assertEqual(self.post_json(ME, {"color": bad}).status_code, 400, bad)


class OwnerToolsTests(RoomTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def act(self, data, client=None):
        return (client or self.client).post(OWNER, json.dumps(data), content_type="application/json")

    def test_members_cannot_use_owner_tools(self):
        self.client.force_login(self.ali)
        self.assertEqual(self.client.get(OWNER).status_code, 403)
        self.assertEqual(self.act({"action": "invite"}).status_code, 403)
        self.assertEqual(self.client.post(BACKUP).status_code, 403)
        self.assertEqual(Client().get(OWNER).status_code, 401)

    def test_invite_code_is_shown_once(self):
        response = self.act({"action": "invite", "hours": 24})
        self.assertEqual(response.status_code, 200)
        code = response.json()["code"]
        self.assertEqual(Invite.objects.get().code_hash, hash_code(code))
        self.assertEqual(len(response.json()["invites"]), 1)
        self.assertNotIn(code, self.client.get(OWNER).content.decode())

    def test_invite_refused_when_full(self):
        with override_settings(ROOM_MAX_MEMBERS=3):
            self.assertEqual(self.act({"action": "invite"}).status_code, 400)

    def test_revoke_invite(self):
        self.act({"action": "invite"})
        invite_id = self.client.get(OWNER).json()["invites"][0]["id"]
        self.assertEqual(self.act({"action": "revoke_invite", "id": invite_id}).status_code, 200)
        self.assertEqual(self.client.get(OWNER).json()["invites"], [])
        self.assertEqual(self.act({"action": "revoke_invite", "id": invite_id}).status_code, 404)

    def test_deactivate_blocks_login_and_keeps_messages(self):
        Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.act({"action": "deactivate", "id": self.ali.id}).status_code, 200)
        self.ali.refresh_from_db()
        self.assertFalse(self.ali.is_active)
        self.assertEqual(Message.objects.count(), 1)
        self.assertFalse(Client().login(username="ali", password=PASSWORD))
        self.assertEqual(self.act({"action": "activate", "id": self.ali.id}).status_code, 200)

    def test_owner_account_is_protected(self):
        self.assertEqual(self.act({"action": "deactivate", "id": self.owner.id}).status_code, 400)

    def test_create_room_with_members_and_owner_always_in(self):
        response = self.act({"action": "create_room", "name": "فامیل", "members": [self.bob.id]})
        self.assertEqual(response.status_code, 200)
        room = Room.objects.get(name="فامیل")
        self.assertEqual(response.json()["room"], room.id)
        self.assertEqual(set(room.members.all()), {self.bob, self.owner})
        self.assertEqual(self.act({"action": "create_room", "name": "", "members": []}).status_code, 400)
        self.assertEqual(self.act({"action": "create_room", "name": "x", "members": "all"}).status_code, 400)
        with override_settings(MAX_ROOMS=2):
            self.assertEqual(self.act({"action": "create_room", "name": "y", "members": []}).status_code, 400)

    def test_set_members(self):
        self.assertEqual(self.act({"action": "set_members", "room": self.room.id, "members": [self.bob.id]}).status_code, 200)
        self.assertEqual(set(self.room.members.all()), {self.bob, self.owner})     # ali removed, owner stays
        self.client.force_login(self.ali)
        self.assertEqual(self.client.get(self.messages).status_code, 404)
        self.assertEqual(self.act({"action": "set_members", "room": 999, "members": []}, client=self.as_owner()).status_code, 404)

    def test_delete_room_needs_its_name_and_keeps_the_last(self):
        other = Room.objects.create(name="spare")
        Message.objects.create(room=other, sender=self.owner, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.act({"action": "delete_room", "room": other.id, "confirm": "nope"}).status_code, 400)
        self.assertEqual(self.act({"action": "delete_room", "room": other.id, "confirm": "spare"}).status_code, 200)
        self.assertFalse(Room.objects.filter(pk=other.pk).exists())
        self.assertEqual(Message.objects.count(), 0)
        self.assertEqual(self.act({"action": "delete_room", "room": self.room.id, "confirm": "main"}).status_code, 400)

    def test_backup_restore_roundtrip(self):
        User.objects.filter(pk=self.ali.pk).update(color="#abcdef")
        self.room.auto_join = True
        self.room.save()
        other = Room.objects.create(name="second")
        other.members.set([self.owner])
        m1 = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        m2 = Message.objects.create(room=other, sender=self.owner, iv=b64(12), ciphertext=b64(272))
        response = self.client.post(BACKUP)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as handle:
            handle.write(response.content)
        before = {(m.id, m.room.name, m.iv, m.ciphertext, m.created_at) for m in (m1, m2)}
        # a database with data refuses a restore unless told to replace it
        with self.assertRaises(CommandError):
            call_command("restore_backup", handle.name)
        call_command("restore_backup", handle.name, "--replace")
        after = {(m.id, m.room.name, m.iv, m.ciphertext, m.created_at) for m in Message.objects.select_related("room")}
        self.assertEqual(after, before)
        ali = User.objects.get(username="ali")
        self.assertTrue(ali.check_password(PASSWORD))
        self.assertEqual(ali.color, "#abcdef")
        self.assertTrue(User.objects.get(username="owner").is_staff)
        main = Room.objects.get(name="main")
        self.assertTrue(main.auto_join)
        self.assertEqual({u.username for u in main.members.all()}, {"owner", "ali"})
        self.assertEqual(RoomKey.objects.filter(room=main).count(), 1)
        self.assertEqual(RoomKey.objects.filter(room=Room.objects.get(name="second")).count(), 0)
        os.unlink(handle.name)

    def test_backup_needs_post(self):
        self.assertEqual(self.client.get(BACKUP).status_code, 405)


class PwaTests(RoomTestCase):
    def test_manifest_and_worker(self):
        manifest = self.client.get(reverse("chat:manifest"))
        self.assertEqual(manifest["Content-Type"], "application/manifest+json")
        data = manifest.json()
        self.assertEqual((data["display"], data["dir"], data["start_url"]), ("standalone", "rtl", "/"))
        self.assertTrue(any(i["purpose"] == "maskable" for i in data["icons"]))
        worker = self.client.get(reverse("chat:service_worker"))
        self.assertEqual(worker["Content-Type"].split(";")[0], "text/javascript")
        self.assertEqual(worker["Service-Worker-Allowed"], "/")
        self.assertIn("no-cache", worker["Cache-Control"])
        body = worker.content.decode()
        # the worker keeps copies of static files only, never pages or the API
        self.assertIn("startsWith(STATIC)", body)
        self.assertNotIn("/api/", body)

    def test_room_page_policy_allows_only_the_worker_policy(self):
        response = self.client.get(reverse("chat:room"))
        policy = response["Content-Security-Policy"]
        self.assertIn("trusted-types andarun-sw", policy)
        self.assertIn("require-trusted-types-for 'script'", policy)
        self.assertIn("manifest-src 'self'", policy)
        self.assertNotIn("unsafe-inline", policy)
