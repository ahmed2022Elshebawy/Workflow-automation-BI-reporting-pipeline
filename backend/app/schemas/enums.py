"""Canonical English enum values shared by DB constraints, LLM contracts and the API."""

from enum import Enum


class Category(str, Enum):
    TECHNICAL = "Technical"
    BILLING = "Billing"
    DELIVERY_LOGISTICS = "Delivery/Logistics"
    OPERATIONS = "Operations"
    GENERAL = "General"


class Priority(str, Enum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class Sentiment(str, Enum):
    POSITIVE = "Positive"
    NEUTRAL = "Neutral"
    NEGATIVE = "Negative"
    VERY_NEGATIVE = "Very Negative"


class Department(str, Enum):
    TECHNICAL_SUPPORT = "TECHNICAL_SUPPORT"
    BILLING_FINANCE = "BILLING_FINANCE"
    LOGISTICS = "LOGISTICS"
    BRANCH_OPERATIONS = "BRANCH_OPERATIONS"
    CUSTOMER_CARE = "CUSTOMER_CARE"


class Language(str, Enum):
    EN = "en"
    AR = "ar"


class Channel(str, Enum):
    WEB = "web"
    EMAIL = "email"
    WHATSAPP = "whatsapp"


class TicketStatus(str, Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class TriageSource(str, Enum):
    LLM = "llm"
    MOCK = "mock"  # offline deterministic classifier (no API key configured)
    RULES_FALLBACK = "rules_fallback"
    SEED = "seed"
    MANUAL = "manual"


class TicketEventType(str, Enum):
    CREATED = "created"
    TRIAGED = "triaged"
    STATUS_CHANGED = "status_changed"
    ESCALATED = "escalated"
    SLA_BREACHED = "sla_breached"
    RETRIAGED = "retriaged"
    NOTE = "note"


class NotificationType(str, Enum):
    CRITICAL_ESCALATION = "critical_escalation"
    SLA_BREACH = "sla_breach"
    BRIEF_READY = "brief_ready"


class NotificationTarget(str, Enum):
    LOG = "log"
    WEBHOOK = "webhook"
    EMAIL = "email"


class NotificationStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


OPEN_STATUSES = (TicketStatus.OPEN.value, TicketStatus.IN_PROGRESS.value)
CLOSED_STATUSES = (TicketStatus.RESOLVED.value, TicketStatus.CLOSED.value)


def values(enum_cls: type[Enum]) -> list[str]:
    return [m.value for m in enum_cls]


def sql_in(enum_cls: type[Enum]) -> str:
    """Render an enum as a SQL IN-list for CHECK constraints: ('a','b')."""
    return "(" + ",".join(f"'{v}'" for v in values(enum_cls)) + ")"
