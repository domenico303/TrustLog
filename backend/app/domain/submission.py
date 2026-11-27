from dataclasses import dataclass
from datetime import datetime


@dataclass
class Event:
    event_id: str
    timestamp: datetime
    payload: dict
    metadata: dict


@dataclass
class Submission:
    source_id: str
    submission_id: str
    events: list[Event]


@dataclass
class Receipt:
    source_id: str
    submission_id: str
    event_count: int
