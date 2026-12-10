"""Origin/destination resolution (shared by F-01 / F-02 / O-01, basic design 3-4)."""

from dataclasses import dataclass
from datetime import date
from typing import Any

from flight_time_mcp import messages
from flight_time_mcp.models import Resolution, ResultStatus
from flight_time_mcp.services.locations import LocationResolver


@dataclass(frozen=True)
class RouteResolution:
    """Result of resolving the origin and destination."""

    origin: Resolution
    destination: Resolution
    data_date: date | None

    @property
    def status(self) -> ResultStatus:
        """Status of the side that failed to resolve (location_not_found first). ok if both resolved."""
        statuses = {self.origin.status, self.destination.status}
        for status in (ResultStatus.LOCATION_NOT_FOUND, ResultStatus.AMBIGUOUS_LOCATION):
            if status in statuses:
                return status
        return ResultStatus.OK

    @property
    def is_resolved(self) -> bool:
        return self.status is ResultStatus.OK

    @property
    def note(self) -> str:
        """Note to return when resolution fails (MSG-N004 / N005)."""
        notes = []
        for r in (self.origin, self.destination):
            if r.status is ResultStatus.LOCATION_NOT_FOUND:
                notes.append(messages.N004_NOT_FOUND.format(input=r.location.input))
            elif r.status is ResultStatus.AMBIGUOUS_LOCATION:
                notes.append(messages.N005_AMBIGUOUS.format(input=r.location.input))
        return messages.join_notes(*notes)

    @property
    def origin_airports(self) -> list[str]:
        return self.origin.location.airports

    @property
    def destination_airports(self) -> list[str]:
        return self.destination.location.airports

    def result_fields(self) -> dict[str, Any]:
        """Common RouteResultBase fields (data_date / origin / destination)."""
        return {
            "data_date": self.data_date,
            "origin": self.origin.location,
            "destination": self.destination.location,
        }

    def unresolved_fields(self) -> dict[str, Any]:
        """Fields passed to the result model when resolution fails (including status / note)."""
        return {"status": self.status, "note": self.note, **self.result_fields()}


def resolve_route(
    resolver: LocationResolver, origin: str, destination: str, data_date: date | None
) -> RouteResolution:
    return RouteResolution(
        origin=resolver.resolve(origin, "origin"),
        destination=resolver.resolve(destination, "destination"),
        data_date=data_date,
    )
