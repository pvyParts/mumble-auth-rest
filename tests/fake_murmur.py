"""In-memory Murmur virtual server exposing the Ice calls mumble-rest makes."""
from copy import deepcopy
from types import SimpleNamespace

from mumble_rest.mumble_ice import MumbleServer

NAME = MumbleServer.UserInfo.UserName


class FakeMurmur:

    def __init__(self):
        self.users = {0: {NAME: "SuperUser"}}
        self.channels = {0: SimpleNamespace(
            id=0, name="Root", parent=-1, description="", position=0, temporary=False)}
        self.acls = {0: ([], [], True)}
        self.fail_user_list = False

    # Helpers
    def add_user(self, name):
        return self.registerUser({NAME: name})

    def add_group(self, name, members):
        group = MumbleServer.Group()
        group.name, group.add, group.remove = name, list(members), []
        group.inherit = group.inheritable = True
        self.acls[0][1].append(group)

    def members(self, name):
        return next(sorted(g.add) for g in self.acls[0][1] if g.name == name)

    # Ice interface
    def isRunning(self):
        return True

    def getUsers(self):
        return {}

    def getRegisteredUsers(self, filter):
        if self.fail_user_list:
            raise RuntimeError("Ice invocation timed out")
        return {uid: u[NAME] for uid, u in self.users.items() if filter.lower() in u[NAME].lower()}

    def getRegistration(self, uid):
        if uid not in self.users:
            raise MumbleServer.InvalidUserException()
        return self.users[uid]

    def registerUser(self, info):
        uid = max(self.users) + 1  # as Murmur does, so ids are reused
        self.users[uid] = dict(info)
        return uid

    def unregisterUser(self, uid):
        self.getRegistration(uid)
        del self.users[uid]

    def getACL(self, channel_id):
        return deepcopy(self.acls[channel_id])

    def setACL(self, channel_id, acls, groups, inherit):
        self.acls[channel_id] = deepcopy((list(acls), list(groups), inherit))

    def getChannels(self):
        return dict(self.channels)
