from django.core.management.base import BaseCommand
from django.db.models import Q

from core.models import HeroSlide, TeamMember, Testimonial
from gallery.models import Album, MediaItem
from gallery.services import build_media_item_variants, build_model_image_variants
from programs.models import Program


class Command(BaseCommand):
    help = (
        'Safely generate missing web/thumbnail image variants for existing HeroSlides, '
        'TeamMembers, Testimonials, Albums, Programs, and MediaItems without modifying or deleting originals. '
        'Defaults to --dry-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Generate missing image variants.')
        parser.add_argument('--dry-run', action='store_true', help='Report what would be optimized without writing files.')

    def handle(self, *args, **options):
        apply_mode = bool(options.get('apply'))
        mode_label = 'APPLY MODE' if apply_mode else 'DRY-RUN MODE (no files modified)'
        self.stdout.write(f'=== Existing Media Optimization [{mode_label}] ===')

        plan = [
            ('core', 'HeroSlide', HeroSlide.objects.exclude(image='').exclude(image__isnull=True).filter(Q(image_web='') | Q(image_web__isnull=True) | Q(image_thumb='') | Q(image_thumb__isnull=True))),
            ('core', 'TeamMember', TeamMember.objects.exclude(photo='').exclude(photo__isnull=True).filter(Q(photo_thumb='') | Q(photo_thumb__isnull=True))),
            ('core', 'Testimonial', Testimonial.objects.exclude(author_photo='').exclude(author_photo__isnull=True).filter(Q(photo_thumb='') | Q(photo_thumb__isnull=True))),
            ('gallery', 'Album', Album.objects.exclude(cover_image='').exclude(cover_image__isnull=True).filter(Q(cover_thumb='') | Q(cover_thumb__isnull=True))),
            ('programs', 'Program', Program.objects.exclude(cover_image='').exclude(cover_image__isnull=True).filter(Q(cover_thumb='') | Q(cover_thumb__isnull=True))),
        ]

        total_found = 0
        total_built = 0
        for app_label, model_name, qs in plan:
            pks = list(qs.values_list('pk', flat=True))
            total_found += len(pks)
            self.stdout.write(f'  {app_label}.{model_name}: {len(pks)} record(s) missing optimized web/thumb variants')
            if apply_mode:
                for pk in pks:
                    if build_model_image_variants(app_label, model_name, pk):
                        total_built += 1

        media_qs = MediaItem.objects.filter(
            media_type=MediaItem.TYPE_PHOTO,
        ).exclude(original_file='').exclude(original_file__isnull=True).filter(
            Q(large_web_file='') | Q(large_web_file__isnull=True)
            | Q(medium_file='') | Q(medium_file__isnull=True)
            | Q(thumbnail_file='') | Q(thumbnail_file__isnull=True)
        )
        media_pks = list(media_qs.values_list('pk', flat=True))
        total_found += len(media_pks)
        self.stdout.write(f'  gallery.MediaItem: {len(media_pks)} photo(s) missing variants')
        if apply_mode:
            for pk in media_pks:
                if build_media_item_variants(pk):
                    total_built += 1

        if apply_mode:
            self.stdout.write(self.style.SUCCESS(f'[APPLIED] Generated crisp variants for {total_built}/{total_found} record(s). All originals preserved untouched.'))
        else:
            self.stdout.write(f'[DRY-RUN] Found {total_found} record(s) ready for non-destructive optimization. Run with --apply to execute.')
