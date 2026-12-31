from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register("followups", views.FollowUpViewSet, basename="followup")

urlpatterns = router.urls
