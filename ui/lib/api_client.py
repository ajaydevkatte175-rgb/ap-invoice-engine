"""Synchronous HTTP client for Streamlit UI interacting with the FastAPI backend."""

import os
from typing import Any

import httpx

from app.core.config import settings

DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"


class APIClient:
    """Client for Streamlit UI to communicate with the AP Invoice Engine REST API."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        tenant_id: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = (
            base_url or os.getenv("API_URL") or settings.API_URL or "http://127.0.0.1:8000"
        ).rstrip("/")
        self.api_key = api_key or os.getenv("API_KEY") or settings.API_KEY
        self.tenant_id = tenant_id or DEFAULT_TENANT_ID
        self.timeout = timeout

    @property
    def headers(self) -> dict[str, str]:
        headers = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if self.tenant_id:
            headers["X-Tenant-ID"] = str(self.tenant_id)
        return headers

    def check_health(self) -> dict[str, Any]:
        """Check API and database health status."""
        try:
            with httpx.Client(base_url=self.base_url, timeout=5.0) as client:
                res = client.get("/health")
                return res.json() if res.status_code == 200 else {"status": "degraded"}
        except Exception as exc:
            return {"status": "unreachable", "error": str(exc)}

    # -------------------------------------------------------------------------
    # Inbound Documents & Invoices
    # -------------------------------------------------------------------------

    def upload_document(
        self, file_bytes: bytes, filename: str, mime_type: str = "application/pdf"
    ) -> dict[str, Any]:
        """Upload an invoice document (PDF or image) to initiate extraction."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            files = {"file": (filename, file_bytes, mime_type)}
            res = client.post("/documents", files=files)
            res.raise_for_status()
            return res.json()

    def get_document(self, document_id: str) -> dict[str, Any]:
        """Get document status and associated extracted invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get(f"/documents/{document_id}")
            res.raise_for_status()
            return res.json()

    def get_latest_document(self) -> dict[str, Any] | None:
        """Get the most recently processed invoice document."""
        try:
            with httpx.Client(
                base_url=self.base_url, headers=self.headers, timeout=self.timeout
            ) as client:
                res = client.get("/documents/latest")
                if res.status_code == 404:
                    return None
                res.raise_for_status()
                return res.json()
        except Exception:
            return None

    def list_invoices(
        self,
        status: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List inbound supplier invoices."""
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if status:
            params["status"] = status
        if search:
            params["search"] = search

        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/api/v1/invoices", params=params)
            res.raise_for_status()
            return res.json()

    def get_invoice(self, invoice_id: str) -> dict[str, Any]:
        """Get single inbound invoice with line items and validation flags."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get(f"/api/v1/invoices/{invoice_id}")
            res.raise_for_status()
            return res.json()

    def get_document_file(self, document_id: str) -> bytes:
        """Download raw document file content (PDF or image)."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get(f"/documents/{document_id}/file")
            res.raise_for_status()
            return res.content

    def update_invoice(self, invoice_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Update fields on an inbound invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.patch(f"/api/v1/invoices/{invoice_id}", json=data)
            res.raise_for_status()
            return res.json()

    def update_invoice_status(self, invoice_id: str, status: str) -> dict[str, Any]:
        """Update status of an inbound invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.patch(f"/api/v1/invoices/{invoice_id}/status", json={"status": status})
            res.raise_for_status()
            return res.json()

    def get_review_queue(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Get inbound invoices that require human review."""
        return self.list_invoices(status="needs_review", limit=limit, offset=offset)

    def get_customers(self) -> dict[str, Any]:
        """List active customers for outbound invoicing."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/api/v1/customers")
            res.raise_for_status()
            return res.json()

    def create_customer(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create new customer record."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.post("/api/v1/customers", json=data)
            res.raise_for_status()
            return res.json()

    # -------------------------------------------------------------------------
    # Outbound Issuing
    # -------------------------------------------------------------------------

    def draft_from_text(self, prompt: str) -> dict[str, Any]:
        """Parse natural language request into draft invoice fields with python totals."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.post("/issuing/draft-from-text", json={"prompt": prompt})
            res.raise_for_status()
            return res.json()

    def create_issued_invoice(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create new outbound issued invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.post("/issuing/invoices", json=data)
            res.raise_for_status()
            return res.json()

    def list_issued_invoices(
        self,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List outbound issued invoices."""
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if status:
            params["status"] = status

        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/issuing/invoices", params=params)
            res.raise_for_status()
            return res.json()

    def get_issued_invoice(self, invoice_id: str) -> dict[str, Any]:
        """Get single outbound issued invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get(f"/issuing/invoices/{invoice_id}")
            res.raise_for_status()
            return res.json()

    def update_issued_invoice_status(self, invoice_id: str, status: str) -> dict[str, Any]:
        """Update issued invoice status (draft, issued, paid, cancelled)."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.patch(f"/issuing/invoices/{invoice_id}/status", json={"status": status})
            res.raise_for_status()
            return res.json()

    def get_invoice_pdf(self, invoice_id: str) -> bytes:
        """Download or stream generated A4 PDF bytes for an issued invoice."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get(f"/issuing/invoices/{invoice_id}/pdf")
            res.raise_for_status()
            return res.content

    # -------------------------------------------------------------------------
    # Insights & Analytics
    # -------------------------------------------------------------------------

    def get_insights_summary(self) -> dict[str, Any]:
        """Headline AP and AR metrics."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/summary")
            res.raise_for_status()
            return res.json()

    def get_insights_vendors(self) -> dict[str, Any]:
        """Spend grouped by vendor and currency."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/vendors")
            res.raise_for_status()
            return res.json()

    def get_insights_trend(self) -> dict[str, Any]:
        """Spend trends over time."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/trend")
            res.raise_for_status()
            return res.json()

    def get_insights_price_drift(self, min_invoices: int = 3) -> dict[str, Any]:
        """Line item unit price drift across 3+ invoices."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/price-drift", params={"min_invoices": min_invoices})
            res.raise_for_status()
            return res.json()

    def get_insights_duplicates(self) -> dict[str, Any]:
        """Logical duplicate and flagged risk clusters."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/duplicates")
            res.raise_for_status()
            return res.json()

    def get_insights_aging(self) -> dict[str, Any]:
        """Payment aging buckets."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/aging")
            res.raise_for_status()
            return res.json()

    def get_insights_vendor_quality(self) -> dict[str, Any]:
        """Validation error rates per vendor."""
        with httpx.Client(
            base_url=self.base_url, headers=self.headers, timeout=self.timeout
        ) as client:
            res = client.get("/insights/vendor-quality")
            res.raise_for_status()
            return res.json()

    # -------------------------------------------------------------------------
    # Ask AI (Text-to-SQL)
    # -------------------------------------------------------------------------

    def ask_ai(self, question: str, session_id: str | None = None) -> dict[str, Any]:
        """Submit question to text-to-SQL financial agent."""
        payload: dict[str, Any] = {"question": question}
        if session_id:
            payload["session_id"] = session_id

        with httpx.Client(base_url=self.base_url, headers=self.headers, timeout=60.0) as client:
            res = client.post("/chat/ask", json=payload)
            res.raise_for_status()
            return res.json()
