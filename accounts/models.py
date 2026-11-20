from django.contrib.auth.models import Group, User
from django.db import models
from django.utils import timezone


class Profile(models.Model):
    ROLE_USER = 'user'
    ROLE_ADMIN = 'admin'
    ROLE_SUPER_ADMIN = 'super_admin'
    ROLE_CHOICES = [
        (ROLE_USER, 'User'),
        (ROLE_ADMIN, 'Admin'),
        (ROLE_SUPER_ADMIN, 'Super Admin'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_SUSPENDED = 'suspended'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_SUSPENDED, 'Suspended'),
    ]

    TYPE_UNASSIGNED = ''
    TYPE_SUPPORTER = 'supporter'
    TYPE_STUDENT = 'student'
    TYPE_VOLUNTEER = 'volunteer'
    TYPE_MENTOR = 'mentor'
    TYPE_INTERN = 'intern'
    TYPE_DONOR = 'donor'
    TYPE_PARTNER = 'partner'
    USER_TYPE_CHOICES = [
        (TYPE_UNASSIGNED, 'Unassigned (Needs Classification)'),
        (TYPE_SUPPORTER, 'User / Supporter'),
        (TYPE_STUDENT, 'Student / Trainee'),
        (TYPE_VOLUNTEER, 'Volunteer'),
        (TYPE_MENTOR, 'Mentor'),
        (TYPE_INTERN, 'Intern'),
        (TYPE_DONOR, 'Donor / Supporter'),
        (TYPE_PARTNER, 'Partner'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_USER, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    email_verified = models.BooleanField(default=False, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    user_type = models.CharField(
        max_length=20,
        choices=USER_TYPE_CHOICES,
        default=TYPE_SUPPORTER,
        blank=True,
        db_index=True,
        help_text='Primary community placement type (User / Supporter, Student/Trainee, Volunteer, Mentor, Intern, Donor/Supporter, Partner).',
    )
    is_student = models.BooleanField(default=False, db_index=True)
    is_volunteer = models.BooleanField(default=False, db_index=True)
    is_mentor = models.BooleanField(default=False, db_index=True)
    is_intern = models.BooleanField(default=False, db_index=True)
    is_donor = models.BooleanField(default=False, db_index=True)
    is_partner = models.BooleanField(default=False, db_index=True)
    placement_history = models.JSONField(default=list, blank=True)
    placed_at = models.DateTimeField(null=True, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    interest = models.CharField(max_length=60, blank=True)
    photo = models.ImageField(upload_to='avatars/', blank=True, null=True)
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_profiles',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    last_reset_sent_at = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_user_profiles',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['is_deleted', 'status']),
            models.Index(fields=['is_deleted', 'email_verified']),
            models.Index(fields=['is_deleted', 'role']),
        ]

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()} - {self.get_status_display()})"

    @property
    def is_approved(self):
        return self.status == self.STATUS_APPROVED

    @property
    def is_admin_role(self):
        return (
            self.role in (self.ROLE_ADMIN, self.ROLE_SUPER_ADMIN)
            or self.user.is_staff
            or self.user.is_superuser
        )

    @property
    def placement_badge_label(self) -> str:
        if self.role == self.ROLE_SUPER_ADMIN or self.user.is_superuser:
            return 'Super Admin'
        if self.role == self.ROLE_ADMIN or self.user.is_staff:
            if self.user_type:
                return f'Admin ({self.get_user_type_display()})'
            return 'Admin'
        if self.is_volunteer and self.is_mentor:
            return 'Volunteer & Mentor'
        if self.user_type:
            return self.get_user_type_display()
        return 'Unassigned'

    def soft_delete(self, actor=None):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by = actor
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by', 'updated_at'])

    def restore(self):
        self.is_deleted = False
        self.deleted_at = None
        self.deleted_by = None
        self.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by', 'updated_at'])

    def sync_role_and_groups(self, save_user=True):
        """Synchronize Django user flags and Groups with the profile's role."""
        group_names = {
            self.ROLE_USER: 'User',
            self.ROLE_ADMIN: 'Admin',
            self.ROLE_SUPER_ADMIN: 'Super Admin',
        }
        target_group_name = group_names.get(self.role, 'User')
        target_group, _ = Group.objects.get_or_create(name=target_group_name)

        # Ensure all role groups exist and assign only the matching role group
        all_role_groups = list(Group.objects.filter(name__in=group_names.values()))
        if all_role_groups:
            self.user.groups.remove(*all_role_groups)
        self.user.groups.add(target_group)

        if save_user:
            update_fields = []
            if self.role == self.ROLE_SUPER_ADMIN:
                if not self.user.is_staff or not self.user.is_superuser:
                    self.user.is_staff = True
                    self.user.is_superuser = True
                    update_fields.extend(['is_staff', 'is_superuser'])
            elif self.role == self.ROLE_ADMIN:
                if not self.user.is_staff or self.user.is_superuser:
                    self.user.is_staff = True
                    self.user.is_superuser = False
                    update_fields.extend(['is_staff', 'is_superuser'])
            else:
                if self.user.is_staff or self.user.is_superuser:
                    self.user.is_staff = False
                    self.user.is_superuser = False
                    update_fields.extend(['is_staff', 'is_superuser'])

            if update_fields:
                self.user.save(update_fields=update_fields)

    def mark_approved(self, actor=None, request=None):
        now = timezone.now()
        self.status = self.STATUS_APPROVED
        self.approved_by = actor
        self.approved_at = now
        self.rejection_reason = ''
        if not self.email_verified:
            self.email_verified = True
            self.email_verified_at = now
        self._skip_status_emails = True
        self.save()

        # Central smart placement: assigns group, creates/links list records, and sends welcome notification & email
        try:
            from .services import place_user
            place_user(self.user, actor=actor, send_notifications=True, request=request)
        except Exception:
            # Fallback notification if placement service encounters an unexpected issue
            try:
                from notifications.models import Notification
                Notification.create_for_user(
                    user=self.user,
                    title="Account Approved!",
                    message="Your account has been verified by our team. Welcome to the Beacons of Hope member portal!",
                    link_url="/accounts/portal/",
                    notification_type=Notification.TYPE_SUCCESS,
                )
            except Exception:
                pass
            try:
                from mailer.services import send_templated_email
                if self.user.email:
                    send_templated_email(
                        template_key='approved',
                        recipient=self.user.email,
                        context={
                            'name': self.user.first_name or self.user.username,
                            'portal_url': '/accounts/portal/',
                        },
                    )
            except Exception:
                pass

    def mark_rejected(self, reason='', actor=None):
        self.status = self.STATUS_REJECTED
        self.rejection_reason = reason
        self._skip_status_emails = True
        self.save()

        try:
            from .services import handle_user_deactivation
            handle_user_deactivation(self.user, new_status=self.STATUS_REJECTED, reason=reason, actor=actor)
        except Exception:
            pass

        try:
            from notifications.models import Notification
            Notification.create_for_user(
                user=self.user,
                title="Registration Update",
                message=f"Application status: Rejected. Reason: {reason or 'Did not meet requirements'}.",
                link_url="/contact/",
                notification_type=Notification.TYPE_WARNING,
            )
        except Exception:
            pass

        try:
            from mailer.services import send_templated_email
            if self.user.email:
                send_templated_email(
                    template_key='rejected',
                    recipient=self.user.email,
                    context={
                        'name': self.user.first_name or self.user.username,
                        'rejection_reason': reason or 'Verification criteria not met',
                    },
                )
        except Exception:
            pass

    def mark_suspended(self, actor=None):
        self.status = self.STATUS_SUSPENDED
        self.save()

        try:
            from .services import handle_user_deactivation
            handle_user_deactivation(self.user, new_status=self.STATUS_SUSPENDED, actor=actor)
        except Exception:
            pass

        try:
            from notifications.models import Notification
            Notification.create_for_user(
                user=self.user,
                title="Account Suspended",
                message="Your account has been suspended by an administrator. Please contact support.",
                link_url="/contact/",
                notification_type=Notification.TYPE_URGENT,
            )
        except Exception:
            pass


