"""Seed the BoHN database with illustrative Kisii content and admin test accounts.

All names, quotes, figures, documents, slides, and users created here are
structured for development, testing, and design review.
"""
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from network.models import (
    HeroSlide,
    ImpactMetric,
    ImpactStory,
    Program,
    SessionMedia,
    SiteSettings,
    SystemNotification,
    TeamMember,
    TransparencyDocument,
    UserProfile,
)

METRICS = [
    {
        'title': 'ICT Graduates Earning Income or Employed Within 6 Months',
        'baseline_value': 18,
        'current_value': 84,
        'unit_suffix': '%',
        'description': (
            'Graduates move from relying on family support to earning from freelance web design, '
            'data entry, digital marketing and local employment, often within the first six months.'
        ),
        'display_order': 1,
    },
    {
        'title': 'Smallholder Households Adopting Hydroponics & Smart Farming',
        'baseline_value': 0,
        'current_value': 320,
        'unit_suffix': '+',
        'description': (
            'Families shift from rain-fed, single-season planting to year-round production on small '
            'plots, using water-efficient hydroponic units and improved crop planning.'
        ),
        'display_order': 2,
    },
    {
        'title': 'Average Increase in Household Crop Yield',
        'baseline_value': 0,
        'current_value': 45,
        'unit_suffix': '%',
        'description': (
            'Participating households harvest more from the same land, selling surplus vegetables '
            'at market and spending less on food and school fees pressure.'
        ),
        'display_order': 3,
    },
]

PROGRAMS = [
    {
        'title': 'Youth Digital Skills & Web Design Academy',
        'slug': 'youth-digital-skills-web-design-academy',
        'summary': (
            'A six-month, hands-on academy that takes young people in rural Kisii from basic computer '
            'literacy to job-ready web design and online freelancing, with mentoring and a first paid '
            'project before graduation.'
        ),
        'curriculum_and_pathways': (
            'Month 1: Computer literacy, safe internet use, typing and office tools\n'
            'Month 2: Professional communication, email, and building an online profile\n'
            'Month 3: Web design foundations with HTML, CSS and responsive layouts\n'
            'Month 4: Graphic design, photo editing and social media content for small businesses\n'
            'Month 5: Freelance basics: finding clients, pricing, contracts and mobile-money payments\n'
            'Month 6: Live client project, portfolio review and job or freelance placement support'
        ),
        'objectives': (
            'Equip young people aged 14 to 35 with digital skills that local and online markets pay for\n'
            'Place graduates into employment, internships or freelance work within six months\n'
            'Build a network of local digital service providers serving Kisii businesses\n'
            'Close the gender gap in technology training by prioritising young women'
        ),
        'location': 'Kisii County, Kenya',
        'outcomes_achieved': (
            '84% of graduates earning income or employed within 6 months\n'
            'Graduates serving local shops, schools and churches with websites and branding\n'
            'Young women make up nearly half of every cohort'
        ),
    },
    {
        'title': 'Climate-Smart Agriculture & Hydroponics Initiative',
        'slug': 'climate-smart-agriculture-hydroponics-initiative',
        'summary': (
            'Practical training and starter support for smallholder households to grow more food on '
            'less land with hydroponics, drip irrigation and climate-smart crop planning, then sell '
            'the surplus through local markets.'
        ),
        'curriculum_and_pathways': (
            'Step 1: Farm and household assessment with a local extension partner\n'
            'Step 2: Climate-smart basics: soil health, water harvesting and seasonal planning\n'
            'Step 3: Building and managing a low-cost hydroponic unit from locally available materials\n'
            'Step 4: Pest management, nutrition and record keeping\n'
            'Step 5: Post-harvest handling, market linkages and pricing\n'
            'Step 6: Farmer-to-farmer mentoring and follow-up visits through two growing seasons'
        ),
        'objectives': (
            'Increase household crop yield and year-round food availability\n'
            'Reduce water use and dependence on unpredictable rainfall\n'
            'Create reliable extra household income from vegetable sales\n'
            'Involve youth as farm technicians and trainers in their own communities'
        ),
        'location': 'Kisii County, Kenya',
        'outcomes_achieved': (
            '320+ smallholder households adopting hydroponics and smart farming\n'
            '45% average increase in household crop yield\n'
            'Year-round vegetable production on plots under a quarter of an acre'
        ),
    },
]

