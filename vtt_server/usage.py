"""What each user has stored: the one accounting behind both the storage cap and the upload buffer."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Usage:
    audio: int = 0
    in_flight: int = 0
    outputs: int = 0

    @property
    def buffered(self) -> int:
        return self.in_flight + self.outputs


def measure(jobs: list[dict[str, Any]]) -> dict[int | None, Usage]:  # noqa: ARG001
    return {}


async def of_user(user_id: int | None) -> Usage:  # noqa: ARG001
    return Usage()
