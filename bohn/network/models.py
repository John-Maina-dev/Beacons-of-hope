from django.contrib.auth.models import User
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.urls import reverse


class ImpactMetric(models.Model):
    """An outcome-based statistic shown as a counter on the home page."""

    title = models.CharField(max_length=200)
    baseline_value = models.DecimalField(
        max_digits=10, decimal_places=0, default=0,
        help_text='Value before BoHN programmes began (used for the progress bar).',
    )
    current_value = models.DecimalField(max_digits=10, decimal_places=0)
    unit_suffix = models.CharField(
        max_length=10, blank=True,
        help_text='Shown after the number, for example % or +.',
    )
    description = models.TextField(
        help_text='Explain the behaviour or income change behind this number.',
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'title']
        verbose_name = 'impact metric'
        verbose_name_plural = 'impact metrics'

    def __str__(self):
        return f'{self.title} ({self.current_value}{self.unit_suffix})'

    @property
    def progress_percent(self):
        """Progress bar width: percentage values use themselves, others scale to the next round target."""
        value = float(self.current_value)
        if self.unit_suffix.strip() == '%':
            return max(0, min(100, int(value)))
        if value <= 0:
            return 0
        target = 100
        while target < value:
            target *= 2
        return max(5, min(100, int(value / target * 100)))


class Program(models.Model):
    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    summary = models.TextField(max_length=400)
    curriculum_and_pathways = models.TextField(
        help_text='One item per line. Each line is shown as a step in the learning pathway.',
    )
    objectives = models.TextField(help_text='One objective per line.')
    location = models.CharField(max_length=200, default='Kisii County, Kenya')
    outcomes_achieved = models.TextField(help_text='One outcome per line.')
    cover_image = models.ImageField(upload_to='programs/', blank=True, null=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('program_detail', kwargs={'slug': self.slug})

    @staticmethod
    def _lines(text):
        return [line.strip() for line in text.splitlines() if line.strip()]

    @property
    def curriculum_list(self):
        return self._lines(self.curriculum_and_pathways)

    @property
    def objectives_list(self):
        return self._lines(self.objectives)

    @property
    def outcomes_list(self):
        return self._lines(self.outcomes_achieved)


class ImpactStory(models.Model):
    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    beneficiary_name = models.CharField(max_length=120)
    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='stories')
    before_situation = models.TextField()
    after_outcome = models.TextField()
    full_story = models.TextField()
    testimonial_quote = models.TextField()
    before_image = models.ImageField(upload_to='stories/before/', blank=True, null=True)
    after_image = models.ImageField(upload_to='stories/after/', blank=True, null=True)
    video_url = models.URLField(blank=True)
    is_featured = models.BooleanField(default=False)
    published_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-published_date']
        verbose_name = 'impact story'
        verbose_name_plural = 'impact stories'

    def __str__(self):
        return f'{self.title} - {self.beneficiary_name}'

    def get_absolute_url(self):
        return f"{reverse('impact')}#{self.slug}"

    @property
    def embed_url(self):
        """Convert a YouTube or Vimeo watch link into an embeddable URL (empty if unsupported)."""
        url = self.video_url.strip()
        if not url:
            return ''
        if 'youtube.com/watch' in url and 'v=' in url:
            video_id = url.split('v=')[1].split('&')[0]
            return f'https://www.youtube.com/embed/{video_id}'
        if 'youtu.be/' in url:
            video_id = url.split('youtu.be/')[1].split('?')[0]
            return f'https://www.youtube.com/embed/{video_id}'
        if 'vimeo.com/' in url:
            video_id = url.rstrip('/').split('/')[-1]
            return f'https://player.vimeo.com/video/{video_id}'
        return ''


