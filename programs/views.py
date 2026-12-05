from django.contrib import messages
from django.core.cache import cache
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.generic import DetailView, ListView

from accounts.mixins import admin_required
from core.models import AuditLog, TypedOption
from core.taxonomy import (
    build_iexact_filter_q,
    get_filter_pills_for_scope,
    invalidate_scope_suggestions_cache,
    resolve_filter_values,
)
from .forms import ProgramForm
from .models import Program


def _invalidate_program_caches():
    """Targeted cache invalidation instead of wiping the entire Django cache."""
    invalidate_scope_suggestions_cache(TypedOption.SCOPE_PROGRAM_TRACK)
    cache.delete_many(['home_page_context', 'public_programs_list'])


def _optimize_program_cover_async(program_id: int):
    """Generate sharp web thumbnail for uploaded program cover image in the background without altering original."""
    try:
        from gallery.tasks import enqueue_model_image_variants
        enqueue_model_image_variants('programs', 'Program', program_id)
    except Exception:
        pass


class ProgramListView(ListView):
    model = Program
    template_name = 'programs/program_list.html'
    context_object_name = 'programs'

    def get(self, request, *args, **kwargs):
        from core.taxonomy import resolve_redirect_slug_for_scope
        track = (request.GET.get('track') or '').strip()
        if track and track.lower() != 'all':
            new_slug = resolve_redirect_slug_for_scope(TypedOption.SCOPE_PROGRAM_TRACK, track)
            if new_slug and new_slug != track:
                params = request.GET.copy()
                params['track'] = new_slug
                return redirect(f'{request.path}?{params.urlencode()}')
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = Program.objects.filter(is_active=True).order_by('order', 'title')
        track = (self.request.GET.get('track') or '').strip()
        if track and track.lower() != 'all':
            candidates = resolve_filter_values(TypedOption.SCOPE_PROGRAM_TRACK, track)
            if candidates:
                qs = qs.filter(build_iexact_filter_q('track', candidates))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        active_qs = Program.objects.filter(is_active=True)
        raw_track = (self.request.GET.get('track') or 'all').strip()
        context['current_track'] = raw_track
        context['current_track_values'] = [v.lower() for v in resolve_filter_values(TypedOption.SCOPE_PROGRAM_TRACK, raw_track)]
        context['track_choices'] = get_filter_pills_for_scope(TypedOption.SCOPE_PROGRAM_TRACK, active_qs, 'track')
        context['total_count'] = active_qs.count()
        return context


