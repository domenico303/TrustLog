"""Explicit cleartext consultation, independently authorized at use-case entry."""
from app.application.ports.v2 import BlockStore, EvidenceService
from app.application.use_cases.v2_admin_auth import AdminAuthentication
from app.domain.v2 import EventV2


class ConsultEvent:
    def __init__(self, auth: AdminAuthentication, blocks: BlockStore, evidence: EvidenceService):
        self.auth, self.blocks, self.evidence = auth, blocks, evidence

    def execute(self, session_token: str | None, block_id: int, position: int) -> EventV2:
        actor = self.auth.resolve(session_token)
        if actor is None or not actor.active:
            raise PermissionError("active administrator session required")
        records = self.blocks.load(block_id).records
        if not 0 <= position < len(records) or records[position].position != position:
            raise KeyError((block_id, position))
        return self.evidence.open_event(records[position])