class TeamMember(models.Model):
    LEADERSHIP = 'leadership'
    BOARD = 'board'
    COMMUNITY = 'community'
    MEMBER_TYPES = [
        (LEADERSHIP, 'Leadership / Staff'),
        (BOARD, 'Board / Governance'),
        (COMMUNITY, 'Local Community Leader'),
    ]

    name = models.CharField(max_length=120)
    role = models.CharField(max_length=150)
    member_type = models.CharField(max_length=20, choices=MEMBER_TYPES, default=LEADERSHIP)
    bio = models.TextField()
    photo = models.ImageField(upload_to='team/', blank=True, null=True)
    linkedin_url = models.URLField(blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return f'{self.name} - {self.role}'

    @property
    def initials(self):
        parts = [p for p in self.name.split() if p]
        return ''.join(p[0] for p in parts[:2]).upper()


class TransparencyDocument(models.Model):
    ANNUAL_REPORT = 'annual_report'
    AUDITED = 'audited_financials'
    BUDGET = 'project_budget'
    SAFEGUARDING = 'safeguarding_policy'
    REGISTRATION = 'registration_certificate'
    DOC_TYPES = [
        (ANNUAL_REPORT, 'Annual Report'),
        (AUDITED, 'Audited Financial Statement'),
        (BUDGET, 'Project Budget / Expenditure'),
        (SAFEGUARDING, 'Safeguarding / Anti-Fraud Policy'),
        (REGISTRATION, 'Registration Certificate'),
    ]

    title = models.CharField(max_length=200)
    doc_type = models.CharField(max_length=30, choices=DOC_TYPES)
    file = models.FileField(upload_to='transparency/')
    fiscal_year = models.CharField(max_length=20, help_text='For example 2024 or 2023/24.')
    summary = models.TextField()
    published_date = models.DateField()

    class Meta:
        ordering = ['-published_date', 'title']

    def __str__(self):
        return f'{self.title} ({self.fiscal_year})'


class Donation(models.Model):
    KES, USD, EUR, GBP = 'KES', 'USD', 'EUR', 'GBP'
    CURRENCIES = [(KES, 'KES'), (USD, 'USD'), (EUR, 'EUR'), (GBP, 'GBP')]

    ONE_TIME, MONTHLY = 'one_time', 'monthly'
    FREQUENCIES = [(ONE_TIME, 'One-Time'), (MONTHLY, 'Monthly')]

    MPESA, CARD, PAYPAL, BANK = 'mpesa', 'card', 'paypal', 'bank'
    PAYMENT_METHODS = [
        (MPESA, 'M-Pesa STK Push'),
        (CARD, 'Credit/Debit Card'),
        (PAYPAL, 'PayPal'),
        (BANK, 'Bank Transfer'),
    ]

    PENDING, COMPLETED, FAILED = 'pending', 'completed', 'failed'
    STATUSES = [(PENDING, 'Pending'), (COMPLETED, 'Completed'), (FAILED, 'Failed')]

    donor_name = models.CharField(max_length=150)
    donor_email = models.EmailField()
    donor_country = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, choices=CURRENCIES, default=USD)
    frequency = models.CharField(max_length=10, choices=FREQUENCIES, default=ONE_TIME)
    payment_method = models.CharField(max_length=10, choices=PAYMENT_METHODS, default=MPESA)
    mpesa_phone_number = models.CharField(max_length=20, blank=True)
    transaction_reference = models.CharField(max_length=40, unique=True, editable=False)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING)
    dedicated_project = models.ForeignKey(
        Program, on_delete=models.SET_NULL, null=True, blank=True, related_name='donations',
    )
    receipt_issued = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.transaction_reference} - {self.donor_name} ({self.currency} {self.amount})'

    def get_receipt_url(self):
        return reverse('donation_receipt', kwargs={'ref': self.transaction_reference})


class TraineeApplication(models.Model):
    PENDING, ACCEPTED, WAITLISTED = 'pending', 'accepted', 'waitlisted'
    STATUSES = [(PENDING, 'Pending'), (ACCEPTED, 'Accepted'), (WAITLISTED, 'Waitlisted')]

    GENDERS = [('female', 'Female'), ('male', 'Male'), ('other', 'Prefer not to say')]

    full_name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    phone_whatsapp = models.CharField('Phone / WhatsApp number', max_length=20)
    age = models.PositiveSmallIntegerField()
    gender = models.CharField(max_length=10, choices=GENDERS)
    sub_county_ward = models.CharField('Sub-county / Ward (Kisii)', max_length=150)
    guardian_name_contact = models.CharField('Parent / guardian name and contact', max_length=200)
    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name='applications')
    education_background = models.TextField()
    motivation_statement = models.TextField()
    status = models.CharField(max_length=12, choices=STATUSES, default=PENDING)
    applied_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-applied_at']
        verbose_name = 'trainee application'
        verbose_name_plural = 'trainee applications'

    def __str__(self):
        return f'{self.full_name} - {self.program} ({self.get_status_display()})'