class ProgramDetailView(DetailView):
    model = Program
    template_name = 'programs/program_detail.html'
    context_object_name = 'program'
    slug_url_kwarg = 'slug'

    def get_queryset(self):
        # Admins can preview inactive programs; public sees active only
        if self.request.user.is_authenticated and (self.request.user.is_staff or self.request.user.is_superuser):
            return Program.objects.all()
        return Program.objects.filter(is_active=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['related_programs'] = (
            Program.objects.filter(is_active=True)
            .exclude(pk=self.object.pk)
            .order_by('order')[:3]
        )
        return context


# ==========================================
# ADMIN DASHBOARD VIEWS
# ==========================================

@admin_required
def dashboard_programs_view(request):
    """Admin dashboard interface for managing training pathways and curriculum."""
    form = ProgramForm()
    open_add_modal = request.GET.get('add') == '1'

    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'create':
            from django.core.exceptions import ValidationError
            from core.storage_utils import consume_direct_upload_for_field
            form = ProgramForm(request.POST, request.FILES)
            direct_cover_key = None
            if not request.FILES.get('cover_image') and (request.POST.get('direct_s3_key__cover_image') or '').strip():
                try:
                    direct_cover_key = consume_direct_upload_for_field(request, 'cover_image', allowed_prefixes=('programs/',))
                except ValidationError as exc:
                    form.add_error('cover_image', ' '.join(exc.messages))
            if form.is_valid():
                program = form.save(commit=False)
                if direct_cover_key and not program.cover_image:
                    program.cover_image.name = direct_cover_key
                program.save()
                _invalidate_program_caches()
                if request.FILES.get('cover_image') or direct_cover_key:
                    _optimize_program_cover_async(program.pk)
                AuditLog.log(
                    'PROGRAM_CREATED',
                    actor=request.user,
                    target_model='Program',
                    target_id=program.pk,
                    details=f'Created program "{program.title}" (is_active={program.is_active}, show_on_home={program.show_on_home})',
                    request=request,
                    new_values={
                        'title': program.title,
                        'track': program.track,
                        'is_active': program.is_active,
                        'show_on_home': program.show_on_home,
                    },
                )
                if program.is_active:
                    messages.success(
                        request,
                        format_html(
                            'Program "{}" saved and now live on the website. '
                            '<a href="{}" target="_blank" rel="noopener" class="underline font-extrabold ml-1">View on website &rarr;</a>',
                            program.title,
                            program.get_absolute_url(),
                        ),
                    )
                else:
                    messages.warning(
                        request,
                        f'Program "{program.title}" was saved as Unpublished (hidden from the public website until you turn on "Published").',
                    )
                return redirect('dashboard:programs')
            else:
                open_add_modal = True
                err_summary = '; '.join(
                    f'{form.fields[f].label if f in form.fields else f}: {", ".join(errs)}'
                    for f, errs in form.errors.items()
                )
                messages.error(request, f'Could not save program — please check: {err_summary}')

    programs = list(Program.objects.all().order_by('order', 'title'))
    total_programs = len(programs)
    total_active = sum(1 for p in programs if p.is_active)

    context = {
        'programs': programs,
        'form': form,
        'open_add_modal': open_add_modal,
        'total_active': total_active,
        'total_programs': total_programs,
    }
    return render(request, 'dashboard/programs.html', context)


@admin_required
def dashboard_program_edit_view(request, program_id):
    """Edit an existing program pathway."""
    program = get_object_or_404(Program, pk=program_id)

    if request.method == 'POST':
        from django.core.exceptions import ValidationError
        from core.storage_utils import consume_direct_upload_for_field
        form = ProgramForm(request.POST, request.FILES, instance=program)
        direct_cover_key = None
        if not request.FILES.get('cover_image') and (request.POST.get('direct_s3_key__cover_image') or '').strip():
            try:
                direct_cover_key = consume_direct_upload_for_field(request, 'cover_image', allowed_prefixes=('programs/',))
            except ValidationError as exc:
                form.add_error('cover_image', ' '.join(exc.messages))
        if form.is_valid():
            program = form.save(commit=False)
            if direct_cover_key and not program.cover_image:
                program.cover_image.name = direct_cover_key
            program.save()
            _invalidate_program_caches()
            if request.FILES.get('cover_image') or direct_cover_key:
                _optimize_program_cover_async(program.pk)
            AuditLog.log(
                'PROGRAM_UPDATED',
                actor=request.user,
                target_model='Program',
                target_id=program.pk,
                details=f'Updated program "{program.title}" (is_active={program.is_active}, show_on_home={program.show_on_home})',
                request=request,
                new_values={
                    'title': program.title,
                    'track': program.track,
                    'is_active': program.is_active,
                    'show_on_home': program.show_on_home,
                },
            )
            if program.is_active:
                messages.success(
                    request,
                    format_html(
                        'Program "{}" saved and now live on the website. '
                        '<a href="{}" target="_blank" rel="noopener" class="underline font-extrabold ml-1">View on website &rarr;</a>',
                        program.title,
                        program.get_absolute_url(),
                    ),
                )
            else:
                messages.warning(
                    request,
                    f'Program "{program.title}" saved as Unpublished (currently hidden from the public website).',
                )
            return redirect('dashboard:programs')
        else:
            err_summary = '; '.join(
                f'{form.fields[f].label if f in form.fields else f}: {", ".join(errs)}'
                for f, errs in form.errors.items()
            )
            messages.error(request, f'Failed to update program — please check: {err_summary}')
    else:
        form = ProgramForm(instance=program)

    context = {
        'program': program,
        'form': form,
    }
    return render(request, 'dashboard/program_edit.html', context)


@admin_required
def dashboard_program_toggle_view(request, program_id):
    """Toggle active/inactive visibility status of a program."""
    if request.method == 'POST':
        program = get_object_or_404(Program, pk=program_id)
        program.is_active = not program.is_active
        program.save(update_fields=['is_active'])
        _invalidate_program_caches()
        AuditLog.log(
            'PROGRAM_VISIBILITY_TOGGLED',
            actor=request.user,
            target_model='Program',
            target_id=program.pk,
            details=f'Toggled program "{program.title}" visibility to is_active={program.is_active}',
            request=request,
        )
        if program.is_active:
            messages.success(
                request,
                format_html(
                    'Program "{}" is now Published and live on the website. '
                    '<a href="{}" target="_blank" rel="noopener" class="underline font-extrabold ml-1">View on website &rarr;</a>',
                    program.title,
                    program.get_absolute_url(),
                ),
            )
        else:
            messages.warning(request, f'Program "{program.title}" is now Unpublished and hidden from the public website.')
    return redirect('dashboard:programs')


@admin_required
def dashboard_program_delete_view(request, program_id):
    """Delete a program."""
    if request.method == 'POST':
        program = get_object_or_404(Program, pk=program_id)
        title = program.title
        program.delete()
        _invalidate_program_caches()
        AuditLog.log(
            'PROGRAM_DELETED',
            actor=request.user,
            target_model='Program',
            target_id=program_id,
            details=f'Deleted program "{title}"',
            request=request,
        )
        messages.success(request, f'Program "{title}" was permanently deleted.')
    return redirect('dashboard:programs')
