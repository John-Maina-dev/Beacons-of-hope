from django.urls import path
from . import views

app_name = 'partnerships'

urlpatterns = [
    path('', views.PartnershipShowcaseView.as_view(), name='list'),
    path('proposal/success/', views.ProposalSuccessView.as_view(), name='proposal_success'),
]