class RolePermission(models.Model):
    """
    Dashboard Role Permissions Matrix configurable by the Super Admin.
    Non-superusers receive only the create/edit/delete permissions granted to their role.
    Super Admins (`user.is_superuser`) always have full permissions across all modules.
    """

    role = models.CharField(
        max_length=20,
        unique=True,
        choices=Profile.ROLE_CHOICES,
        default=Profile.ROLE_ADMIN,
    )
    can_create = models.BooleanField(default=True, help_text='Allow creating new records')
    can_edit = models.BooleanField(default=False, help_text='Allow editing existing records')
    can_delete = models.BooleanField(default=False, help_text='Allow deleting or archiving records')
    can_manage_content = models.BooleanField(default=True, help_text='Allow managing stories, pages, news & gallery')
    can_manage_people = models.BooleanField(default=False, help_text='Allow editing/deleting volunteers & trainees')
    can_manage_donations = models.BooleanField(default=False, help_text='Allow editing/archiving donations')
    can_manage_partnerships = models.BooleanField(
        default=False,
        help_text='Allow editing/deleting institutional partnerships & equipment proposals',
    )
    can_manage_categories = models.BooleanField(
        default=True,
        help_text='Allow adding, editing, merging, and deleting Categories & Types',
    )
    can_manage_roles = models.BooleanField(
        default=False,
        help_text='Allow changing user roles and permissions (when explicitly granted by Super Admin)',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['role']
        verbose_name = 'Role Permission Matrix'
        verbose_name_plural = 'Role Permissions Matrix'

    def __str__(self):
        return f'Permissions for {self.get_role_display()}'

    @staticmethod
    def _cache_key(role_code: str) -> str:
        return f'bohn:role_perm:{role_code}'

    @classmethod
    def invalidate_role_cache(cls, role_code: str):
        try:
            from django.core.cache import cache
            cache.delete(cls._cache_key(role_code))
        except Exception:
            pass

    def save(self, *args, **kwargs):
        from django.db import transaction
        super().save(*args, **kwargs)
        role_code = self.role
        self.invalidate_role_cache(role_code)
        transaction.on_commit(lambda: self.invalidate_role_cache(role_code))

    def delete(self, *args, **kwargs):
        from django.db import transaction
        role_code = self.role
        res = super().delete(*args, **kwargs)
        self.invalidate_role_cache(role_code)
        transaction.on_commit(lambda: self.invalidate_role_cache(role_code))
        return res

    @classmethod
    def get_for_role(cls, role_code: str):
        from django.db import connection
        use_cache = not connection.in_atomic_block
        if use_cache:
            try:
                from django.core.cache import cache
                cached = cache.get(cls._cache_key(role_code))
                if cached is not None and isinstance(cached, cls):
                    return cached
            except Exception:
                pass
        defaults = {
            Profile.ROLE_SUPER_ADMIN: {
                'can_create': True,
                'can_edit': True,
                'can_delete': True,
                'can_manage_content': True,
                'can_manage_people': True,
                'can_manage_donations': True,
                'can_manage_partnerships': True,
                'can_manage_categories': True,
                'can_manage_roles': True,
            },
            Profile.ROLE_ADMIN: {
                'can_create': True,
                'can_edit': False,
                'can_delete': False,
                'can_manage_content': True,
                'can_manage_people': False,
                'can_manage_donations': False,
                'can_manage_partnerships': False,
                'can_manage_categories': True,
                'can_manage_roles': False,
            },
            Profile.ROLE_USER: {
                'can_create': False,
                'can_edit': False,
                'can_delete': False,
                'can_manage_content': False,
                'can_manage_people': False,
                'can_manage_donations': False,
                'can_manage_partnerships': False,
                'can_manage_categories': False,
                'can_manage_roles': False,
            },
        }
        obj, _ = cls.objects.get_or_create(
            role=role_code,
            defaults=defaults.get(role_code, defaults[Profile.ROLE_USER]),
        )
        if use_cache:
            try:
                from django.core.cache import cache
                cache.set(cls._cache_key(role_code), obj, 300)
            except Exception:
                pass
        return obj

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        RolePermission._version = getattr(RolePermission, '_version', 0) + 1


def is_superuser_or_superadmin(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, 'profile', None)
    return bool(profile and profile.role == Profile.ROLE_SUPER_ADMIN)


def _get_cached_role_perms(user, role_code: str):
    ver = getattr(RolePermission, '_version', 0)
    cache_dict = getattr(user, '_role_perms_cache', None)
    if not isinstance(cache_dict, dict) or cache_dict.get('_ver') != ver:
        cache_dict = {'_ver': ver}
        try:
            user._role_perms_cache = cache_dict
        except Exception:
            pass
    if role_code not in cache_dict:
        cache_dict[role_code] = RolePermission.get_for_role(role_code)
    return cache_dict[role_code]


def user_can_edit(user, scope: str = 'general') -> bool:
    """Return True if user is Super Admin or their role has edit permission for the given scope."""
    if is_superuser_or_superadmin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'profile', None)
    role_code = profile.role if profile else (Profile.ROLE_ADMIN if user.is_staff else Profile.ROLE_USER)
    perms = _get_cached_role_perms(user, role_code)
    if not perms.can_edit:
        return False
    if scope == 'people':
        return perms.can_manage_people
    if scope == 'donations':
        return perms.can_manage_donations
    if scope == 'partnerships':
        return perms.can_manage_partnerships
    if scope == 'content':
        return perms.can_manage_content
    return True


