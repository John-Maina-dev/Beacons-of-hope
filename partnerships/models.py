import secrets
import uuid
from datetime import timedelta
from django.contrib.auth.models import User
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify


class PartnerOrganization(models.Model):
    TIER_ANCHOR = 'anchor'
    TIER_TECH = 'technology'
    TIER_ACADEMIC = 'academic'
    TIER_COMMUNITY = 'community'

    TIER_CHOICES = [
        (TIER_ANCHOR, 'Anchor Strategic Partner'),
        (TIER_TECH, 'Technology & Hardware Partner'),
        (TIER_ACADEMIC, 'Academic & Research Partner'),
        (TIER_COMMUNITY, 'County & Grassroots Cooperative'),
    ]

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, blank=True)
    tier = models.CharField(max_length=100, default=TIER_TECH)
    logo = models.ImageField(upload_to='partners/', blank=True, null=True)
    website_url = models.URLField(blank=True)
    description = models.TextField(help_text='Scope of collaboration and shared impact in Kisii')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'Partner Organization'
        verbose_name_plural = 'Partner Organizations'

    def __str__(self):
        return f'{self.name} ({self.get_tier_display()})'

    def get_tier_display(self):
        return dict(self.TIER_CHOICES).get(self.tier, self.tier)

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or 'partner'
            candidate = base_slug
            idx = 1
            while PartnerOrganization.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base_slug}-{idx}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)


