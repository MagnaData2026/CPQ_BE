from decimal import Decimal

from rest_framework import serializers

from .models import Product

PRICE = {"max_digits": 10, "decimal_places": 2, "min_value": Decimal("0")}


class ProductSerializer(serializers.ModelSerializer):
    price = serializers.DecimalField(**PRICE)
    min_price = serializers.DecimalField(required=False, allow_null=True, **PRICE)
    cost = serializers.DecimalField(required=False, allow_null=True, **PRICE)

    class Meta:
        model = Product
        fields = ["id", "sku", "name", "description", "unit", "price", "min_price", "cost"]

    def to_internal_value(self, data):
        data = {k: v for k, v in data.items()}
        for name in ("min_price", "cost"):
            if data.get(name) == "":
                data[name] = None
        return super().to_internal_value(data)

    def validate(self, attrs):
        price = attrs.get("price", getattr(self.instance, "price", None))
        floor = attrs.get("min_price", getattr(self.instance, "min_price", None))
        if floor is not None and floor > price:
            raise serializers.ValidationError({"min_price": "The minimum price cannot be above the price."})
        sku = attrs.get("sku")
        rows = Product.objects.for_company(self.context["request"].tenant)
        if self.instance:
            rows = rows.exclude(pk=self.instance.pk)
        if sku and not self.context.get("upsert") and rows.filter(sku=sku).exists():
            raise serializers.ValidationError({"sku": "Another product already uses this SKU."})
        return attrs


class ImportSerializer(serializers.Serializer):
    csv = serializers.CharField(max_length=1_000_000, trim_whitespace=False)
