from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.models import (
    ContentPage,
    FAQ,
    HeroSlide,
    HomeSection,
    ImpactStat,
    PartnerLogo,
    SiteSetting,
    TeamMember,
    Testimonial,
)
from gallery.models import Album
from mailer.models import EmailConfiguration, EmailTemplate


class Command(BaseCommand):
    help = 'Seeds initial default content for sections, hero slides, email templates, and pages.'

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('seed_defaults is strictly disabled when DEBUG=False. Use "python manage.py seed_initial" instead.')

        # 1. SiteSetting
        setting = SiteSetting.get_solo()
        self.stdout.write(self.style.SUCCESS(f"SiteSetting initialized: {setting.site_name}"))

        # 2. EmailConfiguration
        email_config = EmailConfiguration.get_solo()
        self.stdout.write(self.style.SUCCESS(f"EmailConfiguration initialized: {email_config.host}:{email_config.port}"))

        # 3. Home Sections
        default_sections = [
            ('about', 'About Us & Purpose', 1),
            ('programs', 'Vocational Programs', 2),
            ('stats', 'Impact Stats Counters', 3),
            ('gallery', 'Gallery Highlights', 4),
            ('news', 'Chronicles & News', 5),
            ('testimonials', 'Voices of Impact (Testimonials)', 6),
            ('team', 'Leadership & Team', 7),
            ('partners', 'Partners & Allies', 8),
            ('cta', 'Call to Action Banner', 9),
        ]
        for key, name, order in default_sections:
            HomeSection.objects.get_or_create(
                section_key=key,
                defaults={'name': name, 'order': order, 'is_visible': True},
            )

        # 4. Default Hero Slides
        if not HeroSlide.objects.exists():
            HeroSlide.objects.create(
                title="Illuminating Paths to Dignity & Self-Sufficiency",
                subtitle="Empowering vulnerable youth, women, and marginalized families across Kisii County through market-aligned vocational training, community health initiatives, and entrepreneurship mentorship.",
                badge="Kisii Community Initiative",
                primary_button_text="Explore Our Programs",
                primary_button_url="/programs/",
                secondary_button_text="Get Involved",
                secondary_button_url="/accounts/register/",
                overlay_opacity=55,
                text_position="center",
                order=1,
                is_active=True,
            )
            HeroSlide.objects.create(
                title="Hands-On Vocational Mastery for Sustainable Livelihoods",
                subtitle="Equipping youth with certified automotive engineering, modern tailoring, organic farming, and digital literacy skills that foster economic independence.",
                badge="Vocational Excellence",
                primary_button_text="View Gallery",
                primary_button_url="/gallery/",
                secondary_button_text="Support Our Cause",
                secondary_button_url="/contact/",
                overlay_opacity=60,
                text_position="left",
                order=2,
                is_active=True,
            )

        # 5. Default Impact Stats
        if not ImpactStat.objects.exists():
            ImpactStat.objects.create(label="Youth & Women Graduated", number=1250, suffix="+", icon="award", order=1)
            ImpactStat.objects.create(label="Active Community Workshops", number=48, suffix="", icon="layers", order=2)
            ImpactStat.objects.create(label="Micro-Enterprises Launched", number=320, suffix="+", icon="trending-up", order=3)
            ImpactStat.objects.create(label="Community Mentors & Partners", number=85, suffix="", icon="users", order=4)

        # 6. Default Testimonials
        if not Testimonial.objects.exists():
            Testimonial.objects.create(
                author_name="Faith Kemunto",
                author_role="Graduate, Class of 2024 (Fashion & Garment Design)",
                quote="Before joining Beacons of Hope, finding sustainable employment was a daily struggle. The comprehensive design and business training gave me the exact skills and confidence to launch my own tailoring boutique in Kisii town.",
                rating=5,
                order=1,
            )
            Testimonial.objects.create(
                author_name="Dennis Omwega",
                author_role="Apprentice, Electrical & Solar Installations",
                quote="The practical mentorship and hands-on workshops transformed my understanding of renewable energy systems. Today, I lead community solar installation projects supporting rural clinics.",
                rating=5,
                order=2,
            )

        # 7. Default Team Members
        if not TeamMember.objects.exists():
            TeamMember.objects.create(
                name="Dr. Beatrice Nyanchama",
                role="Executive Director & Founder",
                bio="Community advocate with over 15 years experience directing grassroots empowerment initiatives across western Kenya.",
                order=1,
            )
            TeamMember.objects.create(
                name="Erick Mogaka",
                role="Director of Vocational Studies",
                bio="Passionate technical instructor specializing in modern mechanics, renewable energy systems, and youth apprenticeship placement.",
                order=2,
            )

        # 8. Default Content Pages
        pages = [
            ('about', 'About Beacons of Hope', '<h2>Our Mission & Vision</h2><p>Beacons of Hope is a grassroots, non-profit community initiative rooted in Kisii County, Kenya. We exist to restore human dignity, nurture practical vocational expertise, and catalyze sustainable economic mobility for vulnerable youth, young mothers, and marginalized households.</p><h3>What Sets Us Apart</h3><p>Every cohort combines technical craftsmanship with essential life skills, financial management, and cooperative entrepreneurship mentorship.</p>'),
            ('programs', 'Our Community Programs', '<h2>Integrated Vocational & Mentorship Tracks</h2><p>Our curriculum is developed in close partnership with local industry leaders, master craftspeople, and educational councils to ensure immediate market relevance.</p><ul><li><strong>Technical & Mechanics Track:</strong> Automotive maintenance, welding, and solar installation.</li><li><strong>Creative Crafts & Tailoring:</strong> Modern garment design, embroidery, and retail fashion management.</li><li><strong>Agri-Enterprise & Sustainable Farming:</strong> Hydroponics, organic horticulture, and poultry farming.</li><li><strong>Digital Inclusion:</strong> Computer literacy, remote freelancing, and digital bookkeeping.</li></ul>'),
            ('terms', 'Terms of Service', '<p>Welcome to Beacons of Hope. By accessing and using this platform, you agree to respect community guidelines, uphold respectful communication, and comply with all applicable laws.</p>'),
            ('privacy', 'Privacy Policy', '<p>Beacons of Hope values and respects your personal privacy. We never sell or distribute your data. Member contact information is utilized exclusively for program updates, verification, and community announcements.</p>'),
        ]
        for slug, title, content in pages:
            ContentPage.objects.get_or_create(
                slug=slug,
                defaults={'title': title, 'content': content, 'meta_description': f'{title} — Beacons of Hope'},
            )

        # 9. Default FAQs
        if not FAQ.objects.exists():
            FAQ.objects.create(
                question="How do I enroll in the vocational cohorts?",
                answer="Registrations open quarterly. You can create an account through our online portal or visit our community center in Kisii town for personalized guidance.",
                category="Enrollment",
                order=1,
            )
            FAQ.objects.create(
                question="Are programs tuition-free for vulnerable youth?",
                answer="Yes! Thanks to our generous partners and donors, tuition for qualified vulnerable youth is fully subsidized, including instructional materials and workshop tools.",
                category="Admissions",
                order=2,
            )
            FAQ.objects.create(
                question="How can organizations partner with Beacons of Hope?",
                answer="We welcome collaborations with employers, non-profits, and educational institutions. Contact us via the contact form or email us at contact@beaconsofhope.org.",
                category="Partnerships",
                order=3,
            )

        # 10. Default Album
        if not Album.objects.exists():
            Album.objects.create(
                title="Vocational Graduation & Showcase 2024",
                slug="graduation-showcase-2024",
                date=timezone.now().date(),
                location="Kisii County Cultural Grounds",
                description="Celebrating over 250 youth and women who successfully completed their certified vocational and entrepreneurship diplomas.",
                visibility=Album.VISIBILITY_PUBLIC,
                is_featured=True,
                order=1,
            )

        # 11. The 8 Core Email Templates
        templates = [
            (
                'welcome',
                'Welcome to Beacons of Hope',
                'Welcome to the Beacons of Hope Community',
                '<p>Dear {{ name }},</p><p>Welcome to <strong>{{ site_name }}</strong>! We are honored to welcome you to our growing community movement in Kisii County.</p><p>You can view community chronicles and explore our programs here: <a href="{{ portal_url }}">Visit Platform</a>.</p>',
                'Dear {{ name }},\n\nWelcome to {{ site_name }}! We are honored to welcome you to our community.\n\nVisit platform: {{ portal_url }}',
            ),
            (
                'pending_approval',
                'Registration Awaiting Review',
                'Your Beacons of Hope Account is Under Review',
                '<p>Dear {{ name }},</p><p>Thank you for submitting your membership registration with <strong>{{ site_name }}</strong>. Your profile has been received and is currently undergoing review by our community verification team.</p><p>You will receive an automated email as soon as your access is approved.</p>',
                'Dear {{ name }},\n\nYour registration with {{ site_name }} has been received and is under review by our administrators.\n\nYou will be notified when your account is approved.',
            ),
            (
                'approved',
                'Account Approval Notice',
                'Congratulations! Your Account Has Been Approved',
                '<p>Dear {{ name }},</p><p>We are thrilled to let you know that your account on <strong>{{ site_name }}</strong> has been officially approved! You now have unrestricted access to all member training sessions, visual chronicles, and resources.</p><p><a href="{{ portal_url }}" style="display:inline-block;padding:10px 20px;background-color:#d97706;color:#ffffff;border-radius:8px;text-decoration:none;font-weight:bold;">Access Member Portal</a></p>',
                'Dear {{ name }},\n\nYour account on {{ site_name }} has been approved! You now have full access.\n\nLog in: {{ portal_url }}',
            ),
            (
                'rejected',
                'Registration Review Update',
                'Status Update Regarding Your Registration',
                '<p>Dear {{ name }},</p><p>Thank you for your interest in {{ site_name }}. Following our administrative review, your account could not be approved at this time.</p><p><strong>Reason:</strong> {{ rejection_reason }}</p><p>If you have any questions or additional details to provide, feel free to contact us at {{ contact_email }}.</p>',
                'Dear {{ name }},\n\nYour registration for {{ site_name }} could not be approved at this time.\nReason: {{ rejection_reason }}\n\nContact {{ contact_email }} for assistance.',
            ),
            (
                'password_reset',
                'Single-Use Password Reset Link',
                'Password Reset Instructions for Beacons of Hope',
                '<p>Hello {{ name }},</p><p>We received a request to reset your password on {{ site_name }}. Click the button below to establish a new password. This secure single-use link expires in 1 hour:</p><p><a href="{{ reset_url }}" style="display:inline-block;padding:10px 20px;background-color:#d97706;color:#ffffff;border-radius:8px;text-decoration:none;font-weight:bold;">Reset My Password</a></p><p>If you did not initiate this request, no action is needed.</p>',
                'Hello {{ name }},\n\nReset your password here: {{ reset_url }}\nThis single-use link expires in 1 hour.',
            ),
            (
                'role_changed',
                'User Role Updated',
                'Your Account Role on Beacons of Hope Has Changed',
                '<p>Dear {{ name }},</p><p>An administrator has updated your account role on <strong>{{ site_name }}</strong> to: <strong>{{ role }}</strong>.</p><p>Your permissions and access privileges have been refreshed accordingly.</p><p><a href="{{ portal_url }}">Go to Portal</a></p>',
                'Dear {{ name }},\n\nYour account role on {{ site_name }} has been updated to {{ role }}.\n\nLog in: {{ portal_url }}',
            ),
            (
                'announcement',
                'Community Broadcast Announcement',
                'Community Announcement from Beacons of Hope',
                '<p>Dear {{ name }},</p><div>{{ content }}</div><p>Thank you for being an active part of our community!</p>',
                'Dear {{ name }},\n\n{{ content }}\n\n— Beacons of Hope Team',
            ),
            (
                'volunteer_welcome',
                'Volunteer Welcome Package',
                'Welcome to the Beacons of Hope Volunteer Cohort',
                '<p>Dear {{ name }},</p><p>Thank you for offering your time, passion, and expertise to support vulnerable youth and women across Kisii County through <strong>{{ site_name }}</strong>.</p><p>Our volunteer coordinator will connect with you regarding orientation sessions and upcoming workshops.</p>',
                'Dear {{ name }},\n\nThank you for volunteering with {{ site_name }}! Our coordinator will reach out with orientation details.',
            ),
        ]
        for key, name, subject, body_html, body_text in templates:
            EmailTemplate.objects.update_or_create(
                template_key=key,
                defaults={'name': name, 'subject': subject, 'body_html': body_html, 'body_text': body_text},
            )

        self.stdout.write(self.style.SUCCESS("All default sections, slides, templates, and content successfully seeded."))