class VolunteerApplication(models.Model):
    LOCAL, INTERNATIONAL, INTERN = 'local', 'international', 'intern'
    APPLICANT_TYPES = [
        (LOCAL, 'Local Volunteer'),
        (INTERNATIONAL, 'International Volunteer/Tourist'),
        (INTERN, 'University Intern'),
    ]
    INTERESTS = [
        ('agriculture', 'Smart Agriculture'),
        ('ict', 'ICT & Digital Skills'),
        ('web_media', 'Web Design & Media'),
        ('fundraising', 'Fundraising & Grants'),
    ]

    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=25)
    country_of_origin = models.CharField(max_length=100)
    applicant_type = models.CharField(max_length=15, choices=APPLICANT_TYPES)
    area_of_interest = models.CharField(max_length=15, choices=INTERESTS)
    skills_summary = models.TextField()
    available_start_date = models.DateField()
    available_end_date = models.DateField()
    needs_accommodation = models.BooleanField(default=False)
    cv_file = models.FileField(upload_to='volunteer_cvs/', blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'volunteer application'
        verbose_name_plural = 'volunteer applications'

    def __str__(self):
        return f'{self.full_name} ({self.get_applicant_type_display()})'


class PartnershipInquiry(models.Model):
    ORG_TYPES = [
        ('school', 'School/Institution'),
        ('ngo', 'NGO/Foundation'),
        ('government', 'County/National Government'),
        ('corporate', 'Private Sector/Corporate'),
        ('individual', 'Individual Sponsor'),
    ]
    SUPPORT_TYPES = [
        ('sponsor_project', 'Sponsor a Project'),
        ('equipment', 'Donate ICT/Agri Equipment'),
        ('collaboration', 'Strategic Collaboration'),
        ('grant', 'Grant Funding'),
    ]

    organization_name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=25, blank=True)
    org_type = models.CharField(max_length=15, choices=ORG_TYPES)
    support_type = models.CharField(max_length=20, choices=SUPPORT_TYPES)
    equipment_or_proposal_details = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-submitted_at']
        verbose_name = 'partnership inquiry'
        verbose_name_plural = 'partnership inquiries'

    def __str__(self):
        return f'{self.organization_name} - {self.get_support_type_display()}'


class NewsletterSubscriber(models.Model):
    email = models.EmailField(unique=True)
    subscribed_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['-subscribed_at']

    def __str__(self):
        return self.email


class ContactMessage(models.Model):
    name = models.CharField(max_length=150)
    email = models.EmailField()
    subject = models.CharField(max_length=200)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.subject} - {self.name}'


class UserProfile(models.Model):
    ROLE_ADMIN = 'admin'
    ROLE_STAFF = 'staff'
    ROLE_TRAINEE = 'trainee'
    ROLE_VOLUNTEER = 'volunteer'
    ROLE_PARTNER = 'partner'
    ROLE_DONOR = 'donor'
    ROLE_CHOICES = [
        (ROLE_ADMIN, 'Admin'),
        (ROLE_STAFF, 'Staff'),
        (ROLE_TRAINEE, 'Trainee'),
        (ROLE_VOLUNTEER, 'Volunteer'),
        (ROLE_PARTNER, 'Partner'),
        (ROLE_DONOR, 'Donor'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_SUSPENDED = 'suspended'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending Review'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_SUSPENDED, 'Suspended'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_TRAINEE)
    approval_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    phone_whatsapp = models.CharField(max_length=30, blank=True)
    avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)
    avatar_url = models.URLField(max_length=500, blank=True)
    sub_county_ward = models.CharField(max_length=150, blank=True)
    bio = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'user profile'
        verbose_name_plural = 'user profiles'

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.get_role_display()} - {self.get_approval_status_display()})"

    @property
    def display_avatar(self):
        if self.avatar:
            try:
                return self.avatar.url
            except Exception:
                pass
        if self.avatar_url:
            return self.avatar_url
        return None

    @property
    def initials(self):
        full = self.user.get_full_name().strip()
        if full:
            parts = full.split()
            return ''.join(p[0] for p in parts[:2]).upper()
        return self.user.username[:2].upper()


