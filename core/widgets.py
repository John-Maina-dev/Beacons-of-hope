from django import forms
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from core.taxonomy import get_suggestions_for_scope


class TypedComboboxWidget(forms.TextInput):
    """
    Free-typing text input paired with a lightweight accessible combobox + HTML5 datalist.
    Supports picking existing suggestions or typing a brand-new value on desktop & mobile.
    """

    def __init__(self, scope: str, attrs=None, placeholder: str = ''):
        self.scope = scope
        self.placeholder_text = placeholder or 'Select a suggestion or type a new value...'
        super().__init__(attrs=attrs)

    def render(self, name, value, attrs=None, renderer=None):
        final_attrs = self.build_attrs(self.attrs, attrs)
        input_id = final_attrs.get('id') or f'id_{name}'
        input_class = final_attrs.get(
            'class',
            'w-full pl-4 pr-10 py-2.5 rounded-xl border border-slate-300 dark:border-slate-700 '
            'bg-white dark:bg-slate-800 text-slate-900 dark:text-white text-sm focus:ring-2 focus:ring-brand-500',
        )
        # Ensure extra right padding so text does not collide with chevron toggle button
        if 'pr-' not in input_class:
            input_class = f'{input_class} pr-10'
        # Ensure clear dark-mode text & background contrast
        if 'dark:text-white' not in input_class:
            input_class = f'{input_class} text-slate-900 dark:text-white'

        suggestions = get_suggestions_for_scope(self.scope)
        is_required = bool(final_attrs.get('required', self.is_required))
        max_len = final_attrs.get('maxlength', 100)
        placeholder = final_attrs.get('placeholder', self.placeholder_text)

        html = render_to_string(
            'partials/_typed_combobox_widget.html',
            {
                'field_name': name,
                'input_id': input_id,
                'datalist_id': f'dl_{input_id}',
                'value': '' if value is None else str(value),
                'input_class': input_class,
                'placeholder': placeholder,
                'maxlength': max_len,
                'required': is_required,
                'suggestions': suggestions,
                'scope': self.scope,
            },
        )
        return mark_safe(html)
