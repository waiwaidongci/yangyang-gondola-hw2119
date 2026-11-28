from pydantic import BaseModel, ConfigDict, Field


class TrialCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=2, max_length=140)
    dataset_id: int = Field(gt=0)
    requested_week_start: str = Field(min_length=10, max_length=10)
    settings: dict[str, float] = Field(default_factory=dict, max_length=20)


class Reading(BaseModel):
    model_config = ConfigDict(extra='forbid')
    date: str = Field(min_length=10, max_length=10)
    liters: float


class ActualsSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    readings: list[Reading] = Field(min_length=1, max_length=7)
