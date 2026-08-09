"""Explicit P5 fact-query binding contracts."""

from covenant_agent.binding.binder import bind_specification
from covenant_agent.binding.models import (
    BindingSnapshot,
    BindingState,
    BoundExecutionPlan,
    CandidateDisposition,
    CandidateDispositionKind,
    FactQuery,
    InputBinding,
)

__all__ = [
    "BindingSnapshot",
    "BindingState",
    "BoundExecutionPlan",
    "CandidateDisposition",
    "CandidateDispositionKind",
    "FactQuery",
    "InputBinding",
    "bind_specification",
]