STORIES = [
    {
        'title': 'From idle at home to building websites for Kisii businesses',
        'slug': 'brian-okello-web-design',
        'beneficiary_name': 'Brian Okello, 21, Nyaribari Chache',
        'program': 'youth-digital-skills-web-design-academy',
        'before_situation': (
            'After finishing Form Four, Brian spent two years at home helping on the family plot and '
            'doing occasional casual work. He had never owned a computer and had no steady income.'
        ),
        'after_outcome': (
            'Brian now designs websites and social media pages for local shops and schools and earns '
            'a steady monthly income. He also assists new trainees at the academy on Saturdays.'
        ),
        'full_story': (
            'Brian Okello had good KCSE grades but no money to continue to college. For two years he '
            'helped his mother on the family shamba and took any casual job he could find, earning '
            'irregularly and contributing little at home.\n\n'
            'A neighbour told him about the Digital Skills Academy. On his first day he had never '
            'typed on a keyboard. Within three months he was building simple web pages, and by '
            'month five he had landed his first paying client, a local hardware shop that wanted a '
            'catalogue page and a WhatsApp ordering button.\n\n'
            'Today Brian serves several businesses around Kisii town and has started training two '
            'younger cousins. He saves part of every payment through mobile money and plans to '
            'register his own small design studio.'
        ),
        'testimonial_quote': (
            'I used to wake up with nothing to do. Now people call me because their business needs '
            'a website. I did not leave Kisii, and I did not need to.'
        ),
        'is_featured': True,
    },
    {
        'title': 'A hydroponic unit that feeds a family all year',
        'slug': 'mama-grace-nyakoe-hydroponics',
        'beneficiary_name': 'Grace Nyakoe, 46, Bobasi',
        'program': 'climate-smart-agriculture-hydroponics-initiative',
        'before_situation': (
            'Grace farms a very small plot and depended entirely on the rains. In dry months her '
            'kale and tomatoes failed, and she often had to buy vegetables for her five children.'
        ),
        'after_outcome': (
            'With a hydroponic unit and drip irrigation, Grace harvests vegetables all year, feeds '
            'her family from her own plot and sells the surplus at the weekly market.'
        ),
        'full_story': (
            'For years, Grace Nyakoe planted when the rains came and prayed they would last. When '
            'they did not, the family bought vegetables they could barely afford.\n\n'
            'After joining the Climate-Smart Agriculture Initiative, Grace built a hydroponic unit '
            'from locally available materials, learned to manage nutrients and pests, and began '
            'planting in planned cycles. Her first harvest of kale came in five weeks.\n\n'
            'Her yield on the same small plot has risen sharply, and the weekly sale of surplus '
            'vegetables now pays for her children\'s school supplies. Two neighbours have asked '
            'her to help them set up their own units.'
        ),
        'testimonial_quote': (
            'Before, when the rain stopped my farm stopped. Now my vegetables keep growing, and my '
            'children eat from our own land.'
        ),
        'is_featured': True,
    },
    {
        'title': 'First in her family to earn from technology',
        'slug': 'faith-moraa-digital-designer',
        'beneficiary_name': 'Faith Moraa, 19, Keumbu Ward',
        'program': 'youth-digital-skills-web-design-academy',
        'before_situation': (
            'Faith left school when her family could no longer afford fees. With no job prospects '
            'locally, she faced pressure to leave for the city or marry early.'
        ),
        'after_outcome': (
            'Faith completed the academy, now designs graphics and manages social media for small '
            'businesses from home, and contributes to her younger siblings\' school fees.'
        ),
        'full_story': (
            'Faith Moraa was the first in her family to finish secondary school, but there was no '
            'money for further study. Her parents worried about her future, and so did she.\n\n'
            'At the academy, Faith discovered a talent for graphic design. Her teacher encouraged '
            'her to build a portfolio, and she designed posters and menus for a local restaurant as '
            'her live client project.\n\n'
            'Now she earns from design and social media work for several small businesses, working '
            'from home with her parents\' full support. She pays part of her sister\'s school fees '
            'and hopes to study design at university one day.'
        ),
        'testimonial_quote': (
            'My parents used to worry about what would happen to me. Now they show my posters to '
            'the neighbours. I am proud, and so are they.'
        ),
        'is_featured': True,
    },
]

