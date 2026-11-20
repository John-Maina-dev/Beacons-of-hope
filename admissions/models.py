import secrets
import uuid
from datetime import timedelta
from django.contrib.auth.models import User
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from programs.models import Program


class Cohort(models.Model):
    STATUS_DRAFT = 'draft'
    STATUS_UPCOMING = 'upcoming'
    STATUS_OPEN = 'open'
    STATUS_IN_PROGRESS = 'in_progress'
    STATUS_CLOSED = 'closed'
    STATUS_COMPLETED = 'completed'

    STATUS_CHOICES = [
        (STATUS_OPEN, 'Open for Applications'),
        (STATUS_DRAFT, 'Draft (Hidden from Application Form)'),
        (STATUS_CLOSED, 'Closed for Applications'),
        (STATUS_UPCOMING, 'Upcoming / Opening Soon'),
        (STATUS_IN_PROGRESS, 'In Progress / Ongoing'),
        (STATUS_COMPLETED, 'Completed'),
    ]

    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='cohorts')
    name = models.CharField(max_length=150, help_text='e.g. Cohort 8 — Spring 2026')
    slug = models.SlugField(max_length=160, unique=True, blank=True)
    start_date = models.DateField(db_index=True)
    end_date = models.DateField()
    capacity = models.PositiveIntegerField(default=30)
    enrolled_count = models.PositiveIntegerField(default=0)
    application_opens_date = models.DateField(
        null=True,
        blank=True,
        help_text='Optional date when applications open. Leave blank to open immediately.',
    )
    application_deadline = models.DateField(
        null=True,
        blank=True,
        help_text='Optional closing date for applications.',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name='Show on website',
        help_text='When checked, this cohort is visible on the public application form.',
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date', 'name']
        verbose_name = 'Cohort'
        verbose_name_plural = 'Cohorts'
        indexes = [
            models.Index(fields=['is_active', 'status', '-start_date']),
        ]

    def __str__(self):
        return f'{self.program.title} — {self.name}'

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(f'{self.program.title}-{self.name}') or 'cohort'
            candidate = base_slug
            idx = 1
            while Cohort.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base_slug}-{idx}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)
        try:
            from django.core.cache import cache
            cache.delete_many(['public_cohorts_list', 'home_page_context'])
        except Exception:
            pass

    def delete(self, *args, **kwargs):
        res = super().delete(*args, **kwargs)
        try:
            from django.core.cache import cache
            cache.delete_many(['public_cohorts_list', 'home_page_context'])
        except Exception:
            pass
        return res

    @property
    def accepted_count(self):
        annotated = getattr(self, '_accepted_count', None)
        if annotated is not None:
            return max(int(self.enrolled_count or 0), int(annotated))
        db_accepted = self.applications.filter(status=TraineeApplication.STATUS_ACCEPTED, is_deleted=False).count()
        return max(int(self.enrolled_count or 0), db_accepted)

    @property
    def remaining_seats(self):
        return max(0, self.capacity - self.accepted_count)

    @property
    def is_full(self):
        return self.capacity > 0 and self.accepted_count >= self.capacity

    @property
    def public_status_key(self) -> str:
        """Return one of: 'draft', 'full', 'closed', 'closing_soon', 'open'."""
        if not self.is_active or self.status == self.STATUS_DRAFT:
            return 'draft'
        if self.status in (self.STATUS_CLOSED, self.STATUS_COMPLETED, self.STATUS_IN_PROGRESS):
            return 'closed'
        today = timezone.localdate()
        if self.application_opens_date and today < self.application_opens_date:
            return 'closed'
        if self.application_deadline and today > self.application_deadline:
            return 'closed'
        if self.is_full:
            return 'full'
        if self.application_deadline and 0 <= (self.application_deadline - today).days <= 14:
            return 'closing_soon'
        if 0 < self.remaining_seats <= 5 and self.capacity > 5:
            return 'closing_soon'
        return 'open'

    @property
    def public_status_label(self) -> str:
        key = self.public_status_key
        labels = {
            'open': 'Open',
            'closing_soon': 'Closing soon',
            'full': 'Full',
            'closed': 'Closed',
            'draft': 'Draft',
        }
        return labels.get(key, 'Open')

    @property
    def is_open_for_applications(self) -> bool:
        return self.public_status_key in ('open', 'closing_soon')

    @property
    def public_option_label(self) -> str:
        start_str = self.start_date.strftime('%b %d, %Y') if self.start_date else 'TBA'
        return f'{self.program.title} — {self.name} (Starts {start_str} • {self.public_status_label})'


