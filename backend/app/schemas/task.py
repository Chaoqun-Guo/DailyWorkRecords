"""Task Pydantic schemas."""

from typing import Literal
from pydantic import BaseModel, Field

TaskStatus = Literal["todo", "doing", "done", "cancelled"]
TaskPriority = Literal["P0", "P1", "P2", "P3"]


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    content: str = ""
    project_id: str | None = None
    status: TaskStatus = "todo"
    priority: TaskPriority = "P2"
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1)
    description: str | None = None
    content: str | None = None
    project_id: str | None = None
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class TaskStatusUpdate(BaseModel):
    status: TaskStatus