def user_can_delete(user, scope: str = 'general') -> bool:
    """Return True if user is Super Admin or their role has delete permission for the given scope."""
    if is_superuser_or_superadmin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'profile', None)
    role_code = profile.role if profile else (Profile.ROLE_ADMIN if user.is_staff else Profile.ROLE_USER)
    perms = _get_cached_role_perms(user, role_code)
    if not perms.can_delete:
        return False
    if scope == 'people':
        return perms.can_manage_people
    if scope == 'donations':
        return perms.can_manage_donations
    if scope == 'partnerships':
        return perms.can_manage_partnerships
    if scope == 'content':
        return perms.can_manage_content
    return True


def user_can_manage_roles(user) -> bool:
    """Return True if user is Super Admin or explicitly granted `can_manage_roles`."""
    if is_superuser_or_superadmin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'profile', None)
    role_code = profile.role if profile else (Profile.ROLE_ADMIN if user.is_staff else Profile.ROLE_USER)
    perms = _get_cached_role_perms(user, role_code)
    return bool(getattr(perms, 'can_manage_roles', False))


def user_can_manage_categories(user) -> bool:
    """Return True if user is Super Admin or has `can_manage_categories` granted."""
    if is_superuser_or_superadmin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    profile = getattr(user, 'profile', None)
    if not (user.is_staff or (profile and profile.role == Profile.ROLE_ADMIN)):
        return False
    role_code = profile.role if profile else Profile.ROLE_ADMIN
    perms = _get_cached_role_perms(user, role_code)
    return bool(getattr(perms, 'can_manage_categories', False))