@receiver(post_save, sender=User)
def create_or_save_user_profile(sender, instance, created, **kwargs):
    if created:
        role = UserProfile.ROLE_ADMIN if (instance.is_superuser or instance.is_staff) else UserProfile.ROLE_TRAINEE
        status = UserProfile.STATUS_APPROVED if (instance.is_superuser or instance.is_staff) else UserProfile.STATUS_PENDING
        UserProfile.objects.create(user=instance, role=role, approval_status=status)
    else:
        if hasattr(instance, 'profile'):
            instance.profile.save()


class SiteSettings(models.Model):
    site_name = models.CharField(max_length=200, default='Beacons of Hope Network')
    tagline = models.CharField(max_length=255, default='Equipping Rural Youth & Smallholder Farmers in Kisii')
    mission_statement = models.TextField(
        default='We turn rural youth into skilled earners through digital skills and smart farming in Kisii County, Kenya.'
    )
    hero_video_url = models.URLField(blank=True)
    contact_email = models.EmailField(default='info@beaconsofhopenetwork.org')
    contact_phone = models.CharField(max_length=50, default='+254 700 000 000')
    whatsapp_number = models.CharField(max_length=30, default='254700000000')
    office_address = models.CharField(max_length=255, default='Kisii Town, Kisii County, Kenya')
    registration_info = models.CharField(
        max_length=255,
        default='Registered Community-Based Organisation, Kisii County, Kenya (Reg: CBO/KSI/2021/0147)'
    )
    facebook_url = models.URLField(blank=True)
    twitter_url = models.URLField(blank=True)
    instagram_url = models.URLField(blank=True)
    youtube_url = models.URLField(blank=True)
    show_impact_counter = models.BooleanField(default=True)
    show_urgent_appeal_banner = models.BooleanField(default=False)
    urgent_appeal_text = models.TextField(blank=True, default='Urgent: Support our current Kisii youth cohort with ICT training equipment and seedling kits.')

    # Dynamic SMTP email configuration
    smtp_host = models.CharField(max_length=200, default='smtp.gmail.com', blank=True)
    smtp_port = models.IntegerField(default=587)
    smtp_use_tls = models.BooleanField(default=True)
    smtp_use_ssl = models.BooleanField(default=False)
    smtp_username = models.CharField(max_length=200, blank=True)
    smtp_password = models.CharField(max_length=200, blank=True)
    default_from_email = models.CharField(max_length=255, default='Beacons of Hope Network <info@beaconsofhopenetwork.org>')

    class Meta:
        verbose_name = 'site settings'
        verbose_name_plural = 'site settings'

    def __str__(self):
        return f'{self.site_name} Settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class HeroSlide(models.Model):
    title = models.CharField(max_length=200)
    subtitle = models.TextField()
    badge_text = models.CharField(max_length=100, default='Kisii Youth Empowerment')
    background_image = models.ImageField(upload_to='hero_slides/', blank=True, null=True)
    background_image_url = models.URLField(max_length=500, blank=True)
    video_background_url = models.URLField(blank=True)
    primary_button_text = models.CharField(max_length=50, default='Explore Programmes')
    primary_button_url = models.CharField(max_length=200, default='/programs/')
    secondary_button_text = models.CharField(max_length=50, default='Donate Now')
    secondary_button_url = models.CharField(max_length=200, default='/donate/')
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'id']
        verbose_name = 'hero slide'
        verbose_name_plural = 'hero slides'

    def __str__(self):
        return self.title

    @property
    def display_background(self):
        if self.background_image:
            try:
                return self.background_image.url
            except Exception:
                pass
        if self.background_image_url:
            return self.background_image_url
        return 'https://images.unsplash.com/photo-1542601906990-b4d3fb778b09?auto=format&fit=crop&w=1920&q=80'


