"""Product and variant models for Shopify Admin API."""

from __future__ import annotations

from pydantic import BaseModel, Field

from sudoshop.models.common import Image, MoneyV2


class ProductVariant(BaseModel):
    """A product variant (size, color, etc.)."""

    id: str = ""
    title: str = ""
    sku: str | None = ""
    price: str | None = None
    compare_at_price: str | None = Field(default=None, alias="compareAtPrice")
    inventory_quantity: int = Field(default=0, alias="inventoryQuantity")
    weight: float | None = None
    weight_unit: str | None = Field(default="", alias="weightUnit")
    barcode: str | None = ""
    position: int = 0
    available_for_sale: bool = Field(default=False, alias="availableForSale")

    model_config = {"populate_by_name": True}

    @classmethod
    def from_shopify(cls, node: dict) -> ProductVariant:
        data = dict(node)
        inv_item = data.pop("inventoryItem", None) or {}
        measurement = (inv_item.get("measurement") or {}).get("weight") or {}
        if measurement.get("value") is not None:
            data["weight"] = measurement.get("value")
        if measurement.get("unit"):
            data["weightUnit"] = measurement.get("unit")
        return cls.model_validate(data)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "sku": self.sku,
            "price": self.price or "",
            "compare_at_price": self.compare_at_price or "",
            "inventory_quantity": self.inventory_quantity,
            "weight": self.weight,
            "weight_unit": self.weight_unit,
            "barcode": self.barcode,
            "position": self.position,
            "available_for_sale": self.available_for_sale,
        }


class Product(BaseModel):
    """A Shopify product."""

    id: str = ""
    title: str = ""
    handle: str = ""
    status: str = ""
    vendor: str | None = ""
    product_type: str | None = Field(default="", alias="productType")
    tags: list[str] = Field(default_factory=list)
    total_variants: int = Field(default=0, alias="totalVariants")
    total_inventory: int = Field(default=0, alias="totalInventory")
    description_html: str | None = Field(default="", alias="descriptionHtml")
    created_at: str | None = Field(default="", alias="createdAt")
    updated_at: str | None = Field(default="", alias="updatedAt")
    images: list[Image] = Field(default_factory=list)
    featured_image: Image | None = Field(default=None, alias="featuredImage")
    min_price: MoneyV2 | None = None
    max_price: MoneyV2 | None = None

    model_config = {"populate_by_name": True}

    @classmethod
    def from_shopify(cls, node: dict) -> Product:
        """Parse a product node from GraphQL response.

        Handles nested connections (images.edges), priceRangeV2, and count fields.
        """
        data = dict(node)

        # Flatten images connection
        images_conn = data.get("images")
        if isinstance(images_conn, dict) and "edges" in images_conn:
            data["images"] = [e["node"] for e in images_conn["edges"]]

        # Flatten priceRangeV2 → min_price / max_price
        price_range = data.pop("priceRangeV2", None)
        if price_range:
            data["min_price"] = price_range.get("minVariantPrice")
            data["max_price"] = price_range.get("maxVariantPrice")

        return cls.model_validate(data)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "handle": self.handle,
            "status": self.status,
            "vendor": self.vendor,
            "product_type": self.product_type,
            "tags": ", ".join(self.tags) if self.tags else "",
            "total_variants": self.total_variants,
            "total_inventory": self.total_inventory,
            "min_price": self.min_price.display() if self.min_price else "",
            "max_price": self.max_price.display() if self.max_price else "",
            "price": self.min_price.display() if self.min_price else "",
        }

    def detail(self) -> dict:
        result = self.summary()
        result["description_html"] = self.description_html
        result["created_at"] = self.created_at
        result["updated_at"] = self.updated_at
        result["featured_image"] = self.featured_image.url if self.featured_image else ""
        return result
