"""Shared FastAPI dependencies."""

from __future__ import annotations

from fastapi import Depends

from app.llm.base import LLMClient
from app.llm.factory import get_llm_client
from app.services.triage_service import TriageService


def get_triage_service(client: LLMClient = Depends(get_llm_client)) -> TriageService:
    return TriageService(client)
