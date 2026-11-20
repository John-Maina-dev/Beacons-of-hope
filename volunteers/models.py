import secrets
import uuid
from datetime import timedelta
from django.contrib.auth.models import User
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


class VolunteerOpportunity(models.Model):
    CAT_AGRI = 'agriculture'
    CAT_ICT = 'ict'
    CAT_MEDIA = 'web_media'
    CAT_FUND = 'fundraising'
    CAT_COMMUNITY = 'community'

    CATEGORY_CHOICES = [
        (CAT_AGRI, 'Climate-Smart Agriculture & Agroforestry'),
        (CAT_ICT, 'ICT, Coding & Technical Mentorship'),
        (CAT_MEDIA, 'Digital Media, Video & Storytelling'),
        (CAT_FUND, 'Grant Writing & Resource Mobilization'),
        (CAT_COMMUNITY, 'Community Welfare & Youth Empowerment'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, blank=True)
    category = models.CharField(max_length=100, default='ICT, Coding & Technical Mentorship')
    description = models.TextField(help_text='Detailed description of the role and scope of work')
    responsibilities = models.TextField(
        blank=True, help_text='Key responsibilities, one item per line.',
    )
    requirements = models.TextField(
        blank=True, help_text='Requirements or skills desired, one item per line.',
    )
    location = models.CharField(max_length=200, default='Kisii County, Kenya (On-site or Hybrid)')
    time_commitment = models.CharField(max_length=100, default='5-10 hours / week')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'title']
        verbose_name = 'Volunteer Opportunity'
        verbose_name_plural = 'Volunteer Opportunities'

    def __str__(self):
        return f'{self.title} ({self.get_category_display()})'

    def get_category_display(self):
        return dict(self.CATEGORY_CHOICES).get(self.category, self.category)

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.title) or 'volunteer-role'
            candidate = base_slug
            idx = 1
            while VolunteerOpportunity.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base_slug}-{idx}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    @staticmethod
    def _split_lines(text):
        if not text:
            return []
        return [l.strip() for l in text.splitlines() if l.strip()]

    @property
    def responsibilities_list(self):
        return self._split_lines(self.responsibilities)

    @property
    def requirements_list(self):
        return self._split_lines(self.requirements)


class VolunteerApplication(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_UNDER_REVIEW = 'under_review'
    STATUS_MORE_INFO = 'more_info'
    STATUS_WAITLISTED = 'waitlisted'
    STATUS_APPROVED = 'approved'
    STATUS_DECLINED = 'declined'
    STATUS_WITHDRAWN = 'withdrawn'

    STATUS_CHOICES = [
        (STATUS_PENDING, 'Submitted / Pending Review'),
        (STATUS_UNDER_REVIEW, 'Under Review'),
        (STATUS_MORE_INFO, 'More Info Requested'),
        (STATUS_WAITLISTED, 'Waitlisted'),
        (STATUS_APPROVED, 'Approved / Onboarded'),
        (STATUS_DECLINED, 'Declined'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]

    TYPE_LOCAL = 'local'
    TYPE_INTERNATIONAL = 'international'
    TYPE_INTERN = 'intern'
    TYPE_MENTOR = 'mentor'

    APPLICANT_TYPE_CHOICES = [
        (TYPE_LOCAL, 'Local Volunteer (Kisii / Kenya)'),
        (TYPE_INTERNATIONAL, 'International Volunteer / Fellow'),
        (TYPE_INTERN, 'University / College Intern'),
        (TYPE_MENTOR, 'Industry / Technical Mentor'),
    ]

    ROLE_VOLUNTEER = 'volunteer'
    ROLE_MENTOR = 'mentor'
    ROLE_INTERN = 'intern'
    APPLICATION_ROLE_CHOICES = [
        (ROLE_VOLUNTEER, 'Volunteer'),
        (ROLE_MENTOR, 'Mentor'),
        (ROLE_INTERN, 'Intern'),
    ]

    reference_no = models.CharField(max_length=24, unique=True, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='volunteer_applications',
    )
    application_role = models.CharField(
        max_length=20,
        choices=APPLICATION_ROLE_CHOICES,
        default=ROLE_VOLUNTEER,
        db_index=True,
        help_text='Whether this application is for a Volunteer or a Mentor role.',
    )
    opportunity = models.ForeignKey(
        VolunteerOpportunity,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='applications',
    )
    full_name = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=30)
    country_of_origin = models.CharField(max_length=100, default='Kenya')
    applicant_type = models.CharField(
        max_length=20, choices=APPLICANT_TYPE_CHOICES, default=TYPE_LOCAL,
    )
    area_of_interest = models.CharField(
        max_length=100, default='ICT, Coding & Technical Mentorship',
    )
    skills_summary = models.TextField(
        help_text='Summary of experience, technical skills, and past volunteer or professional work',
    )
    available_start_date = models.DateField()
    available_end_date = models.DateField()
    needs_accommodation = models.BooleanField(
        'Requires assistance with local Kisii accommodation arrangements', default=False,
    )
    cv_file = models.FileField(upload_to='volunteer_cvs/', null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    admin_notes = models.TextField(blank=True, help_text='Internal notes by volunteer coordinator')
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
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_volunteers',
    )
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_volunteer_applications',
    )

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Volunteer Application'
        verbose_name_plural = 'Volunteer Applications'

    def __str__(self):
        return f'{self.reference_no} — {self.full_name} ({self.get_applicant_type_display()})'

    def get_area_of_interest_display(self):
        return dict(VolunteerOpportunity.CATEGORY_CHOICES).get(self.area_of_interest, self.area_of_interest)

    @property
    def is_mentor_application(self) -> bool:
        if self.application_role == self.ROLE_MENTOR or self.applicant_type == self.TYPE_MENTOR:
            return True
        return False

    @property
    def is_intern_application(self) -> bool:
        if self.application_role == self.ROLE_INTERN or self.applicant_type == self.TYPE_INTERN:
            return True
        return False

    @property
    def application_type_key(self) -> str:
        if self.is_mentor_application:
            return 'mentor'
        if self.is_intern_application:
            return 'intern'
        return 'volunteer'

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
        """Generate a unique single-use invitation token valid for expiry_days."""
        token = secrets.token_urlsafe(32)
        while VolunteerApplication.objects.filter(invitation_token=token).exclude(pk=self.pk).exists():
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
        if self.applicant_type == self.TYPE_MENTOR and self.application_role != self.ROLE_MENTOR:
            self.application_role = self.ROLE_MENTOR
        elif self.applicant_type == self.TYPE_INTERN and self.application_role == self.ROLE_VOLUNTEER:
            self.application_role = self.ROLE_INTERN
        if not self.reference_no:
            if self.application_role == self.ROLE_MENTOR:
                prefix = 'MNT'
            elif self.application_role == self.ROLE_INTERN:
                prefix = 'INT'
            else:
                prefix = 'VOL'
            year = timezone.now().year
            unique_part = uuid.uuid4().hex[:4].upper()
            self.reference_no = f'{prefix}-{year}-{unique_part}'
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
