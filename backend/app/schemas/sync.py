"""Sync and Conflict resolution schemas."""

from typing import Literal
from pydantic import BaseModel, Field


class ConflictResolveRequest(BaseModel):
    conflict_path: str = Field(..., min_length=1)
    keep: Literal["original", "conflict"]
