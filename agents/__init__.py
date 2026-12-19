"""Specialist agent definitions (prompts and typed input/output models only)."""

from agents.failure_analyst import (
    FailureAnalystAgentInput,
    FailureAnalystAgentOutput,
    FailureCase,
    FailureGroup,
)
from agents.report_writer import ReportWriterAgentInput, ReportWriterAgentOutput
from agents.test_reviewer import (
    ReviewIssue,
    TestReviewerAgentInput,
    TestReviewerAgentOutput,
)
from agents.test_writer import (
    GeneratedTestFile,
    TestWriterAgentInput,
    TestWriterAgentOutput,
)

__all__ = [
    "FailureAnalystAgentInput",
    "FailureAnalystAgentOutput",
    "FailureCase",
    "FailureGroup",
    "GeneratedTestFile",
    "ReportWriterAgentInput",
    "ReportWriterAgentOutput",
    "ReviewIssue",
    "TestReviewerAgentInput",
    "TestReviewerAgentOutput",
    "TestWriterAgentInput",
    "TestWriterAgentOutput",
]
