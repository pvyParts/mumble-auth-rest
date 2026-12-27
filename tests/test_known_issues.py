"""
Reproductions of known bugs in the API.

Every test asserts the CORRECT behaviour, so it fails until its bug is fixed.
TestHarness is the exception: it checks the fake itself and should always pass.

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
        meta = SimpleNamespace(meta=SimpleNamespace(getServer=servers.get))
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


class TestKnownIssues(ApiTestCase):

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
