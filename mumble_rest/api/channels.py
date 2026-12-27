import logging

from ninja import Schema
from ..mumble_ice import MumbleServer

logger = logging.getLogger(__name__)


class ChannelGroup(Schema):
    name: str
    inherit: bool = True
    inheritable: bool = True


class ChannelACL(Schema):
    apply_here: bool = True
    apply_subs: bool = True
    group: str = ""
    userid: int = -1
    allow: int = 0
    deny: int = 0


class ChannelData(Schema):
    id: int
    name: str
    parent: int
    description: str = ""
    position: int = 0
    inherit_acls: bool = True
    groups: list[ChannelGroup] = []
    acls: list[ChannelACL] = []


class ChannelImportRequest(Schema):
    channels: list[ChannelData]


def export_channels(server) -> list[dict]:
    channels = server.getChannels()
    result = []
    for cid, ch in channels.items():
        if ch.temporary:
            continue
        acls, groups, inherit_acls = server.getACL(cid)
        channel_groups = []
        for g in groups:
            if g.inherited:
                continue
            if cid != 0 and g.inherit and g.inheritable:
                # Members aren't exported, and without them this only repeats the parent's group.
                continue
            channel_groups.append({
                "name": g.name,
                "inherit": g.inherit,
                "inheritable": g.inheritable,
            })
        channel_acls = []
        for a in acls:
            if a.inherited:
                continue
            channel_acls.append({
                "apply_here": a.applyHere,
                "apply_subs": a.applySubs,
                "group": a.group,
                "userid": a.userid,
                "allow": a.allow,
                "deny": a.deny,
            })
        result.append({
            "id": ch.id,
            "name": ch.name,
            "parent": ch.parent,
            "description": ch.description or "",
            "position": ch.position,
            "inherit_acls": inherit_acls,
            "groups": channel_groups,
            "acls": channel_acls,
        })
    return result


def _apply_acls(server, channel_id: int, groups: list[ChannelGroup], acls: list[ChannelACL], inherit_acls: bool):
    _, existing_groups, _ = server.getACL(channel_id)
    # setACL would turn inherited groups into copies on every single channel
    existing_groups = [g for g in existing_groups if not g.inherited]
    existing_by_name = {g.name: g for g in existing_groups}

    for gdata in groups:
        if gdata.name in existing_by_name:
            g = existing_by_name[gdata.name]
        else:
            g = MumbleServer.Group()
            g.name = gdata.name
            g.add = []
            g.remove = []
            existing_groups.append(g)
            existing_by_name[gdata.name] = g

        g.inherit = gdata.inherit
        g.inheritable = gdata.inheritable

    new_acls = []
    for adata in acls:
        if adata.userid >= 0:
            # User ids differ between servers, this would apply to someone else.
            logger.warning(f"Skipping ACL for user id {adata.userid} on channel {channel_id}")
            continue
        a = MumbleServer.ACL()
        a.applyHere = adata.apply_here
        a.applySubs = adata.apply_subs
        a.group = adata.group
        a.userid = adata.userid
        a.allow = adata.allow
        a.deny = adata.deny
        new_acls.append(a)

    server.setACL(channel_id, new_acls, existing_groups, inherit_acls)


def _remove_channels(server):
    """
    Remove every channel except root, deepest first.
    Removing a parent takes its whole tree in one call, which can run past the Ice timeout.
    Errors propagate, or the import would carry on with old channels mixed in.
    """
    channels = server.getChannels()

    def depth(cid):
        steps = 0
        while cid in channels and cid != 0:
            cid = channels[cid].parent
            steps += 1
        return steps

    for cid in sorted(channels, key=depth, reverse=True):
        if cid == 0:
            continue
        try:
            server.removeChannel(cid)
        except MumbleServer.InvalidChannelException:
            pass  # already gone, eg. a temporary channel that emptied


def import_channels(server, channels: list[ChannelData]) -> dict:
    _remove_channels(server)

    id_map = {0: 0}

    root_data = next((c for c in channels if c.id == 0), None)
    if root_data:
        _apply_acls(server, 0, root_data.groups, root_data.acls, root_data.inherit_acls)

    # BFS: create channels once their parent is known in id_map
    remaining = [c for c in channels if c.id != 0]
    max_passes = len(remaining) + 1

    for _ in range(max_passes):
        if not remaining:
            break
        next_remaining = []
        for ch in remaining:
            if ch.parent not in id_map:
                next_remaining.append(ch)
                continue

            new_id = server.addChannel(ch.name, id_map[ch.parent])

            # Each write is slow in Mumble, so skip those that would only set defaults
            if ch.description or ch.position:
                state = server.getChannelState(new_id)
                state.description = ch.description
                state.position = ch.position
                server.setChannelState(state)

            id_map[ch.id] = new_id

            if ch.groups or ch.acls or not ch.inherit_acls:
                _apply_acls(server, new_id, ch.groups, ch.acls, ch.inherit_acls)

        remaining = next_remaining

    return id_map