TEAM = [
    {
        'name': 'Daniel Ongera',
        'role': 'Executive Director',
        'member_type': TeamMember.LEADERSHIP,
        'bio': (
            'Born and raised in Kisii County, Daniel leads day-to-day operations, partnerships and '
            'programme quality, drawing on years of community development experience.'
        ),
        'display_order': 1,
    },
    {
        'name': 'Dr. Beatrice Nyanchoka',
        'role': 'Board Chairperson',
        'member_type': TeamMember.BOARD,
        'bio': (
            'Beatrice chairs the governance board and provides oversight on strategy, '
            'accountability and safeguarding, with a background in education and public health.'
        ),
        'display_order': 2,
    },
    {
        'name': 'Samuel Mogaka',
        'role': 'Board Treasurer',
        'member_type': TeamMember.BOARD,
        'bio': (
            'A practising accountant, Samuel oversees financial controls, budgets and the annual '
            'independent audit.'
        ),
        'display_order': 3,
    },
    {
        'name': 'Chief Elijah Nyamweya',
        'role': 'Community Elder & Advisor',
        'member_type': TeamMember.COMMUNITY,
        'bio': (
            'A respected local leader who advises on community needs, helps mobilise families and '
            'ensures our programmes reflect local priorities.'
        ),
        'display_order': 4,
    },
]

DOCUMENTS = [
    {
        'title': 'Annual Impact Report 2024',
        'doc_type': TransparencyDocument.ANNUAL_REPORT,
        'fiscal_year': '2024',
        'summary': 'Programme outcomes, beneficiary numbers, lessons learned and a summary of income and spending for the year.',
        'published_date': date(2025, 3, 31),
        'filename': 'annual-impact-report-2024.pdf',
    },
    {
        'title': 'Audited Financial Statements 2024',
        'doc_type': TransparencyDocument.AUDITED,
        'fiscal_year': '2024',
        'summary': 'Independently audited statement of income, expenditure and financial position.',
        'published_date': date(2025, 5, 15),
        'filename': 'audited-financial-statements-2024.pdf',
    },
    {
        'title': 'Programme Budget & Expenditure 2025',
        'doc_type': TransparencyDocument.BUDGET,
        'fiscal_year': '2025',
        'summary': 'Planned budget and actual expenditure for the Digital Skills Academy and Climate-Smart Agriculture Initiative.',
        'published_date': date(2025, 6, 30),
        'filename': 'programme-budget-expenditure-2025.pdf',
    },
    {
        'title': 'Safeguarding & Anti-Fraud Policy',
        'doc_type': TransparencyDocument.SAFEGUARDING,
        'fiscal_year': '2025',
        'summary': 'How we protect children and young people, handle concerns, and prevent and report fraud and misuse of funds.',
        'published_date': date(2025, 1, 10),
        'filename': 'safeguarding-anti-fraud-policy.pdf',
    },
    {
        'title': 'Certificate of Registration',
        'doc_type': TransparencyDocument.REGISTRATION,
        'fiscal_year': '2021',
        'summary': 'Official certificate confirming our legal registration in Kenya.',
        'published_date': date(2021, 9, 1),
        'filename': 'certificate-of-registration.pdf',
    },
]

HERO_SLIDES = [
    {
        'title': 'Climate-Smart Hydroponics & Smallholder Farming in Kisii',
        'subtitle': 'Equipping rural families to produce year-round harvests, conserve water, and increase household income on plots under a quarter acre.',
        'badge_text': 'Kisii Agricultural Innovation',
        'background_image_url': 'https://images.unsplash.com/photo-1592417817098-8f3d6ef23963?auto=format&fit=crop&w=1920&q=80',
        'primary_button_text': 'Explore Agriculture Initiative',
        'primary_button_url': '/programs/climate-smart-agriculture-hydroponics-initiative/',
        'secondary_button_text': 'Donate Farming Kit',
        'secondary_button_url': '/donate/',
        'display_order': 1,
        'is_active': True,
    },
    {
        'title': 'Youth Coding & Digital Web Design Academy',
        'subtitle': 'Guiding rural youth from their very first keystroke to professional web design client contracts, without leaving their home community.',
        'badge_text': 'Youth Digital Empowerment',
        'background_image_url': 'https://images.unsplash.com/photo-1531482615713-2afd69097998?auto=format&fit=crop&w=1920&q=80',
        'primary_button_text': 'Apply for Web Academy',
        'primary_button_url': '/enrol/',
        'secondary_button_text': 'Fund a Laptop Seat',
        'secondary_button_url': '/donate/',
        'display_order': 2,
        'is_active': True,
    },
    {
        'title': 'Community-Owned Impact & Grassroots Partnerships',
        'subtitle': 'Transparent, audited, and co-designed with local Kisii elders and parents to ensure lasting generational self-reliance.',
        'badge_text': 'Accredited Community Network',
        'background_image_url': 'https://images.unsplash.com/photo-1542601906990-b4d3fb778b09?auto=format&fit=crop&w=1920&q=80',
        'primary_button_text': 'Transparency Hub',
        'primary_button_url': '/transparency/',
        'secondary_button_text': 'Partner with Us',
        'secondary_button_url': '/get-involved/?tab=partner',
        'display_order': 3,
        'is_active': True,
    },
]

