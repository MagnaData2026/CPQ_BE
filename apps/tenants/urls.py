from django.urls import include, path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("tenant/members", views.MemberViewSet, basename="member")

urlpatterns = [
    path("plans/", views.PlanListView.as_view(), name="plans"),
    path("tenant/", views.TenantView.as_view(), name="tenant"),
    path("tenant/entitlements/", views.EntitlementsView.as_view(), name="entitlements"),
    path("", include(router.urls)),
]
