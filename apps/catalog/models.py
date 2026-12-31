import uuid

from django.db import models

from apps.tenants.models import TenantOwnedModel


class Product(TenantOwnedModel):
    """An item the company sells. ``price`` is the list (highest) price and ``min_price`` the lowest it may be quoted at."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sku = models.CharField(max_length=60)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=500, blank=True)  # other names customers use: helps matching
    unit = models.CharField(max_length=20, blank=True, default="pcs")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    min_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)  # empty: never discounted
    cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "sku"], name="uniq_product_sku_per_company")]

    def __str__(self) -> str:
        return f"{self.sku} {self.name}"

    @property
    def floor_price(self):
        return self.price if self.min_price is None else self.min_price
