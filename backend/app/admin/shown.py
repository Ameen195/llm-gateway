from pydantic import BaseModel, ConfigDict


class Shown(BaseModel):
    """Something the dashboard shows. The frontend's types are generated from these."""

    model_config = ConfigDict(extra="forbid", frozen=True)
