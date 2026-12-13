"""Read the owner's notice preferences from JSON."""
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from typing import Annotated


DEFAULT_FILE=Path(__file__).with_name("preferences.json")
Clock=Annotated[str,StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class QuietHours(BaseModel):
    model_config=ConfigDict(extra="forbid")
    start: Clock
    end: Clock

    @model_validator(mode="after")
    def distinct_times(self):
        if self.start==self.end:
            raise ValueError("Quiet hours need distinct start and end times. Use null to disable.")
        return self


class Preferences(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    wait_minutes: int = Field(ge=0,le=9999)
    quiet_hours: QuietHours | None


def read_preferences(path=DEFAULT_FILE):
    return Preferences.model_validate(json.loads(path.read_text()))
