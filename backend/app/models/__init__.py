"""Import every model so Base.metadata is complete (Alembic, tests)."""

from app.models.brief import ExecutiveBriefRecord
from app.models.customer import Customer
from app.models.llm_call import LlmCall
from app.models.notification import Notification
from app.models.reference import Branch, Department, SlaPolicy
from app.models.ticket import Ticket, TicketEvent

__all__ = [
    "Branch",
    "Customer",
    "Department",
    "ExecutiveBriefRecord",
    "LlmCall",
    "Notification",
    "SlaPolicy",
    "Ticket",
    "TicketEvent",
]
