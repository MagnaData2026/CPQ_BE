from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from apps.core.views import LiveView, ReadyView

handler404 = "apps.core.views.not_found"

urlpatterns = [
    path("healthz", LiveView.as_view(), name="health-live"),
    path("readyz", ReadyView.as_view(), name="health-ready"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    path("api/v1/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.tenants.urls")),
    path("api/v1/", include("apps.mailboxes.urls")),
    path("api/v1/", include("apps.quotes.urls")),
    path("api/v1/", include("apps.catalog.urls")),
    path("api/v1/", include("apps.ai.urls")),
    path("api/v1/", include("apps.followups.urls")),
    # The admin lives on a configurable, non-default path (ADMIN_URL) and is further
    # protected by django-axes lockout. Put it behind a VPN/IP allowlist at the edge.
    path(settings.ADMIN_URL, admin.site.urls),
]
