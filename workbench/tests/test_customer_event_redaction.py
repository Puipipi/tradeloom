"""Keep private inquiry evidence out of the shared customer role."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest import TestCase

from workbench.agents.schema_validation import validate_json_contract
from workbench.agents.tool_contracts import TOOL_CONTRACTS
from workbench.customers.service import event_payload
from workbench.models import IntakeCandidate


class CustomerEventRedactionTests(TestCase):
    def test_private_and_standard_events_share_the_reader_without_sharing_evidence(self):
        schema = TOOL_CONTRACTS["read_customer_events"][2]
        event = SimpleNamespace(
            pk="event", customer_id="customer", alias_id="alias",
            source_candidate_id="candidate", event_type="inquiry",
            occurred_on=date(2026, 1, 1), created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            payload={"item": "fixture"}, source_refs={"coordinate": "B2"},
            source_candidate=SimpleNamespace(candidate_type="commercial_source"),
        )
        ordinary = event_payload(event)
        event.source_candidate.candidate_type = IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE
        private = event_payload(event)
        self.assertEqual(ordinary["source_candidate_id"], "candidate")
        self.assertEqual(ordinary["payload"], event.payload)
        self.assertEqual(ordinary["source_refs"], event.source_refs)
        self.assertIsNone(private["source_candidate_id"])
        self.assertEqual(private["payload"], {})
        self.assertEqual(private["source_refs"], {})
        validate_json_contract([ordinary, private], schema)

        for invalid in (
            {**private, "payload": event.payload},
            {**private, "source_refs": event.source_refs},
            {**private, "private_note": "fixture"},
            {**private, "source_candidate_id": 23},
            {k: v for k, v in private.items() if k != "source_candidate_id"},
        ):
            with self.subTest(keys=sorted(invalid)), self.assertRaises(ValueError):
                validate_json_contract([invalid], schema)
