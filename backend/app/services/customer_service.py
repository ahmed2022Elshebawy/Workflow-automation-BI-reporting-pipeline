"""Customer lookup / upsert by external_ref → phone → email."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer
from app.schemas.tickets_api import CustomerIn


def normalize_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = re.sub(r"[^\d+]", "", phone.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    return digits or None


async def find_customer(session: AsyncSession, data: CustomerIn) -> Customer | None:
    if data.external_ref:
        c = (
            await session.execute(select(Customer).where(Customer.external_ref == data.external_ref))
        ).scalar()
        if c:
            return c
    phone = normalize_phone(data.phone)
    if phone:
        c = (await session.execute(select(Customer).where(Customer.phone == phone).limit(1))).scalar()
        if c:
            return c
    if data.email:
        c = (
            await session.execute(
                select(Customer).where(func.lower(Customer.email) == data.email.lower()).limit(1)
            )
        ).scalar()
        if c:
            return c
    return None


async def upsert_customer(
    session: AsyncSession, data: CustomerIn | None, language: str | None
) -> Customer | None:
    """Return the matching customer (filling any blank fields) or create one. None if no info given."""
    if data is None or not any([data.external_ref, data.phone, data.email, data.name]):
        return None
    phone = normalize_phone(data.phone)
    existing = await find_customer(session, data)
    if existing:
        existing.name = existing.name or data.name
        existing.email = existing.email or (data.email.lower() if data.email else None)
        existing.phone = existing.phone or phone
        existing.external_ref = existing.external_ref or data.external_ref
        existing.preferred_language = existing.preferred_language or language
        return existing
    customer = Customer(
        external_ref=data.external_ref,
        name=data.name,
        email=data.email.lower() if data.email else None,
        phone=phone,
        preferred_language=language,
    )
    session.add(customer)
    await session.flush()
    return customer
