"""Tests for shared Pydantic contracts and structured handoff notes."""

import pytest
from pydantic import ValidationError

from models.contracts import HandoffNote, SourcedItem, TestReviewerOutput, TestWriterOutput


def test_handoff_note_requires_sourced_items_and_forbids_extra_fields() -> None:
    note = HandoffNote(
        from_step="write_tests",
        what_was_done=[SourcedItem(text="Created smoke test", source="git:HEAD")],
        why=[SourcedItem(text="Cover login button change", source="notes/conventions.md")],
        what_is_still_open=[SourcedItem(text="Review plan", source="step:write_tests")],
    )
    assert note.from_step == "write_tests"

    with pytest.raises(ValidationError):
        HandoffNote(
            from_step="write_tests",
            what_was_done=[],
            why=[SourcedItem(text="Missing done item", source="test")],
        )

    with pytest.raises(ValidationError):
        HandoffNote.model_validate(
            {
                "from_step": "write_tests",
                "what_was_done": [{"text": "Done", "source": "git:HEAD"}],
                "why": [{"text": "Reason", "source": "spec"}],
                "raw_chat_transcript": "must not be allowed",
            }
        )


def test_step_output_contracts_reject_invalid_types_and_extra_keys() -> None:
    valid_handoff = {
        "from_step": "write_tests",
        "what_was_done": [{"text": "Drafted test", "source": "git:HEAD"}],
        "why": [{"text": "Verify change", "source": "spec"}],
        "what_is_still_open": [],
    }
    valid_writer = TestWriterOutput.model_validate(
        {
            "generated_files": ["tests/test_login.py"],
            "plan_summary": "Check login dialog",
            "handoff": valid_handoff,
        }
    )
    assert valid_writer.generated_files == ["tests/test_login.py"]

    with pytest.raises(ValidationError):
        TestReviewerOutput.model_validate(
            {
                "approved": "not-a-bool",
                "fix_list": [],
                "handoff": valid_handoff,
            }
        )
