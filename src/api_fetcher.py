"""Amazon Product Advertising API (PA-API 5.0) / Selling Partner API integration.

Primary data source with scraping fallback. Supports both PA-API 5.0 (Product Advertising)
and SP-API (Selling Partner API) depending on credentials provided.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlencode

import httpx

from .config import Config
from .models import ProductData
from .utils import log

# --------------------------------------------------------------------- constants
PAAPI_HOST = "webservices.amazon.in"  # India marketplace
PAAPI_PATH = "/paapi5/getitems"
PAAPI_VERSION = "2024-01-01"

# SP-API endpoints (if using Selling Partner API)
SPAPI_BASE = "https://sellingpartnerapi-fe.amazon.com"
SPAPI_CATALOG_ITEMS = "/catalog/2022-04-01/items"

# --------------------------------------------------------------------- exceptions


class APICredentialsError(RuntimeError):
    """Invalid or missing API credentials."""


class APIRateLimitError(RuntimeError):
    """API rate limit exceeded."""


class APIResponseError(RuntimeError):
    """API returned an error response."""


class ProductNotFoundError(RuntimeError):
    """Product not found in API response."""


# --------------------------------------------------------------------- data classes


@dataclass
class PAAPICredentials:
    """PA-API 5.0 credentials."""
    access_key: str
    secret_key: str
    associate_tag: str
    marketplace: str = "IN"  # India marketplace


@dataclass
class SPAPICredentials:
    """SP-API credentials (LWA-based OAuth)."""
    client_id: str
    client_secret: str
    refresh_token: str
    marketplace_id: str = "A21TJRUUN4KGV"  # India marketplace ID
    region: str = "eu"  # or 'na', 'fe'


# --------------------------------------------------------------------- credential loading


def load_paapi_credentials(cfg: Config) -> Optional[PAAPICredentials]:
    """Load PA-API credentials from config or environment."""
    # Priority: config.yaml > environment variables
    access_key = (
        cfg.get("amazon.paapi.access_key")
        or os.environ.get("PAAPI_ACCESS_KEY")
    )
    secret_key = (
        cfg.get("amazon.paapi.secret_key")
        or os.environ.get("PAAPI_SECRET_KEY")
    )
    associate_tag = (
        cfg.get("amazon.paapi.associate_tag")
        or os.environ.get("PAAPI_ASSOCIATE_TAG")
    )

    if not all([access_key, secret_key, associate_tag]):
        return None

    return PAAPICredentials(
        access_key=access_key,
        secret_key=secret_key,
        associate_tag=associate_tag,
        marketplace=cfg.get("amazon.paapi.marketplace", "IN"),
    )


def load_spapi_credentials(cfg: Config) -> Optional[SPAPICredentials]:
    """Load SP-API credentials from config or environment."""
    client_id = cfg.get("amazon.spapi.client_id") or os.environ.get("SPAPI_CLIENT_ID")
    client_secret = cfg.get("amazon.spapi.client_secret") or os.environ.get("SPAPI_CLIENT_SECRET")
    refresh_token = cfg.get("amazon.spapi.refresh_token") or os.environ.get("SPAPI_REFRESH_TOKEN")

    if not all([client_id, client_secret, refresh_token]):
        return None

    return SPAPICredentials(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        marketplace_id=cfg.get("amazon.spapi.marketplace_id", "A21TJRUUN4KGV"),
        region=cfg.get("amazon.spapi.region", "eu"),
    )


# --------------------------------------------------------------------- PA-API 5.0 client


class PAAPIClient:
    """Amazon Product Advertising API 5.0 client."""

    def __init__(self, creds: PAAPICredentials, timeout: float = 30.0):
        self.creds = creds
        self.timeout = timeout
        self._client = httpx.AsyncClient(timeout=timeout)

    async def close(self):
        await self._client.aclose()

    def _sign_request(self, method: str, uri: str, query: str, payload: str) -> dict[str, str]:
        """Sign request using AWS Signature Version 4."""
        # AWS SigV4 signing
        algorithm = "AWS4-HMAC-SHA256"
        amz_date = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        date_stamp = time.strftime("%Y%m%d", time.gmtime())

        # Canonical request
        canonical_uri = "/paapi5/getitems"
        canonical_querystring = ""
        canonical_headers = f"content-type:application/json\nhost:webservices.amazon.in\nx-amz-date:{amz_date}\n"
        signed_headers = "content-type;host;x-amz-date"
        payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()

        canonical_request = f"{method}\n{canonical_uri}\n{canonical_querystring}\n{canonical_headers}\n{signed_headers}\n{payload_hash}"

        # String to sign
        credential_scope = f"{date_stamp}/us-east-1/ProductAdvertisingAPI/aws4_request"
        string_to_sign = f"{algorithm}\n{amz_date}\n{credential_scope}\n{hashlib.sha256(canonical_request.encode()).hexdigest()}"

        # Calculate signature
        k_date = hmac.new(f"AWS4{self.creds.secret_key}".encode(), date_stamp.encode(), hashlib.sha256).digest()
        k_region = hmac.new(k_date, b"us-east-1", hashlib.sha256).digest()
        k_service = hmac.new(k_region, b"ProductAdvertisingAPI", hashlib.sha256).digest()
        k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
        signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()

        authorization = (
            f"{algorithm} Credential={self.creds.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        return {
            "Content-Type": "application/json",
            "Host": "webservices.amazon.in",
            "X-Amz-Date": amz_date,
            "Authorization": authorization,
        }

    async def get_items(self, asins: list[str]) -> list[dict[str, Any]]:
        """Fetch product data for multiple ASINs using GetItems operation."""
        if not asins:
            return []

        # PA-API 5.0 GetItems request
        payload = {
            "ItemIds": asins,
            "Resources": [
                "Images.Primary.Large",
                "Images.Variants.Large",
                "ItemInfo.Title",
                "Images.Primary.Medium",
                "Images.Variants.Medium",
                "ItemInfo.ByLineInfo",
                "ItemInfo.Features",
                "ItemInfo.ProductInfo",
                "ItemInfo.Classifications",
                "ItemInfo.ManufactureInfo",
                "Offers.Listings.Price",
                "Offers.Listings.Availability",
                "ItemInfo.ExternalIds",
                "ParentASIN",
                "VariationSummary",
            ],
            "PartnerTag": self.creds.associate_tag,
            "PartnerType": "Associates",
            "Marketplace": "www.amazon.in",
        }

        headers = self._sign_request("POST", "/paapi5/getitems", "", json.dumps(payload))

        response = await self._client.post(
            "https://webservices.amazon.in/paapi5/getitems",
            headers=headers,
            json=payload,
        )

        if response.status_code == 429:
            raise APIRateLimitError("PA-API rate limit exceeded")

        if response.status_code != 200:
            raise APIResponseError(f"PA-API error {response.status_code}: {response.text}")

        data = response.json()
        return data.get("ItemsResult", {}).get("Items", [])


# --------------------------------------------------------------------- SP-API client (simplified)


class SPAPIClient:
    """Amazon Selling Partner API client (simplified for catalog items)."""

    def __init__(self, creds: SPAPICredentials, timeout: float = 30.0):
        self.creds = creds
        self.timeout = timeout
        self._client = httpx.AsyncClient(timeout=timeout)
        self._access_token: Optional[str] = None
        self._token_expires: float = 0

    async def close(self):
        await self._client.aclose()

    async def _get_access_token(self) -> str:
        """Get LWA access token using refresh token."""
        if self._access_token and time.time() < self._token_expires - 60:
            return self._access_token

        data = {
            "grant_type": "refresh_token",
            "refresh_token": self.creds.refresh_token,
            "client_id": self.creds.client_id,
            "client_secret": self.creds.client_secret,
        }

        response = await self._client.post(
            "https://api.amazon.com/auth/o2/token",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

        if response.status_code != 200:
            raise APICredentialsError(f"Failed to get access token: {response.text}")

        data = response.json()
        self._access_token = data["access_token"]
        self._token_expires = time.time() + data["expires_in"]
        return self._access_token

    async def get_catalog_items(self, asins: list[str]) -> list[dict[str, Any]]:
        """Fetch catalog items by ASIN using SP-API Catalog Items API."""
        if not asins:
            return []

        access_token = await self._get_access_token()

        # SP-API allows batch get for catalog items (up to 20 ASINs)
        results = []
        for i in range(0, len(asins), 20):
            batch = asins[i:i + 20]
            asin_params = ",".join(batch)

            response = await self._client.get(
                f"{SPAPI_BASE}{SPAPI_CATALOG_ITEMS}",
                params={
                    "marketplaceIds": self.creds.marketplace_id,
                    "asins": asin_params,
                    "includedData": "attributes,summaries,images,classifications,dimensions,identifiers,productTypes",
                },
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": "application/json",
                },
            )

            if response.status_code == 429:
                raise APIRateLimitError("SP-API rate limit exceeded")

            if response.status_code != 200:
                raise APIResponseError(f"SP-API error {response.status_code}: {response.text}")

            data = response.json()
            results.extend(data.get("items", []))

        return results


# --------------------------------------------------------------------- unified fetcher


class APIFetcher:
    """Unified product data fetcher with API primary and scraping fallback."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.paapi_creds = load_paapi_credentials(cfg)
        self.spapi_creds = load_spapi_credentials(cfg)
        self.paapi_client: Optional[PAAPIClient] = None
        self.spapi_client: Optional[SPAPIClient] = None

    async def __aenter__(self):
        if self.paapi_creds:
            self.paapi_client = PAAPIClient(self.paapi_creds)
        if self.spapi_creds:
            self.spapi_client = SPAPIClient(self.spapi_creds)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.paapi_client:
            await self.paapi_client.close()
        if self.spapi_client:
            await self.spapi_client.close()

    async def fetch_products(self, asins: list[str]) -> dict[str, ProductData]:
        """Fetch product data for ASINs, trying API first then scraping fallback."""
        if not asins:
            return {}

        results: dict[str, ProductData] = {}
        remaining_asins = list(asins)

        # Try PA-API first
        if self.paapi_client and remaining_asins:
            try:
                log.info("Fetching %d ASINs via PA-API", len(remaining_asins))
                items = await self.paapi_client.get_items(remaining_asins)
                for item in items:
                    asin = item.get("ASIN")
                    if asin and asin in remaining_asins:
                        product = self._paapi_item_to_product(item)
                        if product:
                            results[asin] = product
                            remaining_asins.remove(asin)
                log.info("PA-API fetched %d/%d products", len(results), len(asins))
            except (APIRateLimitError, APIResponseError, APICredentialsError) as exc:
                log.warning("PA-API failed, falling back to scraping: %s", exc)

        # Try SP-API if PA-API failed
        if self.spapi_client and remaining_asins:
            try:
                log.info("Fetching %d ASINs via SP-API", len(remaining_asins))
                items = await self.spapi_client.get_catalog_items(remaining_asins)
                for item in items:
                    asin = item.get("asin") or item.get("asin")
                    if asin and asin in remaining_asins:
                        product = self._spapi_item_to_product(item)
                        if product:
                            results[asin] = product
                            remaining_asins.remove(asin)
                log.info("SP-API fetched %d/%d products", len(results), len(asins))
            except (APIRateLimitError, APIResponseError, APICredentialsError) as exc:
                log.warning("SP-API failed, falling back to scraping: %s", exc)

        # Fallback to scraping for remaining ASINs
        if remaining_asins:
            log.info("Scraping %d remaining ASINs", len(remaining_asins))
            from .scraper import scrape_many
            scraped = scrape_many(remaining_asins, self.cfg)
            results.update(scraped)

        return results

    def _paapi_item_to_product(self, item: dict[str, Any]) -> Optional[ProductData]:
        """Convert PA-API item to ProductData."""
        try:
            asin = item.get("ASIN")
            if not asin:
                return None

            item_info = item.get("ItemInfo", {})
            images = item.get("Images", {})
            offers = item.get("Offers", {})

            # Extract images
            image_urls = []
            primary_image = images.get("Primary", {}).get("Large", {}).get("URL")
            if primary_image:
                image_urls.append(primary_image)
            for variant in images.get("Variants", []):
                url = variant.get("Large", {}).get("URL")
                if url:
                    image_urls.append(url)

            # Extract attributes
            attributes = {}
            product_info = item_info.get("ProductInfo", {})
            for key, value in product_info.items():
                if isinstance(value, dict) and "DisplayValue" in value:
                    attributes[key] = value["DisplayValue"]

            # Extract bullets/features
            features = item_info.get("Features", {}).get("DisplayValues", [])
            bullets = [f for f in features if f][:10]

            # Extract product info
            title_info = item_info.get("Title", {})
            title = title_info.get("DisplayValue", "") if isinstance(title_info, dict) else str(title_info)

            byline_info = item_info.get("ByLineInfo", {})
            brand = ""
            if isinstance(byline_info, dict):
                brand = byline_info.get("Brand", {}).get("DisplayValue", "")

            # Price
            price = ""
            listings = offers.get("Listings", [])
            if listings:
                price_info = listings[0].get("Price", {})
                if price_info:
                    price = f"{price_info.get('DisplayAmount', '')} {price_info.get('Currency', '')}".strip()

            # Availability
            availability = ""
            if listings:
                avail = listings[0].get("Availability", {})
                if isinstance(avail, dict):
                    availability = avail.get("Message", "") or avail.get("Type", "")

            return ProductData(
                asin=asin,
                domain="amazon.in",
                url=f"https://www.amazon.in/dp/{asin}",
                title=title,
                brand=brand,
                category="",  # PA-API doesn't always provide category
                price=price,
                rating="",
                reviews="",
                availability=availability,
                bullets=bullets,
                attributes=attributes,
                variants=[],
                aplus_text="",
                image_urls=image_urls[:12],
                scraped_at=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                scrape_status="ok",
                scrape_error="",
            )
        except Exception as exc:
            log.warning("Failed to parse PA-API item: %s", exc)
            return None

    def _spapi_item_to_product(self, item: dict[str, Any]) -> Optional[ProductData]:
        """Convert SP-API catalog item to ProductData."""
        try:
            asin = item.get("asin")
            if not asin:
                return None

            summaries = item.get("summaries", [{}])[0]
            attributes = item.get("attributes", {})
            images = item.get("images", [])

            # Extract images
            image_urls = []
            for img in images:
                variants = img.get("variants", [])
                for var in variants:
                    url = var.get("link")
                    if url:
                        image_urls.append(url)

            # Extract attributes
            attributes = {}
            for attr in attributes.get("product_type", []):
                if isinstance(attr, dict):
                    attributes[attr.get("name", "")] = attr.get("value", "")

            # Title
            title = summaries.get("itemName", "") if isinstance(summaries, dict) else str(summaries)

            # Brand
            brand = attributes.get("brand", "")

            return ProductData(
                asin=asin,
                domain="amazon.in",
                url=f"https://www.amazon.in/dp/{asin}",
                title=title,
                brand=brand,
                category="",
                price="",
                rating="",
                reviews="",
                availability="",
                bullets=[],
                attributes=attributes,
                variants=[],
                aplus_text="",
                image_urls=image_urls[:12],
                scraped_at=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                scrape_status="ok",
                scrape_error="",
            )
        except Exception as exc:
            log.warning("Failed to parse SP-API item: %s", exc)
            return None


# --------------------------------------------------------------------- synchronous wrapper for pipeline integration


def fetch_products_via_api(asins: list[str], cfg: Config) -> dict[str, ProductData]:
    """Synchronous wrapper for pipeline integration."""
    import asyncio

    async def _fetch():
        async with APIFetcher(cfg) as fetcher:
            return await fetcher.fetch_products(asins)

    try:
        return asyncio.run(_fetch())
    except RuntimeError:
        # Already in an event loop (e.g., Jupyter)
        loop = asyncio.get_event_loop()
        return loop.run_until_complete(_fetch())