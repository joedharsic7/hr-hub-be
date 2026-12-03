from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class UserProjectEntry(BaseModel):
    user: str
    role: Literal["owner", "collaborator"] = "collaborator"


class ProjectCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(..., min_length=1)
    owner: str
    user_projects: List[UserProjectEntry] = Field(default_factory=list)


class ProjectUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = None
    owner: Optional[str] = None


class UserProjectCreateRequest(BaseModel):
    project: str
    user: str
    role: Literal["owner", "collaborator"] = "collaborator"


class UserProjectUpdateRequest(BaseModel):
    user: Optional[str] = None
    project: Optional[str] = None
    role: Optional[Literal["owner", "collaborator"]] = None