def is_last_superuser(target_user) -> bool:
    """Return True if target_user is the only active superuser in the system."""
    if not target_user:
        return False
    is_target_super = target_user.is_superuser or (
        hasattr(target_user, 'profile') and target_user.profile.role == Profile.ROLE_SUPER_ADMIN
    )
    if not is_target_super:
        return False
    other_superusers = (
        User.objects.filter(is_active=True)
        .filter(models.Q(is_superuser=True) | models.Q(profile__role=Profile.ROLE_SUPER_ADMIN))
        .exclude(pk=target_user.pk)
        .exists()
    )
    return not other_superusers


def get_user_allowed_audiences(user) -> list[str]:
    """
    Determine which Member Portal audience segments the authenticated user is allowed to view.
    Server-side enforcement ensures users see only announcements, events, and resources
    targeted to 'all' or their verified roles/activity tracks.
    """
    if not user or not user.is_authenticated:
        return []
    profile = getattr(user, 'profile', None)
    if user.is_superuser or user.is_staff or (profile and profile.is_admin_role):
        return ['all', 'volunteers', 'trainees', 'donors', 'partners', 'admins']

    allowed = {'all'}
    if profile:
        if profile.is_volunteer or profile.is_mentor or profile.user_type in (Profile.TYPE_VOLUNTEER, Profile.TYPE_MENTOR):
            allowed.add('volunteers')
        if profile.is_student or profile.user_type == Profile.TYPE_STUDENT:
            allowed.add('trainees')
        if profile.is_donor or profile.user_type == Profile.TYPE_DONOR:
            allowed.add('donors')
        if profile.is_partner or profile.user_type == Profile.TYPE_PARTNER:
            allowed.add('partners')
    interest_str = ((profile.interest if profile else '') or '').lower()
    role_str = ((profile.role if profile else '') or '').lower()
    combined = f'{interest_str} {role_str}'

    if any(k in combined for k in ('volunteer', 'mentor')):
        allowed.add('volunteers')
    if any(k in combined for k in ('trainee', 'student', 'learner', 'cohort', 'admission')):
        allowed.add('trainees')
    if any(k in combined for k in ('donor', 'supporter', 'sponsor', 'giver', 'philanthrop')):
        allowed.add('donors')
    if any(k in combined for k in ('partner', 'institution', 'organization', 'ngo')):
        allowed.add('partners')

    email = (user.email or '').strip()
    try:
        from donations.models import Donation
        if Donation.objects.filter(
            models.Q(user=user) | (models.Q(donor_email__iexact=email) if email else models.Q(pk__in=[])),
            is_deleted=False,
        ).exists():
            allowed.add('donors')
    except Exception:
        pass

    if email:
        try:
            from volunteers.models import VolunteerApplication
            if VolunteerApplication.objects.filter(email__iexact=email, is_deleted=False).exists():
                allowed.add('volunteers')
        except Exception:
            pass
        try:
            from admissions.models import TraineeApplication
            if TraineeApplication.objects.filter(email__iexact=email, is_deleted=False).exists():
                allowed.add('trainees')
        except Exception:
            pass
        try:
            from partnerships.models import PartnershipProposal
            if PartnershipProposal.objects.filter(email__iexact=email, is_deleted=False).exists():
                allowed.add('partners')
        except Exception:
            pass

    return list(allowed)