SESSION_MEDIA = [
    {
        'title': 'Hydroponic Nursery Installation at Nyaribari Chache',
        'caption': 'Young farmers setting up gravity-fed drip and nutrient reservoir systems with local PVC pipes and bamboo scaffolding.',
        'media_type': SessionMedia.TYPE_PHOTO,
        'program_slug': 'climate-smart-agriculture-hydroponics-initiative',
        'image_url': 'https://images.unsplash.com/photo-1585320806297-9794b3e4eeae?auto=format&fit=crop&w=1200&q=80',
        'session_date': date(2026, 4, 15),
        'location': 'Nyaribari Chache, Kisii County',
        'is_featured_on_home': True,
    },
    {
        'title': 'Web Academy Cohort 3: First Responsive Design Lab',
        'caption': 'Students mastering flexbox layouts and responsive mobile navigation inside our solar-powered community learning centre.',
        'media_type': SessionMedia.TYPE_PHOTO,
        'program_slug': 'youth-digital-skills-web-design-academy',
        'image_url': 'https://images.unsplash.com/photo-1522202176988-66273c2fd55f?auto=format&fit=crop&w=1200&q=80',
        'session_date': date(2026, 5, 2),
        'location': 'Kisii Town Training Centre',
        'is_featured_on_home': True,
    },
    {
        'title': 'Organic Pest Control & Drip Maintenance Workshop',
        'caption': 'Hands-on demonstration of neem extract preparation and drip emitter flushing with local agricultural extension mentors.',
        'media_type': SessionMedia.TYPE_PHOTO,
        'program_slug': 'climate-smart-agriculture-hydroponics-initiative',
        'image_url': 'https://images.unsplash.com/photo-1592417817098-8f3d6ef23963?auto=format&fit=crop&w=1200&q=80',
        'session_date': date(2026, 6, 10),
        'location': 'Bobasi Sub-County, Kisii',
        'is_featured_on_home': True,
    },
    {
        'title': 'Women in Tech Mentorship & Client Pitching Session',
        'caption': 'Female trainees rehearsing real client discovery calls and contract negotiations for local retail stores.',
        'media_type': SessionMedia.TYPE_PHOTO,
        'program_slug': 'youth-digital-skills-web-design-academy',
        'image_url': 'https://images.unsplash.com/photo-1573496359142-b8d87734a5a2?auto=format&fit=crop&w=1200&q=80',
        'session_date': date(2026, 7, 18),
        'location': 'Keumbu Ward, Kisii',
        'is_featured_on_home': True,
    },
    {
        'title': 'Field Demo: Gravity Hydroponic Unit in Action',
        'caption': 'Watch how smallholder families harvest fresh leafy greens in 35 days using 80% less water than open field cultivation.',
        'media_type': SessionMedia.TYPE_VIDEO,
        'program_slug': 'climate-smart-agriculture-hydroponics-initiative',
        'image_url': 'https://images.unsplash.com/photo-1516321318423-f06f85e504b3?auto=format&fit=crop&w=1200&q=80',
        'external_video_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        'session_date': date(2026, 8, 4),
        'location': 'Nyakoe Village, Kisii',
        'is_featured_on_home': True,
    },
    {
        'title': 'Student Web Portfolio Showcase & Graduation Highlights',
        'caption': 'Graduate presentations featuring live client websites built for local schools, agribusinesses, and churches in Kisii County.',
        'media_type': SessionMedia.TYPE_VIDEO,
        'program_slug': 'youth-digital-skills-web-design-academy',
        'image_url': 'https://images.unsplash.com/photo-1517245386807-bb43f82c33c4?auto=format&fit=crop&w=1200&q=80',
        'external_video_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
        'session_date': date(2026, 9, 20),
        'location': 'Kisii Cultural Hall',
        'is_featured_on_home': True,
    },
]


