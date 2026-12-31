import csv
import io

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.tenants import entitlements
from apps.tenants.models import Company
from apps.tenants.permissions import IsSalesOrAbove, IsTenantMember, TenantScopedViewSetMixin
from apps.tenants.roles import Role, at_least

from .models import Product
from .serializers import ImportSerializer, ProductSerializer

COLUMNS = {"sku", "name", "description", "unit", "price", "min_price", "cost", "category", "currency"}
# Other headings people use, after lower-casing and turning spaces into underscores.
ALIASES = {
    "product_id": "sku",
    "product_code": "sku",
    "item_code": "sku",
    "product_name": "name",
    "item_name": "name",
    "minimum_selling_price": "min_price",
    "minimum_price": "min_price",
}


def _column(heading: str) -> str:
    key = "_".join((heading or "").strip().lower().split())
    return ALIASES.get(key, key)


@extend_schema(tags=["products"])
class ProductViewSet(TenantScopedViewSetMixin, viewsets.ModelViewSet):
    """The company's item list. Members read; sales and above write."""

    queryset = Product.objects.all()
    serializer_class = ProductSerializer
    pagination_class = None
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_permissions(self):
        return [IsTenantMember()] if self.action in {"list", "retrieve"} else [IsSalesOrAbove()]

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        membership = getattr(self.request, "membership", None)
        if not (membership and at_least(membership.role, Role.SALES)):  # floor prices and costs are internal
            fields = getattr(serializer, "child", serializer).fields
            fields.pop("min_price", None)
            fields.pop("cost", None)
        return serializer

    @transaction.atomic
    def perform_create(self, serializer):
        company = self.request.tenant
        Company.objects.select_for_update().get(pk=company.pk)  # so parallel adds cannot pass the plan limit
        entitlements.ensure_within_limit(company, entitlements.PRODUCTS)
        serializer.save(company=company)

    @extend_schema(request=ImportSerializer, responses={200: dict})
    @action(detail=False, methods=["post"], url_path="import")
    @transaction.atomic
    def import_csv(self, request):
        """Add or update items (matched by SKU) from CSV text. All rows are saved, or none."""
        data = ImportSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        reader = csv.DictReader(io.StringIO(data.validated_data["csv"].lstrip("\ufeff")))
        headers = {_column(h) for h in reader.fieldnames or []}
        if not {"sku", "name", "price"} <= headers:
            raise serializers.ValidationError({"csv": "The first row must name the columns, including sku, name and price."})
        company = request.tenant
        Company.objects.select_for_update().get(pk=company.pk)
        existing = {p.sku: p for p in Product.objects.for_company(company)}
        created = updated = 0
        for number, raw in enumerate(reader, start=2):
            row = {_column(k): v.strip() for k, v in raw.items() if isinstance(v, str)}
            row = {k: v for k, v in row.items() if k in COLUMNS}
            if not any(row.values()):
                continue
            currency, category = row.pop("currency", "").upper(), row.pop("category", "")
            if currency and currency != company.currency:
                message = f"Row {number}: the price is in {currency}, but your company currency is {company.currency}."
                raise serializers.ValidationError({"csv": message})
            for key in ("price", "min_price", "cost"):
                if key in row:
                    row[key] = row[key].replace(",", "").lstrip("$€£₹ ")
            current = existing.get(row.get("sku"))
            if category and not row.get("description") and not (current and current.description):
                row["description"] = category[:500]  # helps the AI match
            item = ProductSerializer(current, data=row, context={"request": request, "upsert": True})
            if not item.is_valid():
                message = "; ".join(f"{k}: {v[0]}" for k, v in item.errors.items())
                raise serializers.ValidationError({"csv": f"Row {number}: {message}"})
            existing[row["sku"]] = item.save(company=company)
            created, updated = created + (current is None), updated + (current is not None)
        if created:
            entitlements.ensure_within_limit(company, entitlements.PRODUCTS, adding=0)
        return Response({"created": created, "updated": updated})
