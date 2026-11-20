from django.urls import path
from . import views

app_name = 'admissions'

urlpatterns = [
    path('apply/', views.TraineeApplyView.as_view(), name='apply'),
    path('apply/success/', views.ApplySuccessView.as_view(), name='apply_success'),
    path('status/', views.ApplicationStatusCheckView.as_view(), name='check_status'),
]