def build_sample_pdf(title, summary):
    def esc(text):
        return text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')

    lines = [
        ('F2', 20, 760, title),
        ('F1', 12, 730, 'OFFICIAL RECORD - Beacons of Hope Network, Kisii County, Kenya.'),
        ('F1', 11, 700, summary[:95]),
        ('F1', 11, 684, summary[95:190]),
    ]
    stream = 'BT\n'
    for font, size, y, text in lines:
        if not text:
            continue
        stream += f'/{font} {size} Tf 1 0 0 1 56 {y} Tm ({esc(text)}) Tj\n'
    stream += 'ET'
    stream_bytes = stream.encode('latin-1', 'replace')

    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R '
        b'/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>',
        b'<< /Length ' + str(len(stream_bytes)).encode() + b' >>\nstream\n' + stream_bytes + b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>',
    ]
    output = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f'{number} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref_start = len(output)
    output += f'xref\n0 {len(objects) + 1}\n'.encode()
    output += b'0000000000 65535 f \n'
    for offset in offsets:
        output += f'{offset:010d} 00000 n \n'.encode()
    output += (
        f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF\n'
    ).encode()
    return bytes(output)


class Command(BaseCommand):
    help = 'Seed database with complete BoHN data, SiteSettings, HeroSlides, SessionMedia, and sample users.'

    @transaction.atomic
    def handle(self, *args, **options):
        # 1. Site Settings (Singleton)
        settings_obj = SiteSettings.get_solo()
        settings_obj.site_name = 'Beacons of Hope Network'
        settings_obj.tagline = 'Equipping Rural Youth & Smallholder Farmers in Kisii'
        settings_obj.mission_statement = (
            'We turn rural youth into skilled earners through digital web skills and climate-smart agriculture, '
            'ensuring young people in Kisii County build sustainable livelihoods right at home.'
        )
        settings_obj.contact_email = 'info@beaconsofhopenetwork.org'
        settings_obj.contact_phone = '+254 700 000 000'
        settings_obj.whatsapp_number = '254700000000'
        settings_obj.office_address = 'Kisii Town, Kisii County, Kenya'
        settings_obj.registration_info = 'Registered Community-Based Organisation, Kisii County, Kenya (Reg: CBO/KSI/2021/0147)'
        settings_obj.show_impact_counter = True
        settings_obj.show_urgent_appeal_banner = True
        settings_obj.urgent_appeal_text = 'Urgent: Support our upcoming Nyaribari Chache youth cohort with refurbished laptops & hydroponic seedlings.'
        settings_obj.smtp_host = 'smtp.gmail.com'
        settings_obj.smtp_port = 587
        settings_obj.smtp_use_tls = True
        settings_obj.default_from_email = 'Beacons of Hope Network <info@beaconsofhopenetwork.org>'
        settings_obj.save()
        self.stdout.write('SiteSettings configured.')

        # 2. Metrics
        for data in METRICS:
            ImpactMetric.objects.update_or_create(title=data['title'], defaults=data)
        self.stdout.write(f'Metrics: {ImpactMetric.objects.count()}')

        # 3. Programs
        programs = {}
        for data in PROGRAMS:
            program, _ = Program.objects.update_or_create(
                slug=data['slug'],
                defaults={k: v for k, v in data.items() if k != 'slug'},
            )
            programs[data['slug']] = program
        self.stdout.write(f'Programmes: {Program.objects.count()}')

        # 4. Stories
        for data in STORIES:
            fields = {k: v for k, v in data.items() if k not in ('slug', 'program')}
            fields['program'] = programs[data['program']]
            ImpactStory.objects.update_or_create(slug=data['slug'], defaults=fields)
        self.stdout.write(f'Impact stories: {ImpactStory.objects.count()}')

        # 5. Team
        for data in TEAM:
            TeamMember.objects.update_or_create(name=data['name'], defaults=data)
        self.stdout.write(f'Team members: {TeamMember.objects.count()}')

        # 6. Documents
        for data in DOCUMENTS:
            fields = {k: v for k, v in data.items() if k not in ('title', 'filename')}
            document, created = TransparencyDocument.objects.update_or_create(
                title=data['title'], defaults=fields,
            )
            if created or not document.file:
                pdf = build_sample_pdf(data['title'], data['summary'])
                document.file.save(data['filename'], ContentFile(pdf), save=True)
        self.stdout.write(f'Transparency documents: {TransparencyDocument.objects.count()}')

        # 7. Hero Slides
        for data in HERO_SLIDES:
            HeroSlide.objects.update_or_create(
                title=data['title'],
                defaults=data,
            )
        self.stdout.write(f'Hero slides: {HeroSlide.objects.count()}')

        # 8. Session Media
        for data in SESSION_MEDIA:
            fields = dict(data)
            prog_slug = fields.pop('program_slug')
            fields['program'] = programs.get(prog_slug)
            SessionMedia.objects.update_or_create(
                title=fields['title'],
                defaults=fields,
            )
        self.stdout.write(f'Session media items: {SessionMedia.objects.count()}')

        # 9. Superuser Admin (admin / Admin1234!)
        admin_user, admin_created = User.objects.get_or_create(
            username='admin',
            defaults={
                'email': 'admin@beaconsofhopenetwork.org',
                'first_name': 'BoHN',
                'last_name': 'Administrator',
                'is_staff': True,
                'is_superuser': True,
            }
        )
        admin_user.set_password('Admin1234!')
        admin_user.is_staff = True
        admin_user.is_superuser = True
        admin_user.save()
        admin_profile = admin_user.profile
        admin_profile.role = UserProfile.ROLE_ADMIN
        admin_profile.approval_status = UserProfile.STATUS_APPROVED
        admin_profile.phone_whatsapp = '254700000000'
        admin_profile.sub_county_ward = 'Kisii Town'
        admin_profile.save()
        self.stdout.write(f"Superuser Admin: admin / Admin1234! ({'created' if admin_created else 'updated'})")

        # 10. Sample Users in Pending and Approved states
        sample_users = [
            {
                'username': 'trainee_kevin',
                'email': 'kevin@example.com',
                'first_name': 'Kevin',
                'last_name': 'Mogaka',
                'password': 'Password123!',
                'role': UserProfile.ROLE_TRAINEE,
                'approval_status': UserProfile.STATUS_PENDING,
                'phone': '254712345678',
                'ward': 'Nyaribari Chache',
                'bio': 'Passionate KCSE graduate eager to learn responsive web design and build digital solutions for Kisii farmers.',
            },
            {
                'username': 'volunteer_sarah',
                'email': 'sarah@example.com',
                'first_name': 'Sarah',
                'last_name': 'Jenkins',
                'password': 'Password123!',
                'role': UserProfile.ROLE_VOLUNTEER,
                'approval_status': UserProfile.STATUS_APPROVED,
                'phone': '+447911123456',
                'ward': 'International / Kisii Guest House',
                'bio': 'University intern from Edinburgh volunteering with climate-smart hydroponics extension projects.',
            },
            {
                'username': 'partner_david',
                'email': 'david@example.com',
                'first_name': 'David',
                'last_name': 'Ochieng',
                'password': 'Password123!',
                'role': UserProfile.ROLE_PARTNER,
                'approval_status': UserProfile.STATUS_APPROVED,
                'phone': '254722334455',
                'ward': 'Kitutu Chache',
                'bio': 'Local community cooperative chair collaborating on bulk market linkages for hydroponic greens.',
            },
        ]

        for s_data in sample_users:
            u, _ = User.objects.get_or_create(
                username=s_data['username'],
                defaults={
                    'email': s_data['email'],
                    'first_name': s_data['first_name'],
                    'last_name': s_data['last_name'],
                }
            )
            u.set_password(s_data['password'])
            u.is_active = (s_data['approval_status'] == UserProfile.STATUS_APPROVED)
            u.save()

            p = u.profile
            p.role = s_data['role']
            p.approval_status = s_data['approval_status']
            p.phone_whatsapp = s_data['phone']
            p.sub_county_ward = s_data['ward']
            p.bio = s_data['bio']
            p.save()

            self.stdout.write(f"Sample User: {u.username} (Role: {p.get_role_display()}, Status: {p.get_approval_status_display()})")

        # 11. Initial Welcome Broadcast Notification
        SystemNotification.objects.get_or_create(
            recipient=None,
            title="Welcome to the New BoHN Interactive Platform",
            defaults={
                'message': 'Welcome to the upgraded Beacons of Hope Network portal. Check out our new interactive session media gallery and live training pathways in Kisii County.',
                'notification_type': SystemNotification.TYPE_INFO,
                'link_url': '/sessions/',
            }
        )

        self.stdout.write(self.style.SUCCESS('All BoHN upgraded seed data and users loaded successfully!'))
