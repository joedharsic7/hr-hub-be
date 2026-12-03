from typing import Optional
from pydantic import BaseModel


class ClockActionRequest(BaseModel):
    latitude: Optional[float] = None
    longitude: Optional[float] = None
