from django.urls import include, path
from rest_framework.routers import SimpleRouter

from . import views, webhooks

router = SimpleRouter()
router.register("mailboxes", views.MailboxViewSet, basename="mailbox")

urlpatterns = [
    path("inbox/", views.InboxView.as_view(), name="inbox"),
    path("inbox/<uuid:pk>/", views.InboxMessageView.as_view(), name="inbox-message"),
    path("inbox/<uuid:pk>/conversation/", views.ConversationView.as_view(), name="inbox-conversation"),
    path("mailboxes/providers/", views.ProviderListView.as_view(), name="mailbox-providers"),
    path("mailboxes/providers/<str:provider>/", views.ProviderDetailView.as_view(), name="mailbox-provider"),
    path("mailboxes/oauth/start/", views.OAuthStartView.as_view(), name="mailbox-oauth-start"),
    path("mailboxes/oauth/callback/", views.OAuthCallbackView.as_view(), name="mailbox-oauth-callback"),
    path("webhooks/gmail/", webhooks.GmailWebhookView.as_view(), name="webhook-gmail"),
    path("webhooks/outlook/", webhooks.OutlookWebhookView.as_view(), name="webhook-outlook"),
    path("webhooks/outlook/lifecycle/", webhooks.OutlookLifecycleView.as_view(), name="webhook-outlook-lifecycle"),
    path("", include(router.urls)),
]
