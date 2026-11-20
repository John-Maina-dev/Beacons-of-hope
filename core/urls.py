from django.urls import path
from donations.views import DonateView, FinancialTransparencyView
from partnerships.views import PartnershipShowcaseView
from programs.views import ProgramListView
from . import views

urlpatterns = [
    path('', views.HomeView.as_view(), name='home'),
    path('about/', views.AboutView.as_view(), name='about'),
    path('programs/', ProgramListView.as_view(), name='programs'),
    path('gallery/', views.GalleryView.as_view(), name='gallery'),
    path('news/', views.NewsView.as_view(), name='news'),
    path('contact/', views.ContactView.as_view(), name='contact'),
    path('donate/', DonateView.as_view(), name='donate'),
    path('transparency/', FinancialTransparencyView.as_view(), name='transparency'),
    path('partners/', PartnershipShowcaseView.as_view(), name='partners'),
    path('stories/', views.StoryListView.as_view(), name='story_list'),
    path('stories/<slug:slug>/', views.StoryDetailView.as_view(), name='story_detail'),
    path('submit/', views.StorySubmitView.as_view(), name='story_submit'),
    path('newsletter/subscribe/', views.NewsletterSubscribeView.as_view(), name='newsletter_subscribe'),
    path('stop-impersonation/', views.stop_impersonating_view, name='stop_impersonating'),
]
