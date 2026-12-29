from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer


@database_sync_to_async
def resolve_live_identity(user_id):
    from django.contrib.auth import get_user_model
    from django.core.exceptions import ObjectDoesNotExist
    from accounts.models import Library

    User = get_user_model()
    user = User.objects.filter(pk=user_id, is_active=True).first()

    if user is None:
        return None

    try:
        library = user.library
    except ObjectDoesNotExist:
        library = None

    if library is not None:
        return {
            "kind": "admin",
            "library_id": library.pk,
        }

    try:
        member = user.member_profile
    except ObjectDoesNotExist:
        member = None

    if member is None:
        return None

    library = Library.objects.filter(
        user_id=member.owner_id
    ).only("id").first()

    if library is None:
        return None

    return {
        "kind": "member",
        "library_id": library.pk,
        "member_id": member.pk,
    }


class LiveSyncConsumer(AsyncJsonWebsocketConsumer):

    async def connect(self):
        user = self.scope.get("user")

        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return

        identity = await resolve_live_identity(user.pk)

        if identity is None:
            await self.close(code=4403)
            return

        if not user.is_active:
            await self.close(code=4403)
            return

        self.joined_groups = []

        if identity["kind"] == "admin":
            groups = [
                "dg_library_" + str(identity["library_id"])
            ]
        else:
            groups = [
                "dg_member_" + str(identity["member_id"]),
                "dg_library_portal_" + str(identity["library_id"]),
            ]

        try:
            for group_name in groups:
                await self.channel_layer.group_add(
                    group_name,
                    self.channel_name
                )
                self.joined_groups.append(group_name)
        except Exception:
            await self.close(code=1011)
            return

        await self.accept()
        await self.send_json({"type": "connected"})

    async def disconnect(self, close_code):
        for group_name in getattr(self, "joined_groups", []):
            await self.channel_layer.group_discard(
                group_name,
                self.channel_name
            )

    async def receive_json(self, content, **kwargs):
        # This is a server-to-browser event channel.
        # Clients are not allowed to publish events.
        await self.close(code=1008)

    async def live_update(self, event):
        await self.send_json({
            "type": "update",
            "resource": event.get("resource", "dashboard"),
            "action": event.get("action", "changed"),
        })
