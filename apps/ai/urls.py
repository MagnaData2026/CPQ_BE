from django.urls import path

from . import views

urlpatterns = [
    path("inbox/<uuid:pk>/draft-quote/", views.MessageDraftView.as_view(), name="inbox-draft-quote"),
    path("quotes/<uuid:pk>/ai-notes/", views.QuoteAiNotesView.as_view(), name="quote-ai-notes"),
]
