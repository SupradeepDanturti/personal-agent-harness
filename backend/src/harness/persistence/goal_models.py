"""What a goal may contain. Every rule about goal values is defined here."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


def not_blank(value):
    if not value.strip():
        raise ValueError('must not be blank')
    return value


class GoalStep(BaseModel):
    """One item in a goal's to-do list."""
    model_config = ConfigDict(extra='allow', strict=True)   # completed steps also carry `result`

    id: str = Field(max_length=200)
    title: str = Field(max_length=1000)
    status: Literal['pending', 'running', 'completed', 'blocked']

    @field_validator('id', 'title')
    @classmethod
    def text_is_not_blank(cls, value):
        return not_blank(value)


class Goal(BaseModel):
    """A whole goal. All rules about its values live here."""
    model_config = ConfigDict(extra='forbid', strict=True)

    id: str
    title: str = Field(max_length=200)
    description: str = Field(max_length=12000)
    status: Literal['active', 'paused', 'completed', 'cancelled']
    steps: list[GoalStep] = Field(max_length=100)
    createdAt: int
    updatedAt: int

    @field_validator('title')
    @classmethod
    def title_is_plain_text(cls, value):
        if any(ord(character) < 32 for character in value):
            raise ValueError('must not contain control characters')
        return not_blank(value).strip()

    @field_validator('steps')
    @classmethod
    def step_ids_are_unique(cls, steps):
        if len({step.id for step in steps}) != len(steps):
            raise ValueError('step IDs must be unique')
        return steps


class GoalPatch(BaseModel):
    """What an edit may change. Goal checks the merged values; GoalDetails checks parentId and expectedRevision."""
    model_config = ConfigDict(extra='forbid')

    title: Any = None
    description: Any = None
    status: Any = None
    steps: Any = None
    parentId: Any = None
    expectedRevision: Any = None

    @model_validator(mode='after')
    def is_not_empty(self):
        if not self.model_fields_set - {'expectedRevision'}:
            raise ValueError('no goal fields to change')
        return self


def validate_goal(model, data):
    """Validate and report the first problem as a short ValueError that does not repeat the input."""
    try:
        return model.model_validate(data)
    except ValidationError as error:
        problem = error.errors()[0]
        field = '.'.join(str(part) for part in problem['loc'])
        reason = 'unsupported value' if problem['type'] == 'literal_error' else problem['msg']
        raise ValueError(f'Invalid goal{" " + field if field else ""}: {reason}') from None
