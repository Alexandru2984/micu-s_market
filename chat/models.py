from pathlib import PurePath

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone
from django.utils.text import get_valid_filename

from Micu_market.images import delete_stored_file

User = get_user_model()


def private_attachment_storage():
    """Local-disk storage for chat attachments regardless of default storage.

    Attachments are private: nginx blocks /media/chat/ and Django serves
    them only to conversation participants. They must never land in the
    public media bucket when MEDIA_STORAGE_BACKEND=s3.
    """
    return FileSystemStorage(location=settings.MEDIA_ROOT, base_url=settings.MEDIA_URL)

class Conversation(models.Model):
    """Conversation between two users about a listing"""
    participants = models.ManyToManyField(User, related_name='conversations', verbose_name="Participanți")
    listing = models.ForeignKey('listings.Listing', on_delete=models.CASCADE, related_name='conversations', verbose_name="Anunț")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Creat la")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Actualizat la")
    is_active = models.BooleanField(default=True, verbose_name="Activ")
    
    class Meta:
        ordering = ['-updated_at']
        verbose_name = "Conversație"
        verbose_name_plural = "Conversații"
        indexes = [
            models.Index(fields=['listing', 'is_active']),
            models.Index(fields=['is_active', '-updated_at']),
        ]
    
    def __str__(self):
        participants_names = " & ".join([p.username for p in self.participants.all()])
        return f"Conversație: {participants_names} - {self.listing.title}"
    
    def get_absolute_url(self):
        return reverse('chat:conversation', kwargs={'pk': self.pk})
    
    def get_other_participant(self, current_user):
        """Return the other participant in the conversation"""
        return self.participants.exclude(id=current_user.id).first()
    
    def get_last_message(self):
        """Return the last message in the conversation"""
        return self.messages.first()
    
    def mark_as_read(self, user):
        """Mark all messages as read for a user"""
        self.messages.filter(receiver=user, is_read=False).update(is_read=True)


class Message(models.Model):
    """Message in a conversation"""
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages', verbose_name="Conversație")
    sender = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sent_messages', verbose_name="Expeditor")
    receiver = models.ForeignKey(User, on_delete=models.CASCADE, related_name='received_messages', verbose_name="Destinatar")
    content = models.TextField(verbose_name="Conținut")
    is_read = models.BooleanField(default=False, verbose_name="Citit")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Trimis la")
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = "Mesaj"
        verbose_name_plural = "Mesaje"
        indexes = [
            models.Index(fields=['receiver', 'is_read']),
            models.Index(fields=['conversation', '-created_at']),
        ]
    
    def __str__(self):
        return f"De la {self.sender.username} către {self.receiver.username}: {self.content[:50]}..."
    
    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Update the conversation's updated_at — without write amplification
        Conversation.objects.filter(pk=self.conversation_id).update(
            updated_at=timezone.now()
        )


class MessageAttachment(models.Model):
    """Attachments for messages (images, documents)"""
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name='attachments', verbose_name="Mesaj")
    file = models.FileField(
        upload_to='chat/private/attachments/',
        storage=private_attachment_storage,
        verbose_name="Fișier",
    )
    filename = models.CharField(max_length=255, verbose_name="Nume fișier")
    file_type = models.CharField(max_length=50, verbose_name="Tip fișier")
    file_size = models.IntegerField(verbose_name="Dimensiune fișier")
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        verbose_name = "Atașament mesaj"
        verbose_name_plural = "Atașamente mesaje"
    
    def __str__(self):
        return f"Atașament: {self.filename}"

    @property
    def download_url(self):
        return reverse('chat:attachment_download', kwargs={'pk': self.pk})
    
    def save(self, *args, **kwargs):
        if self.file:
            self.filename = get_valid_filename(PurePath(self.file.name).name)
            self.file_size = self.file.size
            # Determine the file type
            if self.file.name.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                self.file_type = 'image'
            elif self.file.name.lower().endswith(('.pdf', '.doc', '.docx', '.txt', '.xls', '.xlsx')):
                self.file_type = 'document'
            else:
                self.file_type = 'other'
        super().save(*args, **kwargs)


@receiver(post_delete, sender=MessageAttachment, dispatch_uid="message_attachment_delete_file")
def delete_message_attachment_file(sender, instance, **kwargs):
    if instance.file:
        delete_stored_file(instance.file.storage, instance.file.name)