class PartnershipProposal(models.Model):
    ORG_SCHOOL = 'school'
    ORG_NGO = 'ngo'
    ORG_GOV = 'government'
    ORG_CORP = 'corporate'
    ORG_INDIVIDUAL = 'individual'

    ORG_TYPE_CHOICES = [
        (ORG_SCHOOL, 'School / University / TVET College'),
        (ORG_NGO, 'NGO / Foundation / Development Agency'),
        (ORG_GOV, 'County / National Government Agency'),
        (ORG_CORP, 'Private Sector / Technology Company'),
        (ORG_INDIVIDUAL, 'Individual Philanthropist / Social Investor'),
    ]

    SUPPORT_SPONSOR = 'sponsor_project'
    SUPPORT_EQUIPMENT = 'equipment'
    SUPPORT_COLLAB = 'collaboration'
    SUPPORT_GRANT = 'grant'

    SUPPORT_TYPE_CHOICES = [
        (SUPPORT_SPONSOR, 'Sponsor a Youth / Agriculture Cohort'),
        (SUPPORT_EQUIPMENT, 'Donate Hardware (Laptops, Solar, Drip Kits)'),
        (SUPPORT_COLLAB, 'Strategic Curriculum & Research Collaboration'),
        (SUPPORT_GRANT, 'Institutional Seed Grant / Project Funding'),
    ]

    STATUS_NEW = 'new'
    STATUS_REVIEW = 'under_review'
    STATUS_MORE_INFO = 'more_info'
    STATUS_WAITLISTED = 'waitlisted'
    STATUS_ACCEPTED = 'accepted'
    STATUS_ONBOARDED = 'partner_onboarded'
    STATUS_DECLINED = 'declined'
    STATUS_COMPLETED = 'completed'
    STATUS_WITHDRAWN = 'withdrawn'

    STATUS_CHOICES = [
        (STATUS_NEW, 'Submitted / New'),
        (STATUS_REVIEW, 'In Review'),
        (STATUS_MORE_INFO, 'More Info Requested'),
        (STATUS_WAITLISTED, 'Waitlisted'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_ONBOARDED, 'Partner Onboarded'),
        (STATUS_DECLINED, 'Declined'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]

    CATEGORY_PARTNER = 'partner'
    CATEGORY_EQUIPMENT = 'equipment'
    CATEGORY_SPONSOR = 'sponsor'

    PROPOSAL_CATEGORY_CHOICES = [
        (CATEGORY_PARTNER, 'Partner (Institutional)'),
        (CATEGORY_EQUIPMENT, 'Equipment Proposal'),
        (CATEGORY_SPONSOR, 'Sponsor / Supporter'),
    ]

    reference_no = models.CharField(max_length=24, unique=True, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partnership_proposals',
    )
    partner_organization = models.ForeignKey(
        PartnerOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='source_proposals',
    )
    proposal_category = models.CharField(
        max_length=20,
        choices=PROPOSAL_CATEGORY_CHOICES,
        default=CATEGORY_PARTNER,
        db_index=True,
    )
    organization_name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=30, blank=True)
    website = models.URLField(blank=True)
    org_type = models.CharField(max_length=20, choices=ORG_TYPE_CHOICES, default=ORG_NGO)
    support_type = models.CharField(max_length=100, default='Donate Hardware (Laptops, Solar, Drip Kits)')
    proposal_details = models.TextField(
        help_text='Detailed scope of proposed hardware donation, cohort funding, or strategic partnership',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    admin_notes = models.TextField(blank=True, help_text='Internal notes by partnerships desk')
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
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_proposals',
    )
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='deleted_proposals',
    )

    class Meta:
        ordering = ['-submitted_at']
        verbose_name = 'Partnership Proposal'
        verbose_name_plural = 'Partnership Proposals'

    def __str__(self):
        return f'{self.reference_no} — {self.organization_name} ({self.get_support_type_display()})'

    def get_support_type_display(self):
        return dict(self.SUPPORT_TYPE_CHOICES).get(self.support_type, self.support_type)

    @property
    def application_type_key(self) -> str:
        return self.proposal_category or self.CATEGORY_PARTNER

    @property
    def full_name(self) -> str:
        return self.contact_person or self.organization_name

    @classmethod
    def classify_proposal_category(cls, support_type: str, org_type: str = '', proposal_details: str = '') -> tuple[str, bool, str]:
        """
        Deterministically classify a proposal into equipment, sponsor, or partner.
        Returns (category_key, needs_review, reason).
        """
        st = (support_type or '').strip().lower()
        ot = (org_type or '').strip().lower()
        details = (proposal_details or '').strip().lower()
        combined = f'{st} {details}'

        equipment_keywords = ('equipment', 'hardware', 'laptop', 'computer', 'solar', 'drip', 'kit', 'tool', 'device', 'machinery')
        sponsor_keywords = ('sponsor_project', 'sponsor', 'scholarship', 'stipend', 'fund a cohort', 'seed grant', 'grant', 'financial support')
        partner_keywords = ('collaboration', 'curriculum', 'research', 'academic', 'institutional', 'strategic', 'mou', 'exchange', 'tvet')

        if st == cls.SUPPORT_EQUIPMENT or any(k in st for k in equipment_keywords):
            return cls.CATEGORY_EQUIPMENT, False, ''
        if st in (cls.SUPPORT_SPONSOR, cls.SUPPORT_GRANT) or any(k in st for k in sponsor_keywords):
            if ot == cls.ORG_INDIVIDUAL or 'sponsor' in st or 'cohort' in st:
                return cls.CATEGORY_SPONSOR, False, ''
            return cls.CATEGORY_SPONSOR, False, ''
        if st == cls.SUPPORT_COLLAB or any(k in st for k in partner_keywords):
            return cls.CATEGORY_PARTNER, False, ''

        # Fallback keyword matching on combined text
        eq_hits = sum(1 for k in equipment_keywords if k in combined)
        sp_hits = sum(1 for k in sponsor_keywords if k in combined)
        pt_hits = sum(1 for k in partner_keywords if k in combined)

        if eq_hits > sp_hits and eq_hits >= pt_hits:
            return cls.CATEGORY_EQUIPMENT, False, ''
        if sp_hits > eq_hits and sp_hits >= pt_hits:
            return cls.CATEGORY_SPONSOR, False, ''
        if pt_hits > 0 or ot in (cls.ORG_SCHOOL, cls.ORG_NGO, cls.ORG_GOV, cls.ORG_CORP):
            # If a custom typed support_type didn't match known keywords, flag for optional review if ambiguous
            ambiguous = not any(k in combined for k in equipment_keywords + sponsor_keywords + partner_keywords)
            reason = f'Custom support type "{support_type}" requires coordinator confirmation' if ambiguous else ''
            return cls.CATEGORY_PARTNER, ambiguous, reason

        return cls.CATEGORY_PARTNER, True, f'Ambiguous support type "{support_type}"'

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
        while PartnershipProposal.objects.filter(invitation_token=token).exclude(pk=self.pk).exists():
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
        if not self.proposal_category:
            cat, _, _ = self.classify_proposal_category(self.support_type, self.org_type, self.proposal_details)
            self.proposal_category = cat
        if not self.reference_no:
            prefix_map = {
                self.CATEGORY_EQUIPMENT: 'EQP',
                self.CATEGORY_SPONSOR: 'SPN',
                self.CATEGORY_PARTNER: 'PRT',
            }
            prefix = prefix_map.get(self.proposal_category, 'PRT')
            year = timezone.now().year
            unique_part = uuid.uuid4().hex[:4].upper()
            self.reference_no = f'{prefix}-{year}-{unique_part}'
        super().save(*args, **kwargs)