class TraineeApplication(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_UNDER_REVIEW = 'under_review'
    STATUS_MORE_INFO = 'more_info'
    STATUS_ACCEPTED = 'accepted'
    STATUS_WAITLISTED = 'waitlisted'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'

    STATUS_CHOICES = [
        (STATUS_PENDING, 'Submitted / Pending Review'),
        (STATUS_UNDER_REVIEW, 'Under Review'),
        (STATUS_MORE_INFO, 'More Info Requested'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_WAITLISTED, 'Waitlisted'),
        (STATUS_REJECTED, 'Declined'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]

    GENDER_FEMALE = 'female'
    GENDER_MALE = 'male'
    GENDER_OTHER = 'other'

    GENDER_CHOICES = [
        (GENDER_FEMALE, 'Female'),
        (GENDER_MALE, 'Male'),
        (GENDER_OTHER, 'Prefer not to say'),
    ]

    reference_no = models.CharField(max_length=24, unique=True, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='trainee_applications',
    )
    full_name = models.CharField(max_length=150)
    email = models.EmailField(blank=True, db_index=True, help_text='Optional, for automated status emails')
    phone_whatsapp = models.CharField('Phone / WhatsApp number', max_length=25)
    age = models.PositiveSmallIntegerField(help_text='Trainee age in years')
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, default=GENDER_FEMALE)
    sub_county_ward = models.CharField(
        'Sub-County & Ward (Kisii)',
        max_length=150,
        help_text='e.g. Kitutu Chache South, Bonchari, Nyaribari Chache, South Mugirango',
    )
    guardian_name_contact = models.CharField(
        'Parent / Guardian / Next of Kin Contact',
        max_length=200,
        help_text='Name and phone number of contact person',
    )
    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='applications')
    cohort = models.ForeignKey(
        Cohort, on_delete=models.SET_NULL, null=True, blank=True, related_name='applications',
    )
    education_background = models.TextField(
        help_text='Highest education level achieved, prior school, or training certificate',
    )
    motivation_statement = models.TextField(
        help_text='Why do you want to join this track and what will you do with this training?',
    )
    has_computer_access = models.BooleanField(
        'Do you have personal or household access to a computer?', default=False,
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    admin_feedback = models.TextField(
        blank=True, help_text='Internal notes or feedback sent to applicant',
    )
    invitation_token = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    invitation_sent_at = models.DateTimeField(null=True, blank=True)
    invitation_expires_at = models.DateTimeField(null=True, blank=True)
    invitation_used_at = models.DateTimeField(null=True, blank=True)
    invitation_email_status = models.CharField(
        max_length=20,
        default='pending',
        help_text='pending, sent, failed, existing_user, or accepted',
    )
    invitation_last_error = models.TextField(blank=True)
    needs_review = models.BooleanField(default=False, db_index=True)
    review_reason = models.CharField(max_length=255, blank=True)
    reclassified_to = models.CharField(max_length=40, blank=True)
    status_timeline = models.JSONField(default=list, blank=True)
    internal_notes_log = models.JSONField(default=list, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_trainees',
    )
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_trainee_applications',
    )

    class Meta:
        ordering = ['-applied_at']
        verbose_name = 'Trainee Application'
        verbose_name_plural = 'Trainee Applications'

    def __str__(self):
        return f'{self.reference_no} — {self.full_name} ({self.program.title})'

    @property
    def application_type_key(self) -> str:
        return 'student'

    @property
    def is_invitation_valid(self) -> bool:
        if not self.invitation_token or self.invitation_used_at is not None:
            return False
        if self.invitation_expires_at and timezone.now() > self.invitation_expires_at:
            return False
        return True

    @property
    def is_invitation_expired(self) -> bool:
        if not self.invitation_token or self.invitation_used_at is not None:
            return False
        return bool(self.invitation_expires_at and timezone.now() > self.invitation_expires_at)

    def issue_invitation_token(self, expiry_days: int = 7) -> str:
        token = secrets.token_urlsafe(32)
        while TraineeApplication.objects.filter(invitation_token=token).exclude(pk=self.pk).exists():
            token = secrets.token_urlsafe(32)
        now = timezone.now()
        self.invitation_token = token
        self.invitation_sent_at = now
        self.invitation_expires_at = now + timedelta(days=expiry_days)
        self.invitation_used_at = None
        self.save(
            update_fields=[
                'invitation_token',
                'invitation_sent_at',
                'invitation_expires_at',
                'invitation_used_at',
            ]
        )
        return token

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

    def save(self, *args, **kwargs):
        if not self.reference_no:
            year = timezone.now().year
            unique_part = uuid.uuid4().hex[:4].upper()
            self.reference_no = f'STU-{year}-{unique_part}'
        super().save(*args, **kwargs)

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
