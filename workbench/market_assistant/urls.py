from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="market-assistant"),
    path("api/", views.index, {"api":True}),
    path("api/<str:pk>/", views.show, {"api":True}),
    path("api/<str:pk>/discover/", views.handoff, {"api":True}),
    path("api/<str:pk>/outcomes/", views.outcome, {"api":True}),
    path("<str:pk>/", views.show),
    path("<str:pk>/outcomes/", views.outcome),
    path("<str:pk>/handoff/quote/", views.quote_prefill),
    path("<str:pk>/handoff/", views.handoff),
]
