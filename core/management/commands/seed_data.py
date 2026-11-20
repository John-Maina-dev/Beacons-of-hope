from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Category, Story

CATEGORIES = [
    {
        'name': 'Resilience',
        'slug': 'resilience',
        'description': 'Stories of people who faced hardship and found the strength to keep going.',
    },
    {
        'name': 'Community',
        'slug': 'community',
        'description': 'Stories about neighbors, volunteers, and everyday kindness that brings people together.',
    },
    {
        'name': 'New Beginnings',
        'slug': 'new-beginnings',
        'description': 'Stories of fresh starts, second chances, and the courage to begin again.',
    },
]

STORIES = [
    {
        'title': 'The Garden That Grew Back',
        'slug': 'the-garden-that-grew-back',
        'author': 'Amina Yusuf',
        'category': 'resilience',
        'is_featured': True,
        'summary': (
            'After a storm destroyed her family\'s vegetable garden, Amina thought '
            'the loss was final. Then a single green shoot appeared.'
        ),
        'content': (
            'The storm arrived in the middle of the night. By morning, the garden my mother had tended '
            'for twenty years was a field of mud and broken stalks. I stood at the fence and felt '
            'something inside me collapse along with the tomato vines.\n\n'
            'For weeks I could not look at it. My mother, who had lost far more than I had, simply '
            'put on her gloves each morning and walked out to clear the debris. "You do not argue '
            'with the soil," she told me. "You just begin again."\n\n'
            'One afternoon in early spring, I finally joined her. We raked, we turned the earth, and '
            'we planted whatever seeds the neighbors pressed into our hands. Beans from Mr. Okoye. '
            'Marigolds from the family across the street. Someone left a bag of compost at our gate '
            'with no note at all.\n\n'
            'Then one morning I found a tiny green shoot pushing through the dirt, bent but '
            'determined. I called my mother over and we crouched there together, saying nothing.\n\n'
            'The garden is bigger now than it ever was. When people ask how we recovered, I tell them '
            'what I learned: you do not rebuild everything at once. You plant one seed, and you trust '
            'that the sun will do its part.'
        ),
    },
    {
        'title': 'Forty Meals on Maple Street',
        'slug': 'forty-meals-on-maple-street',
        'author': 'Daniel Brooks',
        'category': 'community',
        'is_featured': True,
        'summary': (
            'It began with one pot of soup for a neighbor recovering from surgery. '
            'Months later, an entire street was cooking for each other.'
        ),
        'content': (
            'When Mrs. Lindqvist came home from the hospital, nobody on Maple Street knew how to '
            'help. We were the kind of neighbors who waved from our cars and nothing more. So I did '
            'the only thing I could think of: I made a big pot of chicken soup and knocked on her '
            'door.\n\n'
            'She cried a little. Then she told me she had not had a hot meal in four days.\n\n'
            'I mentioned it to the family next door, and by the weekend there was a shared '
            'spreadsheet. Someone signed up for Monday, someone else for Tuesday. A retired '
            'carpenter who rarely spoke to anyone volunteered for Thursdays and arrived with '
            'lasagna and a surprisingly good apple pie.\n\n'
            'Mrs. Lindqvist recovered in six weeks. By then we had delivered forty meals, and '
            'something had changed. People lingered on their porches. Kids started playing in the '
            'street again. We held a potluck on the corner, with long tables borrowed from the '
            'church.\n\n'
            'The spreadsheet is still alive. Now it covers new parents, people who are grieving, and '
            'anyone having a rough week. All it took was one pot of soup and a knock on the door.'
        ),
    },
    {
        'title': 'Learning to Read at Sixty-Two',
        'slug': 'learning-to-read-at-sixty-two',
        'author': 'Grace Mwangi',
        'category': 'new-beginnings',
        'is_featured': True,
        'summary': (
            'For six decades Grace hid the fact that she could not read. '
            'A community library class gave her the courage to finally open the book.'
        ),
        'content': (
            'For sixty-two years I kept a secret. I could not read. I memorized bus routes, I '
            'recognized labels by their colors, and I always said I had forgotten my glasses when '
            'someone handed me a form.\n\n'
            'The shame was heavy. I raised three children and ran a small tailoring shop, and still '
            'I felt like a fraud every time a letter arrived.\n\n'
            'Then my granddaughter asked me to read her a bedtime story. I held the book, looked into '
            'her trusting eyes, and made up a story from the pictures. She noticed. Children always '
            'do. "Grandma, that is not what the words say," she whispered, not unkindly.\n\n'
            'That night I decided I was done hiding. The next week I walked into the community '
            'library and asked about adult literacy classes with my heart pounding so hard I could '
            'barely speak.\n\n'
            'My teacher, a patient young woman named Rosa, started with the alphabet. Seven months '
            'later, I read my granddaughter her bedtime story. Every word. We both cried.\n\n'
            'It is never too late to begin. If you are hiding something that makes you feel small, '
            'know that there are people waiting to help you, and they will not judge you at all.'
        ),
    },
    {
        'title': 'The Night Shift Angels',
        'slug': 'the-night-shift-angels',
        'author': 'Priya Natarajan',
        'category': 'community',
        'is_featured': False,
        'summary': (
            'During the longest winter of her life, Priya found comfort in an unexpected place: '
            'the strangers who kept a 24-hour diner open.'
        ),
        'content': (
            'The winter my husband was in the hospital, I could not sleep at home. The silence '
            'in the house was louder than any noise. So I started driving, and one night I found '
            'myself in the parking lot of a diner that never closed.\n\n'
            'The waitress, Carla, did not ask what was wrong. She poured me a coffee and set down a '
            'slice of pie I had not ordered. "On the house," she said. "Nobody should be alone at '
            '3 a.m."\n\n'
            'I came back the next night, and the next. I met the cook, Walter, who sent out '
            'pancakes whenever he thought I looked tired. I met a trucker named Ben who showed me '
            'photos of his daughters. Strangers at first, then something like family.\n\n'
            'My husband came home in March. The first thing we did together was drive to the diner '
            'so I could introduce him to the people who had carried me through.\n\n'
            'Carla hugged him like an old friend. She had never met him, but she knew all about him. '
            'I had talked about him every night.\n\n'
            'Hope sometimes wears an apron and refills your coffee without being asked.'
        ),
    },
    {
        'title': 'From Setback to Startup',
        'slug': 'from-setback-to-startup',
        'author': 'Marcus Chen',
        'category': 'new-beginnings',
        'is_featured': False,
        'summary': (
            'Laid off with a new baby at home, Marcus turned a weekend woodworking hobby '
            'into a business that now employs six neighbors.'
        ),
        'content': (
            'The email arrived on a Tuesday. Eleven years at the same company, gone in two '
            'paragraphs. I drove home in a fog, and when I walked in, my daughter was asleep on '
            'my wife\'s shoulder. She was just four months old. I did not tell them until after '
            'dinner.\n\n'
            'The first month was dark. I sent out applications and heard nothing back. The only '
            'thing that calmed me was the garage, where I had been building small wooden toys for '
            'fun. I made a rocking horse for my daughter and sanded it until my hands ached.\n\n'
            'A friend saw it and asked if I could make one for her nephew. Then her sister wanted '
            'one. Then a shop owner at the weekend market offered me a small table to try selling '
            'a few pieces.\n\n'
            'They sold out in two hours.\n\n'
            'Three years later, I run a small workshop with six employees, all from our '
            'neighborhood, two of whom had also been laid off. We make toys that are built to be '
            'handed down.\n\n'
            'I would not wish that Tuesday on anyone. But I have learned that sometimes the door '
            'closes so you finally notice the one that was open in your own garage.'
        ),
    },
]


class Command(BaseCommand):
    help = 'Populate the database with 3 sample categories and 5 inspiring sample stories.'

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('seed_data is strictly disabled when DEBUG=False. Use "python manage.py seed_initial" instead.')

        categories = {}
        for data in CATEGORIES:
            category, created = Category.objects.update_or_create(
                slug=data['slug'],
                defaults={'name': data['name'], 'description': data['description']},
            )
            categories[data['slug']] = category
            self.stdout.write(f"{'Created' if created else 'Updated'} category: {category.name}")

        for data in STORIES:
            story, created = Story.objects.update_or_create(
                slug=data['slug'],
                defaults={
                    'title': data['title'],
                    'author': data['author'],
                    'category': categories[data['category']],
                    'summary': data['summary'],
                    'content': data['content'],
                    'is_featured': data['is_featured'],
                },
            )
            self.stdout.write(f"{'Created' if created else 'Updated'} story: {story.title}")

        self.stdout.write(self.style.SUCCESS(
            f'Seeding complete: {Category.objects.count()} categories, {Story.objects.count()} stories.'
        ))