def user_matches_audience(user, audience_code: str) -> bool:
    """Return True if the user is permitted to access content targeted to audience_code."""
    if not user or not user.is_authenticated:
        return False
    return (audience_code or 'all') in get_user_allowed_audiences(user)


class MemberAnnouncement(models.Model):
    """
    Organisation-to-member announcements managed from the Admin Command Center.
    Supports plain-English rich text, attachments, importance levels, audience targeting,
    publish/expiry scheduling, pinning, and per-user read tracking.
    """

    IMPORTANCE_NORMAL = 'normal'
    IMPORTANCE_IMPORTANT = 'important'
    IMPORTANCE_URGENT = 'urgent'
    IMPORTANCE_CHOICES = [
        (IMPORTANCE_NORMAL, 'Normal'),
        (IMPORTANCE_IMPORTANT, 'Important'),
        (IMPORTANCE_URGENT, 'Urgent'),
    ]

    AUDIENCE_ALL = 'all'
    AUDIENCE_VOLUNTEERS = 'volunteers'
    AUDIENCE_TRAINEES = 'trainees'
    AUDIENCE_DONORS = 'donors'
    AUDIENCE_PARTNERS = 'partners'
    AUDIENCE_ADMINS = 'admins'
    AUDIENCE_CHOICES = [
        (AUDIENCE_ALL, 'Everyone (All Approved Members)'),
        (AUDIENCE_VOLUNTEERS, 'Volunteers & Mentors'),
        (AUDIENCE_TRAINEES, 'Students / Trainees'),
        (AUDIENCE_DONORS, 'Donors & Supporters'),
        (AUDIENCE_PARTNERS, 'Partners'),
        (AUDIENCE_ADMINS, 'Admins & Staff Only'),
    ]

    CATEGORY_CHOICES = [
        ('general', 'General Organisation Update'),
        ('programs', 'Programs & Training'),
        ('volunteers', 'Volunteers & Mentorship'),
        ('donors', 'Donor & Impact Update'),
        ('partners', 'Partnerships Bulletin'),
        ('events', 'Events & Deadlines'),
    ]

    title = models.CharField(max_length=220)
    summary = models.CharField(max_length=350, blank=True)
    content = models.TextField(help_text='Plain-English rich text body')
    attachment = models.FileField(upload_to='member_announcements/', blank=True, null=True)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='general')
    importance = models.CharField(max_length=15, choices=IMPORTANCE_CHOICES, default=IMPORTANCE_NORMAL)
    audience = models.CharField(max_length=20, choices=AUDIENCE_CHOICES, default=AUDIENCE_ALL, db_index=True)
    publish_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_pinned = models.BooleanField(default=False)
    is_published = models.BooleanField(default=True)
    send_email_copy = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_member_announcements',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_pinned', '-publish_at', '-created_at']
        verbose_name = 'Member Announcement'
        verbose_name_plural = 'Member Announcements'

    def __str__(self):
        return f'{self.title} ({self.get_importance_display()} — {self.get_audience_display()})'

    @classmethod
    def visible_for_user_queryset(cls, user):
        now = timezone.now()
        audiences = get_user_allowed_audiences(user)
        return (
            cls.objects.filter(
                is_published=True,
                publish_at__lte=now,
                audience__in=audiences,
            )
            .filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))
            .order_by('-is_pinned', '-publish_at', '-created_at')
        )

    def is_visible_to_user(self, user) -> bool:
        if not user or not user.is_authenticated:
            return False
        profile = getattr(user, 'profile', None)
        if user.is_superuser or user.is_staff or (profile and profile.is_admin_role):
            return True
        now = timezone.now()
        if not self.is_published or self.publish_at > now:
            return False
        if self.expires_at and self.expires_at <= now:
            return False
        return user_matches_audience(user, self.audience)


