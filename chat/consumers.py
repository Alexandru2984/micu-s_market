"""WebSocket consumer for real-time chat.

Security: the connection is accepted only for an authenticated participant of the
conversation. The Origin is validated in asgi.py (AllowedHostsOriginValidator)."""
import json
import time

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache

from Micu_market.security import websocket_session_is_valid

from .broadcast import conversation_group, serialize_message

# Minimum interval between two messages on the same connection (anti-spam;
# django-ratelimit does not cover WebSockets).
MIN_MESSAGE_INTERVAL = 0.3
# Typing indicators are broadcast to the group: throttle them per connection.
MIN_TYPING_INTERVAL = 2.0
MIN_READ_INTERVAL = 1.0
# Frames bigger than this are dropped without being parsed.
MAX_FRAME_CHARS = 16 * 1024
# Messages per minute per user across *all* conversations, as a multiple of
# the per-conversation limit (stops spraying many conversations at once).
GLOBAL_RATE_MULTIPLIER = 3

# Close codes (4000-4999 are reserved for applications).
CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403


class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.user = self.scope.get("user")
        self.conversation_id = int(self.scope["url_route"]["kwargs"]["pk"])
        self._last_message_ts = 0.0
        self._last_typing_ts = 0.0
        self._last_read_ts = 0.0

        if self.user is None or not self.user.is_authenticated:
            await self.close(code=CLOSE_UNAUTHENTICATED)
            return
        if not await self._can_use_conversation():
            await self.close(code=CLOSE_FORBIDDEN)
            return

        self.group = conversation_group(self.conversation_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

        # On open, mark as read and notify the other side (read receipts).
        await self._mark_read()
        await self.channel_layer.group_send(self.group, {"type": "chat.read", "by": self.user.id})

    async def disconnect(self, code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data or len(text_data) > MAX_FRAME_CHARS:
            return
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return

        msg_type = data.get("type")
        if msg_type == "message":
            await self._handle_message(data)
        elif msg_type == "typing":
            now = time.monotonic()
            if now - self._last_typing_ts < MIN_TYPING_INTERVAL:
                return
            self._last_typing_ts = now
            if not await self._ensure_access():
                return
            await self.channel_layer.group_send(self.group, {"type": "chat.typing", "user_id": self.user.id})
        elif msg_type == "read":
            now = time.monotonic()
            if now - self._last_read_ts < MIN_READ_INTERVAL:
                return
            self._last_read_ts = now
            if not await self._ensure_access():
                return
            await self._mark_read()
            await self.channel_layer.group_send(self.group, {"type": "chat.read", "by": self.user.id})

    async def _handle_message(self, data):
        content = data.get("content")
        if not isinstance(content, str):
            return
        content = content.strip()
        if not content:
            return
        if len(content) > settings.CHAT_MESSAGE_MAX_LENGTH:
            content = content[: settings.CHAT_MESSAGE_MAX_LENGTH]

        now = time.monotonic()
        if now - self._last_message_ts < MIN_MESSAGE_INTERVAL:
            return
        self._last_message_ts = now

        # The socket may have been open for hours: re-check that the user is
        # still active, still a participant and the conversation still open
        # (bans / deactivations / closed conversations take effect immediately).
        if not await self._ensure_access():
            return

        if await self._is_rate_limited():
            await self.send(text_data=json.dumps({"type": "error", "code": "rate_limited"}))
            return

        message = await self._save_message(content)
        if message is None:
            await self.send(text_data=json.dumps({"type": "error", "code": "forbidden"}))
            await self.close(code=CLOSE_FORBIDDEN)
            return
        payload = await self._serialize(message)
        await self.channel_layer.group_send(self.group, {"type": "chat.message", "message": payload})

    # --- group handlers -> client ---
    async def chat_message(self, event):
        if not await self._ensure_access():
            return
        await self.send(text_data=json.dumps({"type": "message", "message": event["message"]}))

    async def chat_typing(self, event):
        if not await self._ensure_access():
            return
        if event["user_id"] != self.user.id:
            await self.send(text_data=json.dumps({"type": "typing", "user_id": event["user_id"]}))

    async def chat_read(self, event):
        if not await self._ensure_access():
            return
        if event["by"] != self.user.id:
            await self.send(text_data=json.dumps({"type": "read", "by": event["by"]}))

    async def _ensure_access(self):
        if getattr(self, "_access_revoked", False):
            return False
        if await self._can_use_conversation():
            return True
        self._access_revoked = True
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)
        await self.close(code=CLOSE_FORBIDDEN)
        return False

    # --- DB access ---
    def _allowed_conversation_qs(self):
        from .models import Conversation
        return Conversation.objects.filter(
            pk=self.conversation_id,
            is_active=True,
            participants=self.user,
        )

    @database_sync_to_async
    def _can_use_conversation(self):
        User = get_user_model()
        # Fresh read: scope["user"] is a snapshot taken at handshake time.
        if not User.objects.filter(pk=self.user.pk, is_active=True).exists():
            return False
        return websocket_session_is_valid(self.scope) and self._allowed_conversation_qs().exists()

    @database_sync_to_async
    def _save_message(self, content):
        from notifications.models import Notification

        from .models import Message

        conversation = self._allowed_conversation_qs().first()
        if conversation is None:
            return None
        receiver = conversation.get_other_participant(self.user)
        if receiver is None or not receiver.is_active:
            return None
        message = Message.objects.create(
            conversation=conversation,
            sender=self.user,
            receiver=receiver,
            content=content,
        )
        Notification.objects.create(
            recipient=receiver,
            notification_type="new_message",
            title="Mesaj nou",
            message=f"{self.user.get_full_name() or self.user.username} ți-a trimis un mesaj.",
            related_object_type="Conversation",
            related_object_id=conversation.pk,
            action_url=conversation.get_absolute_url(),
        )
        return message

    @database_sync_to_async
    def _serialize(self, message):
        return serialize_message(message)

    @database_sync_to_async
    def _mark_read(self):
        conversation = self._allowed_conversation_qs().first()
        if conversation is not None:
            conversation.mark_as_read(self.user)

    @database_sync_to_async
    def _is_rate_limited(self):
        limit = getattr(settings, "CHAT_WS_MESSAGE_RATE_PER_MINUTE", 60)
        if limit <= 0:
            return False

        bucket = int(time.time() // 60)
        per_conversation = f"chat:ws:send:{self.user.id}:{self.conversation_id}:{bucket}"
        per_user = f"chat:ws:send:{self.user.id}:all:{bucket}"
        return (
            _incr_bucket(per_conversation) > limit
            or _incr_bucket(per_user) > limit * GLOBAL_RATE_MULTIPLIER
        )


def _incr_bucket(key):
    if cache.add(key, 1, timeout=70):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=70)
        return 1
