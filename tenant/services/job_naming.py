"""Job naming utilities for play execution."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class JobNameBuilder:
    """Builds deterministic job names from a play name and timestamp."""

    play_name: str
    timestamp: int

    @classmethod
    def from_play_name(cls, play_name: str):
        return cls(play_name=play_name, timestamp=int(datetime.now().timestamp()))

    def build(self) -> str:
        return f"job-{self.play_name}-{self.timestamp}".replace(" ", "").lower()


def generate_job_name(play_name: str) -> str:
    """Generate a normalized job name for Kubernetes jobs."""
    return JobNameBuilder.from_play_name(play_name).build()
