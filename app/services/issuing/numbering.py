"""Gapless, concurrency-safe invoice numbering per tenant.

NON-NEGOTIABLE RULE 5:
Invoice numbers must be gapless and unique per tenant.
Use a counter row with SELECT ... FOR UPDATE. Never COUNT(*) + 1.
"""

import uuid

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbound import InvoiceCounter, TenantProfile

logger = structlog.get_logger(__name__)


async def next_invoice_number(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    series: str = "DEFAULT",
    prefix: str | None = None,
) -> str:
    """Generate the next sequential gapless invoice number for a tenant.

    Uses `SELECT ... FOR UPDATE` on `invoice_counters` to prevent race conditions
    under concurrent requests, ensuring strict monotonicity and no skipped numbers.
    """
    # 1. Make sure the counter row exists. A plain "SELECT, then INSERT if missing"
    #    races on a tenant's first invoice: two requests both find no row and both
    #    insert, and one hits the unique constraint. ON CONFLICT DO NOTHING avoids it.
    await session.execute(
        pg_insert(InvoiceCounter)
        .values(id=uuid.uuid4(), tenant_id=tenant_id, series=series, current_value=0)
        .on_conflict_do_nothing(index_elements=["tenant_id", "series"])
    )

    # 2. Lock the row; concurrent callers wait here until we commit.
    stmt = (
        select(InvoiceCounter)
        .where(
            InvoiceCounter.tenant_id == tenant_id,
            InvoiceCounter.series == series,
        )
        .with_for_update()
    )
    counter = (await session.execute(stmt)).scalar_one()
    counter.current_value += 1
    await session.flush()
    next_val = counter.current_value
    logger.info(
        "Reserved invoice number",
        tenant_id=str(tenant_id),
        series=series,
        value=next_val,
    )

    # 3. Determine invoice prefix
    if prefix is None:
        profile_stmt = select(TenantProfile.invoice_prefix).where(
            TenantProfile.tenant_id == tenant_id
        )
        profile_res = await session.execute(profile_stmt)
        db_prefix = profile_res.scalar_one_or_none()
        prefix = db_prefix if db_prefix else "INV-"

    # Format standard 5-digit zero-padded number (e.g. INV-00001)
    invoice_number = f"{prefix}{next_val:05d}"
    return invoice_number
