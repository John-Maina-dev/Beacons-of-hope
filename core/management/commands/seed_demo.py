import os
from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import Profile
from core.models import HeroSlide, HomeSection, SiteSetting
from admissions.models import Cohort, TraineeApplication
from donations.models import Donation, TransparencyDocument
from gallery.models import Album
from mailer.models import EmailConfiguration, EmailTemplate
from partnerships.models import PartnerOrganization, PartnershipProposal
from programs.models import Program
from volunteers.models import VolunteerApplication, VolunteerOpportunity


class Command(BaseCommand):
    help = "Seeds initial platform configuration, default admin, roles, slides, demo album, and email templates."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('seed_demo is strictly disabled when DEBUG=False (production). Use "python manage.py seed_initial" instead.')

        self.stdout.write(self.style.NOTICE("Initializing Beacons of Hope demo configuration..."))

        # 1. Ensure Super Admin Exists
        admin_user = User.objects.filter(is_superuser=True).first()
        if not admin_user:
            admin_user = User.objects.create_superuser(
                username='admin',
                email='admin@beaconsofhope.org',
                password='AdminPass2026!',
                first_name='System',
                last_name='Administrator',
            )
            self.stdout.write(self.style.SUCCESS("Created default Super Admin: admin / AdminPass2026!"))
        else:
            self.stdout.write(f"Using existing Super Admin: @{admin_user.username}")

        # Ensure profile exists and is approved
        admin_profile, _ = Profile.objects.get_or_create(
            user=admin_user,
            defaults={'role': Profile.ROLE_SUPER_ADMIN, 'status': Profile.STATUS_APPROVED},
        )
        admin_profile.role = Profile.ROLE_SUPER_ADMIN
        admin_profile.status = Profile.STATUS_APPROVED
        admin_profile.save()
        admin_profile.sync_role_and_groups()

        # 2. Site Settings Singleton
        site_settings = SiteSetting.get_solo()
        site_settings.site_name = "Beacons of Hope"
        site_settings.tagline = "Illuminating Paths & Empowering Communities"
        site_settings.contact_email = "contact@beaconsofhope.org"
        site_settings.contact_phone = ""
        site_settings.contact_address = "Hospital Road, Opp. Kisii Central Library, Kisii County, Kenya"
        site_settings.footer_text = (
            "A community-led platform empowering vulnerable youths, women, and families through digital skills, "
            "sustainable agriculture, mentorship, and uplifting stories of resilience across Kisii County."
        )
        site_settings.allow_registration = True
        site_settings.maintenance_mode = False
        site_settings.primary_color = "#f59e0b"
        site_settings.secondary_color = "#10b981"
        site_settings.save()
        self.stdout.write(self.style.SUCCESS("Configured Site Settings singleton."))

        # 3. Homepage Hero Slides
        if not HeroSlide.objects.exists():
            HeroSlide.objects.create(
                title="Illuminating Futures in Kisii County",
                subtitle="Equipping vulnerable youths and families with digital skills, mentorship, and sustainable agricultural livelihoods.",
                button_1_text="Explore Programs",
                button_1_link="/programs/",
                button_2_text="Meet Our Team",
                button_2_link="/about/",
                overlay_opacity=50,
                text_position="left",
                is_active=True,
                order=1,
            )
            HeroSlide.objects.create(
                title="Sustainable Growth & Youth Mentorship",
                subtitle="Transforming community practices through hands-on technology sessions and sustainable agriculture.",
                button_1_text="View Visual Gallery",
                button_1_link="/gallery/",
                button_2_text="Get In Touch",
                button_2_link="/contact/",
                overlay_opacity=55,
                text_position="center",
                is_active=True,
                order=2,
            )
            self.stdout.write(self.style.SUCCESS("Created sample homepage hero slides."))

        # 4. Homepage Sections Initialization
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
                defaults={'name': name, 'is_visible': True, 'order': order},
            )
        self.stdout.write(self.style.SUCCESS("Initialized homepage sections configuration."))

        # 5. Email Templates Seeding
        seeded_templates = EmailTemplate.seed_default_templates()
        self.stdout.write(self.style.SUCCESS(f"Seeded {len(seeded_templates)} default email templates."))

        # 6. Default SMTP Gateway Configuration
        smtp_config = EmailConfiguration.get_solo()
        if not smtp_config.from_email or smtp_config.from_email == 'noreply@beaconsofhope.org':
            smtp_config.from_name = "Beacons of Hope"
            smtp_config.from_email = "notifications@beaconsofhope.org"
            smtp_config.reply_to = "contact@beaconsofhope.org"
            smtp_config.host = "smtp.gmail.com"
            smtp_config.port = 587
            smtp_config.use_tls = True
            smtp_config.is_active = True
            smtp_config.save()
            self.stdout.write(self.style.SUCCESS("Configured default outgoing SMTP gateway parameters."))

        # 7. Sample Visual Media Album
        if not Album.objects.exists():
            sample_album = Album.objects.create(
                title="Kisii Youth Technology Cohort 2026",
                slug="kisii-youth-technology-cohort-2026",
                description="Moments from our hands-on software development and digital entrepreneurship training sessions.",
                location="Kisii Innovation Center, Kenya",
                date=timezone.now().date(),
                visibility=Album.VISIBILITY_PUBLIC,
                order=1,
            )
            self.stdout.write(self.style.SUCCESS(f"Created sample album: {sample_album.title}"))

        # 8. Learning Programs & Pathways
        if not Program.objects.exists():
            p1 = Program.objects.create(
                title="Youth Digital Skills & Software Apprenticeship",
                slug="youth-digital-skills-software-apprenticeship",
                track=Program.TRACK_ICT,
                tagline="Master Modern Web Development, Python & Remote Freelancing in 12 Weeks",
                summary="A practical, immersive bootcamp designed for Kisii youth and secondary school leavers. Trainees master foundational web development (HTML, Tailwind CSS, Python/Django, Git), data entry, cloud administration, and remote work freelancing with personal mentor pairing.",
                curriculum_pathways="Week 1-2: Computer Systems, Command Line & Digital Foundations\nWeek 3-5: Frontend Craftsmanship (HTML5, Tailwind CSS, Responsive Design)\nWeek 6-8: Backend Engineering with Python, SQLite & Django Framework\nWeek 9-10: Database Modeling, User Authentication & REST APIs\nWeek 11-12: Capstone Client Project, GitHub Portfolio & Upwork Readiness",
                objectives="Bridge the digital divide for vulnerable rural Kisii youth\nProvide direct access to modern laptops and fiber internet\nGraduate industry-ready developers with production web portfolios",
                outcomes_achieved="82% graduate employment and remote contract acquisition\nOver 140 graduates operating digital micro-enterprises in Kisii\nAverage graduate household income tripled within 6 months",
                location="Kisii Innovation Center, Kenya",
                duration="12 Weeks Intensive",
                placement_rate="82% Employed / Enterprise",
                tuition_status="100% Subsidized (Donor Funded)",
                icon_name="laptop",
                badge_color="brand",
                is_active=True,
                order=1,
            )
            p2 = Program.objects.create(
                title="Climate-Smart Agriculture & Hydroponics Incubator",
                slug="climate-smart-agriculture-hydroponics-incubator",
                track=Program.TRACK_AGRI,
                tagline="Combining Indigenous Agroforestry with Precision Drip Irrigation & Greenhouses",
                summary="Equipping young farmers and women's cooperatives across Kisii County with resilient climate adaptation practices: solar-powered micro-drip irrigation, vertical hydroponics, organic soil enhancement, shade-net nursery management, and direct-to-consumer farm aggregation.",
                curriculum_pathways="Week 1-2: Soil Health, Composting & Indigenous Agronomy Techniques\nWeek 3-4: Gravity-Fed Drip Irrigation & Water Harvesting Systems\nWeek 5-6: Shade-Net Construction, Seedling Incubation & Pest Management\nWeek 7-8: Vertical Hydroponics & High-Value Horticultural Crops\nPost-Course: Harvest Aggregation, Cold Storage & Local Market Distribution",
                objectives="Combat soil depletion and erratic rainfall through climate resilience\nPromote high-yield, pesticide-free vegetable and fruit cultivation\nEstablish communal produce aggregation hubs to eliminate middlemen",
                outcomes_achieved="+140% yield increase compared to traditional rainfed plots\nOver 320 smallholder youths equipped with drip-irrigation toolkits\nDirect supply contracts signed with local hospitals and Kisii supermarkets",
                location="Kitutu Chache & South Mugirango Hubs",
                duration="8 Weeks + 1 Harvest Season",
                placement_rate="100% Farm Adoption",
                tuition_status="100% Subsidized (Tools Included)",
                icon_name="sprout",
                badge_color="hope",
                is_active=True,
                order=2,
            )
            p3 = Program.objects.create(
                title="Agri-Business & Green Micro-Enterprise Hub",
                slug="agri-business-green-micro-enterprise-hub",
                track=Program.TRACK_ENTREPRENEUR,
                tagline="Transform Agricultural & Digital Production into Scalable Rural Cooperatives",
                summary="Connecting agricultural and technical skillsets to viable enterprise. Trainees master record-keeping, M-Pesa business bookkeeping, cooperative structuring, branding, and pitch preparation for zero-interest revolving seed grants.",
                curriculum_pathways="Week 1: Rural Enterprise Modeling & Lean Canvas Design\nWeek 2: Digital Financial Recordkeeping & M-Pesa Till Integration\nWeek 3: Quality Standards, Value-Addition & Food Processing\nWeek 4: Branding, Packaging & Social Media Marketing\nWeek 5-6: Cooperative Legal Governance & Seed Grant Pitching",
                objectives="Cultivate entrepreneurial confidence among rural youth and women\nProvide structured access to seed working capital and loan guarantees\nFormalize informal farming and tech trade groups into legal entities",
                outcomes_achieved="91% business survival rate past the 12-month mark\nKES 4.8M in seed loans disbursed and repaid on schedule\n38 registered youth cooperatives in Kisii County",
                location="Kisii Town & Rural Sub-County Centers",
                duration="6 Weeks Accelerated",
                placement_rate="91% Venture Survival",
                tuition_status="100% Subsidized (Seed Grant Eligible)",
                icon_name="briefcase",
                badge_color="purple",
                is_active=True,
                order=3,
            )
            self.stdout.write(self.style.SUCCESS(f"Seeded 3 core programs: {p1.title}, {p2.title}, {p3.title}"))

        # 9. Training Cohorts & Applications
        ict_prog = Program.objects.filter(track=Program.TRACK_ICT).first()
        agri_prog = Program.objects.filter(track=Program.TRACK_AGRI).first()

        if ict_prog and not Cohort.objects.filter(program=ict_prog).exists():
            today = timezone.now().date()
            c1 = Cohort.objects.create(
                program=ict_prog,
                name="Cohort 8 — Spring 2026",
                start_date=today + timezone.timedelta(days=14),
                end_date=today + timezone.timedelta(days=98),
                capacity=30,
                status=Cohort.STATUS_OPEN,
                is_active=True,
            )
            c2 = Cohort.objects.create(
                program=agri_prog,
                name="Agri-Incubator Cohort 5",
                start_date=today + timezone.timedelta(days=21),
                end_date=today + timezone.timedelta(days=77),
                capacity=25,
                status=Cohort.STATUS_OPEN,
                is_active=True,
            )
            self.stdout.write(self.style.SUCCESS(f"Seeded demo cohorts: {c1.name}, {c2.name}"))

            if not TraineeApplication.objects.exists():
                TraineeApplication.objects.create(
                    full_name="Faith Kemunto Nyanchama",
                    email="faith.kemunto@example.com",
                    phone_whatsapp="+254 712 345 678",
                    age=21,
                    gender=TraineeApplication.GENDER_FEMALE,
                    sub_county_ward="Kitutu Chache South (Bogusero Ward)",
                    guardian_name_contact="Grace Nyanchama (Mother) +254 722 000 111",
                    program=ict_prog,
                    cohort=c1,
                    education_background="KCSE B- at Kereri Girls Secondary School (2024)",
                    motivation_statement="I want to learn web development and Python to build online platforms for local farmers in Kisii and work remotely as a freelance software developer.",
                    has_computer_access=False,
                    status=TraineeApplication.STATUS_ACCEPTED,
                )
                TraineeApplication.objects.create(
                    full_name="Denis Osoro Mogaka",
                    email="denis.mogaka@example.com",
                    phone_whatsapp="+254 723 456 789",
                    age=23,
                    gender=TraineeApplication.GENDER_MALE,
                    sub_county_ward="South Mugirango (Tabaka Ward)",
                    guardian_name_contact="Peter Mogaka (Father) +254 733 222 333",
                    program=agri_prog,
                    cohort=c2,
                    education_background="Certificate in General Agriculture, Kisii National Polytechnic",
                    motivation_statement="I want to implement solar drip irrigation and vertical shade nets on our family 1-acre land in Tabaka to produce high-value tomatoes and capsicum.",
                    has_computer_access=True,
                    status=TraineeApplication.STATUS_PENDING,
                )
                self.stdout.write(self.style.SUCCESS("Seeded sample trainee applications."))

        # 10. Volunteer Opportunities & Fellowship
        if not VolunteerOpportunity.objects.exists():
            v_opp1 = VolunteerOpportunity.objects.create(
                title="Python & Web Development Technical Mentor",
                slug="python-web-development-technical-mentor",
                category=VolunteerOpportunity.CAT_ICT,
                description="Guide aspiring young developers through coding assignments, code reviews, and remote freelance readiness. On-site at our Kisii Hub or remote mentorship.",
                responsibilities="Conduct weekly 1-on-1 code reviews for 3-5 trainees\nDeliver guest workshop on Git, APIs, or database architecture\nAssist trainees in deploying portfolio projects to production",
                requirements="Proficiency in Python, Django, or modern JavaScript\nEmpathy, patience, and passion for youth empowerment\nAvailability of at least 4-6 hours per week",
                location="Kisii Innovation Hub & Remote",
                time_commitment="4-6 hrs / week",
                is_active=True,
                order=1,
            )
            v_opp2 = VolunteerOpportunity.objects.create(
                title="Smart Agriculture & Agroforestry Specialist",
                slug="smart-agriculture-agroforestry-specialist",
                category=VolunteerOpportunity.CAT_AGRI,
                description="Work alongside Kisii smallholder farmers on demonstration plots: drip irrigation installation, organic bio-fertilizer production, and high-yield nursery care.",
                responsibilities="Lead practical field sessions on micro-drip calibration\nAdvise women farmers on pest management without synthetic chemicals\nDocument soil improvement metrics across cohort farms",
                requirements="Background in Agronomy, Permaculture, or Soil Science\nHands-on agricultural field experience\nWillingness to spend time in rural Kisii wards",
                location="Kitutu Chache Demonstration Farms",
                time_commitment="8-12 hrs / week (Field-based)",
                is_active=True,
                order=2,
            )
            self.stdout.write(self.style.SUCCESS("Seeded volunteer opportunities."))

            if not VolunteerApplication.objects.exists():
                VolunteerApplication.objects.create(
                    opportunity=v_opp1,
                    full_name="Sarah Jenkins",
                    email="sarah.jenkins@example.org",
                    phone="+1 415 555 2671",
                    country_of_origin="United States",
                    applicant_type=VolunteerApplication.TYPE_INTERNATIONAL,
                    area_of_interest=VolunteerOpportunity.CAT_ICT,
                    skills_summary="Senior software engineer (7+ years) specializing in Python, Django, and cloud infrastructure. Previously volunteered with tech bootcamps in East Africa.",
                    available_start_date=timezone.now().date() + timezone.timedelta(days=30),
                    available_end_date=timezone.now().date() + timezone.timedelta(days=120),
                    needs_accommodation=True,
                    status=VolunteerApplication.STATUS_APPROVED,
                )
                VolunteerApplication.objects.create(
                    opportunity=v_opp2,
                    full_name="Evans Omwenga",
                    email="evans.omwenga@example.com",
                    phone="+254 720 111 222",
                    country_of_origin="Kenya",
                    applicant_type=VolunteerApplication.TYPE_LOCAL,
                    area_of_interest=VolunteerOpportunity.CAT_AGRI,
                    skills_summary="BSc Agriculture graduate from Egerton University. Specialized in hydroponics and organic vegetable cultivation in western Kenya.",
                    available_start_date=timezone.now().date() + timezone.timedelta(days=14),
                    available_end_date=timezone.now().date() + timezone.timedelta(days=180),
                    needs_accommodation=False,
                    status=VolunteerApplication.STATUS_PENDING,
                )
                self.stdout.write(self.style.SUCCESS("Seeded sample volunteer applications."))

        # 11. Financial Ledger & Transparency Records
        if not Donation.objects.exists():
            today = timezone.now()
            d1 = Donation.objects.create(
                donor_name="Kiprono Kibet (Demo)",
                donor_email="kiprono.kibet@example.com",
                donor_country="Kenya",
                amount=5000.00,
                currency=Donation.KES,
                frequency=Donation.ONE_TIME,
                payment_method=Donation.BANK,
                mpesa_phone="",
                status=Donation.STATUS_COMPLETED,
                dedicated_program=ict_prog,
                confirmed_at=today,
                reconciliation_reason="Development environment demonstration entry",
                donor_message="Supporting youth digital skills.",
            )
            d2 = Donation.objects.create(
                donor_name="Dr. Eleanor Vance",
                donor_email="eleanor.vance@example.org",
                donor_country="United Kingdom",
                amount=250.00,
                currency=Donation.USD,
                frequency=Donation.MONTHLY,
                payment_method=Donation.CARD,
                status=Donation.STATUS_COMPLETED,
                dedicated_program=agri_prog,
                confirmed_at=today,
                donor_message="For solar drip irrigation expansion across women cooperatives.",
            )
            self.stdout.write(self.style.SUCCESS(f"Seeded demo donations: {d1.transaction_reference}, {d2.transaction_reference}"))

        if not TransparencyDocument.objects.exists():
            TransparencyDocument.objects.create(
                title="2025/2026 Audited Financial Statements & Independent Opinion",
                doc_type=TransparencyDocument.AUDITED,
                fiscal_year="2025/26",
                summary="Certified audit conducted by Mwangi & Associates CPAs (K). Unqualified clean opinion affirming that 100% of donor funding was disbursed into trainee equipment and agricultural demonstration plots.",
                published_date=timezone.now().date(),
                downloads_count=48,
                is_active=True,
            )
            TransparencyDocument.objects.create(
                title="Annual Community Impact Review & Trainee Roster 2025",
                doc_type=TransparencyDocument.ANNUAL_REPORT,
                fiscal_year="2025",
                summary="Comprehensive 34-page review documenting 260 youth graduates, 14 tech freelancing micro-enterprises founded in Kisii, and 320 drip irrigation installations across 9 wards.",
                published_date=timezone.now().date(),
                downloads_count=92,
                is_active=True,
            )
            self.stdout.write(self.style.SUCCESS("Seeded demo transparency documents."))

        # 12. Institutional Partners & Proposals
        if not PartnerOrganization.objects.exists():
            po1 = PartnerOrganization.objects.create(
                name="Kisii County Youth & Vocational Directorate",
                slug="kisii-county-youth-vocational-directorate",
                tier=PartnerOrganization.TIER_COMMUNITY,
                website_url="https://kisii.go.ke",
                description="County partner providing ward training center venues, youth cooperative registrations, and agricultural extension linkages across 9 sub-counties.",
                order=1,
                is_active=True,
            )
            po2 = PartnerOrganization.objects.create(
                name="Lake Basin Digital Innovation Alliance",
                slug="lake-basin-digital-innovation-alliance",
                tier=PartnerOrganization.TIER_TECH,
                website_url="https://example.org/lake-basin-tech",
                description="Consortium supporting rural digital labs with high-speed fiber backhaul, refurbished developer laptops, and remote freelance client contracts.",
                order=2,
                is_active=True,
            )
            self.stdout.write(self.style.SUCCESS(f"Seeded demo partners: {po1.name}, {po2.name}"))

        if not PartnershipProposal.objects.exists():
            PartnershipProposal.objects.create(
                organization_name="Green Horizons Africa Initiative",
                contact_person="Dr. Japheth Ochieng",
                email="j.ochieng@greenhorizons.africa",
                phone="+254 733 999 888",
                website="https://greenhorizons.africa",
                org_type=PartnershipProposal.ORG_NGO,
                support_type=PartnershipProposal.SUPPORT_EQUIPMENT,
                proposal_details="We propose donating 15 solar micro-drip irrigation kits and 5 automated shade-net greenhouses for women farming cooperatives in Kitutu Chache.",
                status=PartnershipProposal.STATUS_REVIEW,
            )
            PartnershipProposal.objects.create(
                organization_name="Silicon Savannah Hardware Collective",
                contact_person="Mercy Nduta (Operations Lead)",
                email="mercy@savannahhardware.co.ke",
                phone="+254 711 555 444",
                website="https://savannahhardware.co.ke",
                org_type=PartnershipProposal.ORG_CORP,
                support_type=PartnershipProposal.SUPPORT_SPONSOR,
                proposal_details="We wish to sponsor tuition and supply 20 Lenovo ThinkPad laptops for the upcoming Cohort 9 Youth Software Apprenticeship.",
                status=PartnershipProposal.STATUS_NEW,
            )
            self.stdout.write(self.style.SUCCESS("Seeded demo partnership proposals."))

        self.stdout.write(self.style.SUCCESS("Demo seeding completed successfully! All items database-managed with zero hardcoding."))
