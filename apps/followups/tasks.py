from celery import shared_task

from apps.tenants.models import Company

from . import services


@shared_task
def run_followups() -> int:
    for company in Company.objects.select_related("plan"):
        if company.is_active:
            services.refresh(company)
    return services.draft_due()
