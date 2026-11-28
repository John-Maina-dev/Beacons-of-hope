from django import forms

from .models import StorySubmission

INPUT_CLASSES = (
    'block w-full rounded-2xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800/80 '
    'px-4 py-2.5 text-slate-800 dark:text-white placeholder-slate-400 shadow-sm '
    'focus:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500/30 transition-colors'
)


class StorySubmissionForm(forms.ModelForm):
    # Honeypot: hidden from people, but bots tend to fill it in.
    website = forms.CharField(required=False, widget=forms.TextInput(attrs={
        'tabindex': '-1',
        'autocomplete': 'off',
    }))

    class Meta:
        model = StorySubmission
        fields = ['name', 'email', 'title', 'category', 'summary', 'content', 'cover_image']
        widgets = {
            'summary': forms.Textarea(attrs={'rows': 3, 'maxlength': 300}),
            'content': forms.Textarea(attrs={'rows': 12}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == 'website':
                continue
            if name == 'cover_image':
                field.widget.attrs['class'] = (
                    'block w-full text-sm text-slate-600 file:mr-4 file:rounded-full file:border-0 '
                    'file:bg-teal-50 file:px-4 file:py-2 file:font-semibold file:text-teal-700 '
                    'hover:file:bg-teal-100'
                )
            else:
                field.widget.attrs['class'] = INPUT_CLASSES
        self.fields['category'].empty_label = 'Choose a category (optional)'
        self.fields['category'].required = False
        from django.db.models import Case, When
        from core.models import Category
        from core.taxonomy import get_active_story_categories_ordered
        ordered_cats = get_active_story_categories_ordered(only_with_published_stories=False)
        if ordered_cats:
            order_ids = [c.pk for c in ordered_cats]
            preserved = Case(*[When(pk=pk, then=pos) for pos, pk in enumerate(order_ids)])
            self.fields['category'].queryset = Category.objects.filter(pk__in=order_ids).order_by(preserved)
        else:
            self.fields['category'].queryset = Category.objects.none()

    def clean_website(self):
        if self.cleaned_data.get('website'):
            raise forms.ValidationError('Spam detected.')
        return ''
