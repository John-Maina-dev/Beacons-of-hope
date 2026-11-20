import uuid
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class Notification(models.Model):
    """
    In-app notification system supporting targeted member alerts and site-wide broadcasts.
    Displayed in navbar bell dropdowns and dedicated notification center.
    """

    TYPE_INFO = 'info'
    TYPE_SUCCESS = 'success'
    TYPE_WARNING = 'warning'
    TYPE_URGENT = 'urgent'
    LEVEL_INFO = TYPE_INFO
    LEVEL_SUCCESS = TYPE_SUCCESS
    LEVEL_WARNING = TYPE_WARNING
    LEVEL_ERROR = TYPE_URGENT
    NOTIFICATION_TYPE_CHOICES = [
        (TYPE_INFO, 'Information'),
        (TYPE_SUCCESS, 'Success / Milestone'),
        (TYPE_WARNING, 'Warning / Attention'),
        (TYPE_URGENT, 'Urgent Alert'),
    ]

    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
        help_text='Target user. Null if broadcast to all or a role.',
    )
    target_role = models.CharField(max_length=25, blank=True, help_text='Role filter if broadcast (e.g. user, admin, super_admin)')
    title = models.CharField(max_length=200)
    message = models.TextField()
    link_url = models.CharField(max_length=255, blank=True)
    notification_type = models.CharField(max_length=15, choices=NOTIFICATION_TYPE_CHOICES, default=TYPE_INFO)
    is_broadcast = models.BooleanField(default=False, db_index=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __init__(self, *args, **kwargs):
        if 'level' in kwargs and 'notification_type' not in kwargs:
            kwargs['notification_type'] = kwargs.pop('level')
        super().__init__(*args, **kwargs)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', 'is_read', '-created_at']),
            models.Index(fields=['is_broadcast', 'target_role', '-created_at']),
        ]

    def __str__(self):
        dest = self.recipient.username if self.recipient else f"Broadcast ({self.target_role or 'All'})"
        return f"[{self.notification_type.upper()}] To {dest}: {self.title}"

    @classmethod
    def create_for_user(cls, user, title, message, link_url='', notification_type='info'):
        """Helper to create a private notification for a specific user."""
        return cls.objects.create(
            recipient=user,
            title=title,
            message=message,
            link_url=link_url,
            notification_type=notification_type,
            is_broadcast=False,
        )

    @classmethod
    def broadcast(cls, title, message, link_url='', target_role='', notification_type='info'):
        """Helper to create a global or role-filtered broadcast notification."""
        return cls.objects.create(
            recipient=None,
            target_role=target_role,
            title=title,
            message=message,
            link_url=link_url,
            notification_type=notification_type,
            is_broadcast=True,
        )


class UserNotificationPreference(models.Model):
    """User-specific communication and alert delivery preferences."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='notification_preferences')
    email_on_approval = models.BooleanField(default=True)
    email_on_role_change = models.BooleanField(default=True)
    email_on_announcements = models.BooleanField(default=True)
    email_on_new_albums = models.BooleanField(default=True)
    in_app_notifications = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Preferences for {self.user.username}"


class ContactMessage(models.Model):
    """Inbound contact form messages with spam verification, intent detection, and reclassification."""

    STATUS_SUBMITTED = 'submitted'
    STATUS_UNDER_REVIEW = 'under_review'
    STATUS_RESPONDED = 'responded'
    STATUS_RECLASSIFIED = 'reclassified'
    STATUS_ARCHIVED = 'archived'

    STATUS_CHOICES = [
        (STATUS_SUBMITTED, 'Submitted'),
        (STATUS_UNDER_REVIEW, 'Under Review'),
        (STATUS_RESPONDED, 'Responded'),
        (STATUS_RECLASSIFIED, 'Reclassified to Application'),
        (STATUS_ARCHIVED, 'Archived'),
    ]

    reference_no = models.CharField(max_length=24, blank=True, db_index=True)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contact_messages',
    )
    name = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=50, blank=True)
    subject = models.CharField(max_length=200)
    message = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_SUBMITTED, db_index=True)
    is_read = models.BooleanField(default=False, db_index=True)
    is_archived = models.BooleanField(default=False, db_index=True)
    needs_review = models.BooleanField(default=False, db_index=True)
    review_reason = models.CharField(max_length=255, blank=True)
    detected_type = models.CharField(max_length=30, blank=True)
    reclassified_to = models.CharField(max_length=40, blank=True)
    status_timeline = models.JSONField(default=list, blank=True)
    internal_notes_log = models.JSONField(default=list, blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_message = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_contact_messages',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.reference_no or "ENQ"} — {self.subject} from {self.name} ({self.email})'

    @property
    def application_type_key(self) -> str:
        return 'enquiry'

    @classmethod
    def detect_application_intent(cls, subject: str, message: str) -> tuple[bool, str, str]:
        """
        Inspect enquiry subject and message to detect if the sender is trying to apply
        as a Student, Volunteer, Mentor, Intern, Partner, or Equipment Donor via the contact form.
        Returns (needs_review, detected_type, review_reason).
        """
        combined = f'{subject or ""} {message or ""}'.lower()
        rules = [
            ('mentor', ('mentor', 'mentorship', 'mentoring')),
            ('intern', ('intern', 'internship', 'attachment', 'industrial attachment')),
            ('volunteer', ('volunteer', 'volunteering', 'join as a volunteer')),
            ('student', ('apply for cohort', 'join cohort', 'trainee', 'admission', 'scholarship application', 'enroll in')),
            ('equipment', ('donate laptop', 'donate equipment', 'donate hardware', 'solar kit', 'drip kit')),
            ('sponsor', ('sponsor a cohort', 'sponsor youth', 'fund a project')),
            ('partner', ('partnership proposal', 'partner with', 'institutional partnership', 'mou', 'collaborate with')),
        ]
        for target_type, keywords in rules:
            for kw in keywords:
                if kw in combined:
                    return (
                        True,
                        target_type,
                        f'Enquiry mentions "{kw}" — suggested reclassification to {target_type.title()} application.',
                    )
        return False, '', ''

    def append_timeline(self, status_val: str, actor_name: str = 'System', note: str = ''):
        history = list(self.status_timeline or [])
        history.append({
            'status': status_val,
            'actor': actor_name,
            'note': (note or '')[:300],
            'timestamp': timezone.now().isoformat(),
        })
        self.status_timeline = history[-30:]

    def append_internal_note(self, actor_name: str, note: str):
        notes = list(self.internal_notes_log or [])
        notes.append({
            'actor': actor_name,
            'note': (note or '').strip()[:1000],
            'timestamp': timezone.now().isoformat(),
        })
        self.internal_notes_log = notes[-50:]

    def soft_delete(self, actor=None):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by = actor
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])

    def restore(self):
        self.is_deleted = False
        self.deleted_at = None
        self.deleted_by = None
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])

    def save(self, *args, **kwargs):
        if not self.reference_no:
            year = timezone.now().year
            unique_part = uuid.uuid4().hex[:4].upper()
            self.reference_no = f'ENQ-{year}-{unique_part}'
        super().save(*args, **kwargs)


# Backwards compatibility alias
AdminNotification = Notification

