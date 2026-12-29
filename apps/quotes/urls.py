from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("quotes", views.QuoteViewSet, basename="quote")

urlpatterns = [path("quotes/settings/", views.QuoteSettingsView.as_view(), name="quote-settings"), *router.urls]
