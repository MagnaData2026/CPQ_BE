from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("quotes", views.QuoteViewSet, basename="quote")

urlpatterns = router.urls
