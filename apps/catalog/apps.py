from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = "apps.catalog"
    label = "catalog"

    def ready(self) -> None:
        from apps.tenants import entitlements

        from .models import Product

        entitlements.register_usage_counter(entitlements.PRODUCTS, lambda company: Product.objects.filter(company=company).count())