class SessionMedia(models.Model):
    TYPE_PHOTO = 'photo'
    TYPE_VIDEO = 'video'
    MEDIA_TYPES = [
        (TYPE_PHOTO, 'Photo'),
        (TYPE_VIDEO, 'Video'),
    ]

    title = models.CharField(max_length=200)
    caption = models.TextField(blank=True)
    media_type = models.CharField(max_length=10, choices=MEDIA_TYPES, default=TYPE_PHOTO)
    program = models.ForeignKey(
        Program, on_delete=models.SET_NULL, null=True, blank=True, related_name='session_media'
    )
    image_file = models.ImageField(upload_to='session_media/images/', blank=True, null=True)
    image_url = models.URLField(max_length=500, blank=True)
    video_file = models.FileField(upload_to='session_media/videos/', blank=True, null=True)
    external_video_url = models.URLField(blank=True)
    session_date = models.DateField()
    location = models.CharField(max_length=150, default='Kisii County, Kenya')
    is_featured_on_home = models.BooleanField(default=False)
    uploaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-session_date', '-id']
        verbose_name = 'session media'
        verbose_name_plural = 'session media'

    def __str__(self):
        return f'{self.title} ({self.get_media_type_display()})'

    @property
    def display_image(self):
        if self.image_file:
            try:
                return self.image_file.url
            except Exception:
                pass
        if self.image_url:
            return self.image_url
        if self.media_type == self.TYPE_VIDEO:
            return 'https://images.unsplash.com/photo-1516321318423-f06f85e504b3?auto=format&fit=crop&w=800&q=80'
        return 'https://images.unsplash.com/photo-1577896851231-70ef18881754?auto=format&fit=crop&w=800&q=80'

    @property
    def embed_url(self):
        url = self.external_video_url.strip() if self.external_video_url else ''
        if not url:
            if self.video_file:
                try:
                    return self.video_file.url
                except Exception:
                    pass
            return ''
        if 'youtube.com/watch' in url and 'v=' in url:
            video_id = url.split('v=')[1].split('&')[0]
            return f'https://www.youtube.com/embed/{video_id}?autoplay=1'
        if 'youtu.be/' in url:
            video_id = url.split('youtu.be/')[1].split('?')[0]
            return f'https://www.youtube.com/embed/{video_id}?autoplay=1'
        if 'vimeo.com/' in url:
            video_id = url.rstrip('/').split('/')[-1]
            return f'https://player.vimeo.com/video/{video_id}?autoplay=1'
        return url


class SystemNotification(models.Model):
    TYPE_INFO = 'info'
    TYPE_SUCCESS = 'success'
    TYPE_WARNING = 'warning'
    TYPE_ACTION = 'action'
    TYPE_CHOICES = [
        (TYPE_INFO, 'Info'),
        (TYPE_SUCCESS, 'Success'),
        (TYPE_WARNING, 'Warning'),
        (TYPE_ACTION, 'Action Required'),
    ]

    recipient = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name='notifications',
        help_text='Leave blank for a broadcast notification shown to all users.'
    )
    title = models.CharField(max_length=200)
    message = models.TextField()
    notification_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_INFO)
    link_url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        target = self.recipient.username if self.recipient else 'Broadcast'
        return f'[{self.notification_type.upper()}] {self.title} -> {target}'


class EmailLog(models.Model):
    STATUS_SENT = 'sent'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_SENT, 'Sent'),
        (STATUS_FAILED, 'Failed'),
    ]

    recipient_email = models.EmailField()
    subject = models.CharField(max_length=255)
    body_html = models.TextField()
    sent_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='sent_emails')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_SENT)
    error_message = models.TextField(blank=True)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-sent_at']

    def __str__(self):
        return f'{self.subject} to {self.recipient_email} ({self.status})'