class MemberAnnouncementRead(models.Model):
    """Tracks which approved members have read an announcement and when."""

    announcement = models.ForeignKey(MemberAnnouncement, on_delete=models.CASCADE, related_name='reads')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='announcement_reads')
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('announcement', 'user')]
        ordering = ['-read_at']

    def __str__(self):
        return f'{self.user.username} read "{self.announcement.title}"'


class MemberEvent(models.Model):
    """Member Portal sessions, trainings, volunteer opportunities, and deadlines with RSVP."""

    CATEGORY_CHOICES = [
        ('session', 'Upcoming Session'),
        ('training', 'Training & Workshop'),
        ('volunteer', 'Volunteer Opportunity'),
        ('deadline', 'Application / Program Deadline'),
        ('community', 'Community Gathering'),
    ]

    title = models.CharField(max_length=220)
    description = models.TextField()
    category = models.CharField(max_length=25, choices=CATEGORY_CHOICES, default='session')
    event_date = models.DateTimeField()
    end_date = models.DateTimeField(null=True, blank=True)
    registration_deadline = models.DateField(null=True, blank=True)
    location = models.CharField(max_length=200, default='Kisii Training Center / Online')
    audience = models.CharField(
        max_length=20,
        choices=MemberAnnouncement.AUDIENCE_CHOICES,
        default=MemberAnnouncement.AUDIENCE_ALL,
    )
    program = models.ForeignKey(
        'programs.Program',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='member_events',
    )
    allow_rsvp = models.BooleanField(default=True)
    max_attendees = models.PositiveIntegerField(default=0, help_text='0 for unlimited seats')
    is_published = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_member_events',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['event_date', 'title']
        verbose_name = 'Member Event'
        verbose_name_plural = 'Member Events'

    def __str__(self):
        return f'{self.title} ({self.event_date:%Y-%m-%d})'

    @classmethod
    def visible_for_user_queryset(cls, user):
        audiences = get_user_allowed_audiences(user)
        return cls.objects.filter(is_published=True, audience__in=audiences).order_by('event_date')


class MemberEventRegistration(models.Model):
    """Member RSVP / Register Interest for a MemberEvent."""

    STATUS_ATTENDING = 'attending'
    STATUS_INTERESTED = 'interested'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_ATTENDING, 'Registered / Attending'),
        (STATUS_INTERESTED, 'Interested'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    event = models.ForeignKey(MemberEvent, on_delete=models.CASCADE, related_name='registrations')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='event_registrations')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ATTENDING)
    notes = models.CharField(max_length=255, blank=True)
    attended = models.BooleanField(default=False)
    certificate_issued = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('event', 'user')]
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user.username} — {self.event.title} ({self.status})'


class MemberResource(models.Model):
    """Members-only downloadable documents, policies, guides, and forms controlled by audience."""

    CATEGORY_CHOICES = [
        ('annual_report', 'Annual Reports & Financials'),
        ('policy', 'Policies & Safeguarding'),
        ('guide', 'Member Guides & Handbooks'),
        ('form', 'Forms & Templates'),
        ('training', 'Training & Course Materials'),
    ]

    title = models.CharField(max_length=220)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='guide')
    file = models.FileField(upload_to='member_resources/')
    audience = models.CharField(
        max_length=20,
        choices=MemberAnnouncement.AUDIENCE_CHOICES,
        default=MemberAnnouncement.AUDIENCE_ALL,
    )
    is_published = models.BooleanField(default=True)
    downloads_count = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_member_resources',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', 'title']
        verbose_name = 'Member Resource'
        verbose_name_plural = 'Member Resources'

    def __str__(self):
        return f'{self.title} ({self.get_category_display()})'

    @classmethod
    def visible_for_user_queryset(cls, user):
        audiences = get_user_allowed_audiences(user)
        return cls.objects.filter(is_published=True, audience__in=audiences).order_by('-created_at', 'title')

    def is_visible_to_user(self, user) -> bool:
        if not user or not user.is_authenticated:
            return False
        profile = getattr(user, 'profile', None)
        if user.is_superuser or user.is_staff or (profile and profile.is_admin_role):
            return True
        return bool(self.is_published and user_matches_audience(user, self.audience))
