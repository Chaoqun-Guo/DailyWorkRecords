"""Sync and Conflict resolution schemas."""

from typing import Literal
from pydantic import BaseModel, Field


class PullMergeRequest(BaseModel):
    confirm_text: Literal["PULL"]


class ConflictResolveRequest(BaseModel):
    conflict_path: str = Field(..., min_length=1)
    keep: Literal["original", "conflict"]
