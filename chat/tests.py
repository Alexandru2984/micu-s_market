"""
Teste pentru sistemul de chat — conversații și mesaje
"""
import asyncio
import json
import tempfile
import time
import zipfile
from io import BytesIO

from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from categories.models import Category
from listings.models import Listing
from notifications.models import Notification

from .consumers import ChatConsumer
from .models import Conversation, Message, MessageAttachment
from .validators import is_allowed_chat_attachment

User = get_user_model()

INMEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


class ChatConversationTestCase(TestCase):
    """Tests for conversation access control"""

    def setUp(self):
        self.client = Client()
        self.buyer = User.objects.create_user(
            username='buyer',
            email='buyer@example.com',
            password='BuyerPass123!'
        )
        self.seller = User.objects.create_user(
            username='seller',
            email='seller@example.com',
            password='SellerPass123!'
        )
        self.third_user = User.objects.create_user(
            username='third',
            email='third@example.com',
            password='ThirdPass123!'
        )
        self.category = Category.objects.create(
            name='Chat Test Cat',
            slug='chat-test-cat',
            is_active=True
        )
        self.listing = Listing.objects.create(
            title='Produs de test chat',
            description='Test',
            price=200.00,
            owner=self.seller,
            category=self.category,
            city='Timișoara',
            status='active'
        )

    def test_start_conversation_requires_login(self):
        """Starting a conversation requires authentication"""
        response = self.client.post(
            reverse('chat:start_conversation', kwargs={'listing_slug': self.listing.slug})
        )
        self.assertEqual(response.status_code, 302)

    def test_start_conversation_requires_post(self):
        """Starting a conversation does not accept GET"""
        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.get(
            reverse('chat:start_conversation', kwargs={'listing_slug': self.listing.slug})
        )
        self.assertEqual(response.status_code, 405)
        self.assertFalse(Conversation.objects.exists())

    def test_cannot_start_conversation_with_self(self):
        """The seller cannot start a conversation with themselves"""
        self.client.login(username='seller', password='SellerPass123!')
        response = self.client.post(
            reverse('chat:start_conversation', kwargs={'listing_slug': self.listing.slug})
        )
        self.assertEqual(response.status_code, 302)
        # No conversation must be created
        self.assertFalse(Conversation.objects.exists())

    def test_mark_conversation_read_requires_post(self):
        """The separate mark-as-read endpoint does not accept GET"""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.get(
            reverse('chat:mark_read', kwargs={'pk': conv.pk})
        )
        self.assertEqual(response.status_code, 405)

    def test_unread_count_requires_get(self):
        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(reverse('chat:unread_count'))

        self.assertEqual(response.status_code, 405)

    def test_search_users_requires_get(self):
        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(reverse('chat:search_users'), {'q': 'seller'})

        self.assertEqual(response.status_code, 405)

    def test_conversation_page_renders_for_participant(self):
        """The conversation page renders correctly for a participant."""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)
        Message.objects.create(conversation=conv, sender=self.seller, receiver=self.buyer, content='Salut!')

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.get(reverse('chat:conversation', kwargs={'pk': conv.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-conversation-id')
        self.assertContains(response, 'chat-conversation__messages')

    def test_third_user_cannot_access_conversation(self):
        """A third-party user cannot access others' conversation"""
        # Create the conversation between buyer and seller
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)
        
        # The third user tries to access it
        self.client.login(username='third', password='ThirdPass123!')
        response = self.client.get(
            reverse('chat:conversation', kwargs={'pk': conv.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_inbox_requires_login(self):
        """The inbox requires authentication"""
        response = self.client.get(reverse('chat:inbox'))
        self.assertEqual(response.status_code, 302)

    def test_send_message_requires_post(self):
        """Sending messages requires POST"""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)
        
        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.get(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk})
        )
        self.assertEqual(response.status_code, 405)

    def test_send_empty_message_rejected(self):
        """Mesajele goale sunt respinse"""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)
        
        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
            {'content': '   '},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 400)

    @override_settings(CHAT_MESSAGE_MAX_LENGTH=20)
    def test_send_too_long_message_rejected(self):
        """Mesajele peste limita server-side sunt respinse."""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
            {'content': 'x' * 21},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Message.objects.count(), 0)

    def test_send_message_to_closed_conversation_rejected(self):
        conv = Conversation.objects.create(listing=self.listing, is_active=False)
        conv.participants.add(self.buyer, self.seller)

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
            {'content': 'Salut'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Message.objects.count(), 0)

    def test_send_message_to_deactivated_user_rejected(self):
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)
        User.objects.filter(pk=self.seller.pk).update(is_active=False)

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
            {'content': 'Salut'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Message.objects.count(), 0)

    def test_send_message_creates_receiver_notification(self):
        """A new message creates a notification for the recipient."""
        conv = Conversation.objects.create(listing=self.listing)
        conv.participants.add(self.buyer, self.seller)

        self.client.login(username='buyer', password='BuyerPass123!')
        response = self.client.post(
            reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
            {'content': 'Salut'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        notification = Notification.objects.get(recipient=self.seller, notification_type='new_message')
        self.assertEqual(notification.related_object_id, conv.pk)

    def test_send_message_accepts_valid_text_attachment(self):
        """Valid text attachments are saved."""
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                conv = Conversation.objects.create(listing=self.listing)
                conv.participants.add(self.buyer, self.seller)

                self.client.login(username='buyer', password='BuyerPass123!')
                response = self.client.post(
                    reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
                    {
                        'content': 'mesaj cu atasament',
                        'attachments': SimpleUploadedFile(
                            'nota.txt',
                            b'continut valid',
                            content_type='text/plain',
                        ),
                    },
                    HTTP_X_REQUESTED_WITH='XMLHttpRequest',
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(MessageAttachment.objects.count(), 1)
                self.assertEqual(response.json()['message']['attachments'][0]['filename'], 'nota.txt')

    def test_send_message_skips_spoofed_pdf_attachment(self):
        """Files that only pretend to be PDFs are ignored."""
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                conv = Conversation.objects.create(listing=self.listing)
                conv.participants.add(self.buyer, self.seller)

                self.client.login(username='buyer', password='BuyerPass123!')
                response = self.client.post(
                    reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
                    {
                        'content': 'mesaj cu pdf fals',
                        'attachments': SimpleUploadedFile(
                            'contract.pdf',
                            b'nu este pdf',
                            content_type='application/pdf',
                        ),
                    },
                    HTTP_X_REQUESTED_WITH='XMLHttpRequest',
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(MessageAttachment.objects.count(), 0)
                self.assertEqual(response.json()['message']['attachments'], [])

    def test_send_message_skips_invalid_image_attachment(self):
        """Imaginile corupte sau false sunt ignorate."""
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                conv = Conversation.objects.create(listing=self.listing)
                conv.participants.add(self.buyer, self.seller)

                self.client.login(username='buyer', password='BuyerPass123!')
                response = self.client.post(
                    reverse('chat:send_message', kwargs={'conversation_pk': conv.pk}),
                    {
                        'content': 'mesaj cu imagine falsa',
                        'attachments': SimpleUploadedFile(
                            'poza.jpg',
                            b'nu este imagine',
                            content_type='image/jpeg',
                        ),
                    },
                    HTTP_X_REQUESTED_WITH='XMLHttpRequest',
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(MessageAttachment.objects.count(), 0)
                self.assertEqual(response.json()['message']['attachments'], [])

    def test_office_attachment_with_too_many_zip_members_is_rejected(self):
        """Office archives with excessive member counts are rejected."""
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types></Types>")
            archive.writestr("word/document.xml", "<document></document>")
            for index in range(1001):
                archive.writestr(f"word/extra-{index}.xml", "")
        buffer.seek(0)

        uploaded = SimpleUploadedFile(
            "many-files.docx",
            buffer.read(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

        self.assertFalse(is_allowed_chat_attachment(uploaded))

    def test_attachment_download_allowed_for_participant(self):
        """Conversation participants can download the attachments."""
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                conv = Conversation.objects.create(listing=self.listing)
                conv.participants.add(self.buyer, self.seller)
                message = Message.objects.create(
                    conversation=conv,
                    sender=self.buyer,
                    receiver=self.seller,
                    content='cu atasament',
                )
                attachment = MessageAttachment.objects.create(
                    message=message,
                    file=SimpleUploadedFile('secret.txt', b'secret', content_type='text/plain'),
                )

                self.client.login(username='buyer', password='BuyerPass123!')
                response = self.client.get(
                    reverse('chat:attachment_download', kwargs={'pk': attachment.pk})
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Cache-Control'], 'private, no-store')
                self.assertEqual(response['Pragma'], 'no-cache')
                self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    def test_attachment_download_denied_for_non_participant(self):
        """Users outside the conversation cannot download the attachments."""
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                conv = Conversation.objects.create(listing=self.listing)
                conv.participants.add(self.buyer, self.seller)
                message = Message.objects.create(
                    conversation=conv,
                    sender=self.buyer,
                    receiver=self.seller,
                    content='cu atasament',
                )
                attachment = MessageAttachment.objects.create(
                    message=message,
                    file=SimpleUploadedFile('secret.txt', b'secret', content_type='text/plain'),
                )

                self.client.login(username='third', password='ThirdPass123!')
                response = self.client.get(
                    reverse('chat:attachment_download', kwargs={'pk': attachment.pk})
                )
                self.assertEqual(response.status_code, 404)


@override_settings(CHANNEL_LAYERS=INMEMORY_LAYER)
class ChatConsumerTestCase(TransactionTestCase):
    """Tests for the WebSocket consumer (real-time chat)."""

    def setUp(self):
        cache.clear()
        self.buyer = User.objects.create_user(username='ws_buyer', email='wsb@example.com', password='WsBuyer123!')
        self.seller = User.objects.create_user(username='ws_seller', email='wss@example.com', password='WsSeller123!')
        self.outsider = User.objects.create_user(username='ws_out', email='wso@example.com', password='WsOut123!')
        self.category = Category.objects.create(name='WS Cat', slug='ws-cat', is_active=True)
        self.listing = Listing.objects.create(
            title='Produs WS', description='Test', price=100.00,
            owner=self.seller, category=self.category, city='Cluj', status='active',
        )
        self.conv = Conversation.objects.create(listing=self.listing)
        self.conv.participants.add(self.buyer, self.seller)

    def _communicator(self, user):
        scope = {
            "type": "websocket",
            "path": f"/ws/chat/{self.conv.pk}/",
            "headers": [],
            "subprotocols": [],
            "query_string": b"",
            "user": user,
            "url_route": {"kwargs": {"pk": self.conv.pk}},
        }
        return ApplicationCommunicator(ChatConsumer.as_asgi(), scope)

    @staticmethod
    async def _connect(comm):
        await comm.send_input({"type": "websocket.connect"})
        out = await comm.receive_output(timeout=5)
        return out["type"] == "websocket.accept"

    @staticmethod
    async def _close(comm):
        await comm.send_input({"type": "websocket.disconnect", "code": 1000})

    def test_non_participant_is_rejected(self):
        async def run():
            comm = self._communicator(self.outsider)
            return await self._connect(comm)
        self.assertFalse(async_to_sync(run)())

    def test_anonymous_is_rejected(self):
        async def run():
            comm = self._communicator(AnonymousUser())
            return await self._connect(comm)
        self.assertFalse(async_to_sync(run)())

    def test_message_delivered_live_to_other_participant(self):
        async def run():
            buyer_comm = self._communicator(self.buyer)
            seller_comm = self._communicator(self.seller)
            self.assertTrue(await self._connect(buyer_comm))
            self.assertTrue(await self._connect(seller_comm))
            await buyer_comm.send_input(
                {"type": "websocket.receive", "text": json.dumps({"type": "message", "content": "salut prin websocket"})}
            )
            # The seller (the other party) receives the message live, without a reload.
            received = None
            for _ in range(5):
                out = await seller_comm.receive_output(timeout=5)
                payload = json.loads(out.get("text", "{}")) if out.get("type") == "websocket.send" else {}
                if payload.get("type") == "message":
                    received = payload
                    break
            await self._close(buyer_comm)
            await self._close(seller_comm)
            return received
        received = async_to_sync(run)()
        self.assertIsNotNone(received)
        self.assertEqual(received["message"]["content"], "salut prin websocket")
        self.assertEqual(received["message"]["sender"], "ws_buyer")
        # Persisted in the DB + notification for the recipient.
        self.assertTrue(Message.objects.filter(conversation=self.conv, content="salut prin websocket").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.seller, notification_type="new_message").exists())

    @override_settings(CHAT_WS_MESSAGE_RATE_PER_MINUTE=1)
    def test_websocket_message_rate_limit_is_enforced_across_connection(self):
        # The limiter counts per minute bucket (time.time() // 60). If the
        # first message lands at the end of a bucket and the second in the
        # next one, the limit legitimately resets and the test would hang
        # waiting for the error frame. Start clear of the boundary.
        seconds_into_minute = time.time() % 60
        if seconds_into_minute > 56:
            time.sleep(60.5 - seconds_into_minute)

        async def run():
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            await comm.send_input(
                {"type": "websocket.receive", "text": json.dumps({"type": "message", "content": "primul mesaj"})}
            )

            first_received = None
            for _ in range(5):
                out = await comm.receive_output(timeout=5)
                payload = json.loads(out.get("text", "{}")) if out.get("type") == "websocket.send" else {}
                if payload.get("type") == "message":
                    first_received = payload
                    break
            self.assertIsNotNone(first_received)

            await asyncio.sleep(0.35)
            await comm.send_input(
                {"type": "websocket.receive", "text": json.dumps({"type": "message", "content": "al doilea mesaj"})}
            )

            limited = None
            for _ in range(5):
                out = await comm.receive_output(timeout=5)
                payload = json.loads(out.get("text", "{}")) if out.get("type") == "websocket.send" else {}
                if payload.get("type") == "error":
                    limited = payload
                    break
            await self._close(comm)
            return limited

        limited = async_to_sync(run)()
        self.assertEqual(limited, {"type": "error", "code": "rate_limited"})
        self.assertTrue(Message.objects.filter(conversation=self.conv, content="primul mesaj").exists())
        self.assertFalse(Message.objects.filter(conversation=self.conv, content="al doilea mesaj").exists())

    def _send_and_collect(self, comm, payload, wanted_types=("error", "message")):
        async def collect():
            await comm.send_input({"type": "websocket.receive", "text": json.dumps(payload)})
            events = []
            for _ in range(5):
                try:
                    out = await comm.receive_output(timeout=2)
                except Exception:
                    break
                events.append(out)
                if out.get("type") == "websocket.close":
                    break
            return events
        return collect()

    def test_closed_conversation_is_rejected_on_connect(self):
        Conversation.objects.filter(pk=self.conv.pk).update(is_active=False)

        async def run():
            return await self._connect(self._communicator(self.buyer))
        self.assertFalse(async_to_sync(run)())

    def test_user_deactivated_while_connected_cannot_send(self):
        async def run():
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            await database_sync_to_async(
                lambda: User.objects.filter(pk=self.buyer.pk).update(is_active=False)
            )()
            return await self._send_and_collect(comm, {"type": "message", "content": "dupa ban"})

        events = async_to_sync(run)()
        self.assertIn("websocket.close", [e.get("type") for e in events])
        close = next(e for e in events if e.get("type") == "websocket.close")
        self.assertEqual(close.get("code"), 4403)
        self.assertFalse(Message.objects.filter(content="dupa ban").exists())

    def test_conversation_closed_while_connected_cannot_send(self):
        async def run():
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            await database_sync_to_async(
                lambda: Conversation.objects.filter(pk=self.conv.pk).update(is_active=False)
            )()
            return await self._send_and_collect(comm, {"type": "message", "content": "conv inchisa"})

        events = async_to_sync(run)()
        self.assertIn("websocket.close", [e.get("type") for e in events])
        self.assertFalse(Message.objects.filter(content="conv inchisa").exists())

    def test_revoked_participant_cannot_receive_group_messages(self):
        from channels.layers import get_channel_layer

        from .broadcast import conversation_group

        async def run():
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            await database_sync_to_async(self.conv.participants.remove)(self.buyer)
            await get_channel_layer().group_send(conversation_group(self.conv.pk), {
                "type": "chat.message", "message": {"content": "private after removal"},
            })
            event = await comm.receive_output(timeout=5)
            await self._close(comm)
            return event

        event = async_to_sync(run)()
        self.assertEqual(event, {"type": "websocket.close", "code": 4403})

    def test_revoked_session_cannot_receive_new_messages(self):
        from datetime import timedelta
        from importlib import import_module

        from channels.layers import get_channel_layer
        from django.conf import settings
        from django.contrib.sessions.models import Session
        from django.utils import timezone

        from .broadcast import conversation_group

        for reason in ("logout", "expiry", "password_change"):
            with self.subTest(reason=reason):
                client = Client()
                client.force_login(self.buyer)
                key = client.session.session_key
                store = import_module(settings.SESSION_ENGINE).SessionStore(session_key=key)

                def revoke(reason=reason, key=key):
                    if reason == "logout":
                        Session.objects.filter(session_key=key).delete()
                    elif reason == "expiry":
                        Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(seconds=1))
                    else:
                        self.buyer.set_password("Changed-regression-passphrase")
                        self.buyer.save(update_fields=["password"])

                async def run(store=store, revoke=revoke):
                    comm = self._communicator(self.buyer)
                    comm.scope["session"] = store
                    self.assertTrue(await self._connect(comm))
                    await database_sync_to_async(revoke)()
                    await get_channel_layer().group_send(conversation_group(self.conv.pk), {
                        "type": "chat.message", "message": {"content": "private after session revocation"},
                    })
                    event = await comm.receive_output(timeout=5)
                    await self._close(comm)
                    return event

                self.assertEqual(async_to_sync(run)(), {"type": "websocket.close", "code": 4403})

    def test_revoked_participant_cannot_send_typing_or_read_events(self):
        async def run(event_type):
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            await database_sync_to_async(self.conv.participants.remove)(self.buyer)
            await comm.send_input({"type": "websocket.receive", "text": json.dumps({"type": event_type})})
            event = await comm.receive_output(timeout=2)
            await self._close(comm)
            await database_sync_to_async(self.conv.participants.add)(self.buyer)
            return event

        for event_type in ("typing", "read"):
            with self.subTest(event_type=event_type):
                event = async_to_sync(run)(event_type)
                self.assertEqual(event, {"type": "websocket.close", "code": 4403})

    def test_oversized_and_malformed_frames_are_ignored(self):
        async def run():
            comm = self._communicator(self.buyer)
            self.assertTrue(await self._connect(comm))
            for text in ("x" * (20 * 1024), "[1, 2]", json.dumps({"type": "message", "content": 123})):
                await comm.send_input({"type": "websocket.receive", "text": text})
            nothing = await comm.receive_nothing(timeout=0.5)
            await self._close(comm)
            return nothing

        self.assertTrue(async_to_sync(run)())
        self.assertFalse(Message.objects.filter(conversation=self.conv).exists())
