import os
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db.models import Count, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DetailView, ListView

from accounts.mixins import ApprovedUserRequiredMixin
from core.models import SiteSetting
from .models import Album, MediaItem


class GalleryListView(ListView):
    """Public gallery overview displaying curated visual albums with zero N+1 queries."""

    model = Album
    template_name = 'gallery/gallery_list.html'
    context_object_name = 'albums'
    paginate_by = 12

    def get(self, request, *args, **kwargs):
        from core.models import TypedOption
        from core.taxonomy import resolve_redirect_slug_for_scope
        raw_cat = (request.GET.get('category') or '').strip()
        if raw_cat and raw_cat.lower() != 'all':
            new_slug = resolve_redirect_slug_for_scope(TypedOption.SCOPE_GALLERY_CATEGORY, raw_cat)
            if new_slug and new_slug != raw_cat:
                params = request.GET.copy()
                params['category'] = new_slug
                return redirect(f'{request.path}?{params.urlencode()}')
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        from core.models import TypedOption
        from core.taxonomy import build_iexact_filter_q, resolve_filter_values
        visible_photos = MediaItem.objects.filter(
            is_hidden=False, media_type=MediaItem.TYPE_PHOTO
        ).order_by('order', 'id')
        qs = (
            Album.objects.annotate(visible_media_count=Count('items', filter=Q(items__is_hidden=False)))
            .prefetch_related(Prefetch('items', queryset=visible_photos))
            .order_by('order', '-date', '-created_at')
        )
        # Filter by year if requested
        year = self.request.GET.get('year')
        if year and year.isdigit():
            qs = qs.filter(date__year=int(year))
        # Filter by category if requested
        cat = (self.request.GET.get('category') or '').strip()
        if cat and cat.lower() != 'all':
            candidates = resolve_filter_values(TypedOption.SCOPE_GALLERY_CATEGORY, cat)
            if candidates:
                qs = qs.filter(build_iexact_filter_q('category', candidates))
        return qs

    def get_context_data(self, **kwargs):
        from core.models import TypedOption
        from core.taxonomy import get_filter_pills_for_scope, resolve_filter_values
        context = super().get_context_data(**kwargs)
        # Single lightweight query for both year pills and public album category pills (zero N+1)
        year_cat_rows = list(Album.objects.values_list('date', 'category', 'visibility'))
        context['available_years'] = sorted(
            {d.year for d, _, _ in year_cat_rows if d is not None},
            reverse=True,
        )
        context['selected_year'] = self.request.GET.get('year', '')
        raw_cat = (self.request.GET.get('category') or 'all').strip()
        context['current_category'] = raw_cat
        context['current_category_values'] = [
            v.lower() for v in resolve_filter_values(TypedOption.SCOPE_GALLERY_CATEGORY, raw_cat)
        ]
        public_categories = {
            (cat or '').strip()
            for _, cat, vis in year_cat_rows
            if vis == Album.VISIBILITY_PUBLIC and (cat or '').strip()
        }
        context['album_categories'] = get_filter_pills_for_scope(
            TypedOption.SCOPE_GALLERY_CATEGORY,
            None,
            'category',
            raw_values=public_categories,
        )
        return context


class AlbumDetailView(View):
    """
    High-definition presentation of an Album and its photo/video media items.
    Enforces membership access control if visibility is set to Members Only.
    """

    template_name = 'gallery/album_detail.html'

    def get(self, request, slug):
        album = get_object_or_404(Album, slug=slug)

        # Access check for members-only albums
        if album.visibility == Album.VISIBILITY_MEMBERS:
            if not request.user.is_authenticated:
                return render(request, 'gallery/members_gate.html', {
                    'album': album,
                    'reason': 'authentication_required',
                })
            # Check user approval status
            profile = getattr(request.user, 'profile', None)
            if not (request.user.is_superuser or (profile and profile.status == 'approved')):
                return render(request, 'gallery/members_gate.html', {
                    'album': album,
                    'reason': 'approval_required',
                })

        media_items_qs = album.items.filter(is_hidden=False).order_by('order', 'id')
        counts = media_items_qs.aggregate(
            total=Count('id'),
            photos=Count('id', filter=Q(media_type=MediaItem.TYPE_PHOTO)),
            videos=Count('id', filter=Q(media_type=MediaItem.TYPE_VIDEO)),
        )
        paginator = Paginator(media_items_qs, 30)
        paginator._count = counts['total']
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)

        site_settings = SiteSetting.get_solo()

        context = {
            'album': album,
            'page_obj': page_obj,
            'media_items': page_obj.object_list,
            'is_paginated': page_obj.has_other_pages(),
            'site_settings': site_settings,
            'total_count': counts['total'],
            'photos_count': counts['photos'],
            'videos_count': counts['videos'],
        }
        return render(request, self.template_name, context)


def download_media(request, pk):
    """
    Safely stream the original full-resolution photo or video to the user
    if downloading is permitted in SiteSettings.
    """
    item = get_object_or_404(MediaItem, pk=pk)
    site_settings = SiteSetting.get_solo()

    if not site_settings.allow_public_gallery_download and not request.user.is_staff:
        return HttpResponseForbidden("Direct media download has been disabled by administrators.")

    # Check album permission
    if item.album.visibility == Album.VISIBILITY_MEMBERS:
        if not request.user.is_authenticated:
            return HttpResponseForbidden("Login required to download members-only media.")
        profile = getattr(request.user, 'profile', None)
        if not (request.user.is_superuser or (profile and profile.status == 'approved')):
            return HttpResponseForbidden("Approved account required to download members-only media.")

    target_file = item.original_file or item.large_web_file or item.video_file
    if not target_file:
        raise Http404("Media file is no longer available on disk.")

    response = FileResponse(target_file.open('rb'), as_attachment=True, filename=os.path.basename(target_file.name))
    return response
