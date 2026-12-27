"""
Regression tests for bugs found in the API.

TestHarness checks the fake itself.

Run with:
    SECRET_KEY=test DJANGO_SETTINGS_MODULE=mumble_rest.settings_docker python manage.py test tests
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings

from mumble_rest.models import APIKey
from mumble_rest.mumble_ice import MumbleServer

from fake_murmur import FakeMurmur


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ApiTestCase(TestCase):

    def setUp(self):
        self.murmur, self.other = FakeMurmur(), FakeMurmur()
        servers = {1: self.murmur, 2: self.other}
        meta = SimpleNamespace(meta=SimpleNamespace(getServer=servers.get, getDefaultConf=dict))
        p = patch("mumble_rest.api.Meta", meta)
        p.start()
        self.addCleanup(p.stop)
        self.key = APIKey.objects.create(name="auth", token="secret")
        self.client.raise_request_exception = False

    def call(self, method, path, body=None):
        extra = {} if body is None else {"data": body, "content_type": "application/json"}
        return getattr(self.client, method)(f"/api/{path}", headers={"key": "secret"}, **extra)

    def sync(self, name, users):
        return self.call("post", "auth/groups?server_id=1", [{"name": name, "users": users}])

    def mirror(self):
        exported = self.call("get", "servers/1/channels/export").json()["channels"]
        result = self.call("post", "servers/2/channels/import", {"channels": exported})
        self.assertEqual(result.status_code, 200)


class TestHarness(ApiTestCase):

    def test_group_sync_and_clear(self):
        uid = self.murmur.add_user("Alice")
        self.assertEqual(self.sync("Members", [uid]).status_code, 200)
        self.assertEqual(self.murmur.members("Members"), [uid])
        # The API already clears a group when it is sent with no users.
        self.assertEqual(self.sync("Members", []).status_code, 200)
        self.assertEqual(self.murmur.members("Members"), [])

    def test_delete_user(self):
        uid = self.murmur.add_user("Alice")
        path = f"auth/users/delete?server_id=1&user_id={uid}"
        self.assertEqual(self.call("delete", path).status_code, 200)
        self.assertNotIn(uid, self.murmur.users)
        self.assertEqual(self.call("delete", path).status_code, 404)


class TestListUsers(ApiTestCase):

    def test_lists_ids_and_names(self):
        uid = self.murmur.add_user("Alice")
        result = self.call("get", "auth/users?server_id=1")
        self.assertEqual(result.status_code, 200)
        self.assertIn({"user_id": uid, "user_name": "Alice"}, result.json())

    def test_unknown_server(self):
        self.assertEqual(self.call("get", "auth/users?server_id=9").status_code, 404)


class TestRename(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.uid = self.murmur.add_user("[OLD] Alice")

    def rename(self, new_name, old_name="[OLD] Alice"):
        return self.client.post(
            "/api/auth/users/rename?server_id=1", headers={"key": "secret"},
            data={"user_id": self.uid, "user_name": old_name, "new_name": new_name})

    def name(self):
        return self.murmur.getRegisteredUsers("")[self.uid]

    def test_rename_keeps_the_id_and_can_be_repeated(self):
        for _ in range(2):
            result = self.rename("[NEW] Alice O'Neil-1")
            self.assertEqual((result.status_code, result.json()["user_id"]), (200, self.uid))
            self.assertEqual(self.name(), "[NEW] Alice O'Neil-1")

    def test_refusals_change_nothing(self):
        self.murmur.add_user("Taken")
        for new_name, status in (("Taken", 409), ("SuperUser", 409), ("bad/\u00e9#name", 400), ("a\n", 400)):
            with self.subTest(new_name=new_name):
                self.assertEqual(self.rename(new_name).status_code, status)
                self.assertEqual(self.name(), "[OLD] Alice")
        self.assertEqual(self.rename("[NEW] Bob", old_name="Bob").status_code, 404)

    def test_case_only_rename(self):
        self.assertEqual(self.rename("[old] alice").status_code, 200)
        self.assertEqual(self.name(), "[old] alice")

    def test_kick_finds_renamed_users_and_spares_others(self):
        self.rename("[NEW] Alice")
        other = self.murmur.add_user("[OLD] Alice")  # someone else takes the old name
        for session, uid in ((4, self.uid), (5, other)):
            user = MumbleServer.User()
            user.session, user.userid, user.name, user.address = session, uid, "[OLD] Alice", bytes(16)
            self.murmur.online[session] = user
        self.call("delete", "auth/users/kick?server_id=1&user_name=[NEW] Alice")
        self.assertEqual(list(self.murmur.online), [5])


class TestKnownIssues(ApiTestCase):

    def test_kick_connected_user(self):
        """Ice 3.8 sends addresses as bytes, which broke every kick while anyone was online."""
        for session, name in ((4, "Bob"), (5, "Alice")):
            user = MumbleServer.User()
            user.session, user.name, user.address = session, name, bytes(16)
            self.murmur.online[session] = user
        result = self.call("delete", "auth/users/kick?server_id=1&user_name=Alice")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(list(self.murmur.online), [4])

    def test_disabled_api_key_is_rejected(self):
        self.key.enabled = False
        self.key.save()
        self.assertEqual(self.call("get", "servers/1/user_list").status_code, 401)

    def test_delete_refuses_when_the_id_now_belongs_to_someone_else(self):
        """Issue 1: ids are reused, so a delete needs to be able to confirm the name too."""
        uid = self.murmur.add_user("Alice")
        self.murmur.unregisterUser(uid)
        self.assertEqual(self.murmur.add_user("Bob"), uid)
        self.call("delete", f"auth/users/delete?server_id=1&user_id={uid}&user_name=Alice")
        self.assertIn(uid, self.murmur.users)

    def test_failed_user_list_does_not_wipe_groups(self):
        """Issue 5: a failed lookup is treated as 'no users exist'."""
        uid = self.murmur.add_user("Alice")
        self.sync("Members", [uid])
        self.murmur.fail_user_list = True
        result = self.sync("Members", [uid])
        self.assertEqual(self.murmur.members("Members"), [uid])
        self.assertNotEqual(result.status_code, 200)

    def test_channel_import_keeps_the_targets_group_members(self):
        """Issue 7: importing empties groups that already exist on the target."""
        uid = self.other.add_user("Alice")
        self.murmur.add_group("Members", [])
        self.other.add_group("Members", [uid])
        self.mirror()
        self.assertEqual(self.other.members("Members"), [uid])

    def test_channel_import_does_not_copy_groups_onto_every_channel(self):
        """Every import used to leave a copy of all the root groups on each channel."""
        self.murmur.add_group("Members", [])
        plain, locked = self.murmur.addChannel("Plain", 0), self.murmur.addChannel("Locked", 0)
        acl = MumbleServer.ACL()
        acl.applyHere = acl.applySubs = True
        acl.inherited, acl.userid, acl.group, acl.allow, acl.deny = False, -1, "all", 0, 2
        private = MumbleServer.Group()
        private.name, private.add, private.remove, private.inherit, private.inheritable = "Private", [], [], False, True
        copied = MumbleServer.Group()
        copied.name, copied.add, copied.remove, copied.inherit, copied.inheritable = "Members", [], [], True, True
        self.murmur.acls[locked] = ([acl], [private, copied], False)
        self.murmur.channels[plain].description = "Hello"
        self.mirror()

        self.assertEqual([c.name for c in self.other.channels.values()], ["Root", "Plain", "Locked"])
        self.assertEqual(self.other.channels[plain].description, "Hello")
        self.assertEqual(self.other.acls[plain][1], [])
        acls, groups, inherit = self.other.acls[locked]
        self.assertEqual([g.name for g in groups], ["Private"])
        self.assertEqual([(a.group, a.deny) for a in acls], [("all", 2)])
        self.assertFalse(inherit)

    def test_channel_import_replaces_nested_channels(self):
        """Removing a parent removes its whole tree in one call, which can time out."""
        self.murmur.addChannel("New", 0)
        old = self.other.addChannel("Old", 0)
        self.other.addChannel("Deepest", self.other.addChannel("Deeper", old))
        self.mirror()
        self.assertEqual([c.name for c in self.other.channels.values()], ["Root", "New"])

    def test_channel_import_stops_if_a_channel_cannot_be_removed(self):
        """Errors used to be ignored, mixing old channels in with the new ones."""
        old = self.other.addChannel("Old", 0)
        self.other.fail_remove[old] = RuntimeError("Ice invocation timed out")
        body = {"channels": [{"id": 0, "name": "Root", "parent": -1}, {"id": 1, "name": "New", "parent": 0}]}
        self.assertEqual(self.call("post", "servers/2/channels/import", body).status_code, 500)
        self.assertEqual([c.name for c in self.other.channels.values()], ["Root", "Old"])

        # A channel that vanished by itself is fine
        self.other.fail_remove[old] = MumbleServer.InvalidChannelException()
        self.assertEqual(self.call("post", "servers/2/channels/import", body).status_code, 200)

    def test_large_channel_import_is_accepted(self):
        root = {"id": 0, "name": "Root", "parent": -1, "description": "x" * 3_000_000}
        result = self.call("post", "servers/2/channels/import", {"channels": [root]})
        self.assertEqual(result.status_code, 200)

    def test_channel_import_does_not_give_user_acls_to_someone_else(self):
        """Issue 7: user ACLs are copied by id, but ids differ between servers."""
        admin, stranger = self.murmur.add_user("Admin"), self.other.add_user("Stranger")
        self.assertEqual(admin, stranger)
        acl = MumbleServer.ACL()
        acl.applyHere = acl.applySubs = True
        acl.inherited, acl.userid, acl.group, acl.allow, acl.deny = False, admin, "", 1, 0
        self.murmur.acls[0][0].append(acl)
        self.mirror()
        self.assertNotIn(stranger, [a.userid for a in self.other.acls[0][0]])
