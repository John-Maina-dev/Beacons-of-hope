from django.urls import path
from . import views

app_name = 'volunteers'

urlpatterns = [
    path('', views.VolunteerListView.as_view(), name='list'),
    path('apply/', views.VolunteerApplyView.as_view(), name='apply'),
    path('apply/success/', views.VolunteerSuccessView.as_view(), name='apply_success'),
    path('<slug:slug>/', views.VolunteerOpportunityDetailView.as_view(), name='detail'),
]

