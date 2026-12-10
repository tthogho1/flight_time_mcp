"""Messages returned to the agent (detailed design 5-3). In English because agents read them."""

E001_EMPTY = '"{field}" must not be empty.'
E002_CONNECTION_RANGE = (
    "min_connection_minutes ({min}) must be less than or equal to max_connection_minutes ({max})."
)
E003_NOT_READY = "Flight data is still loading. Please retry in a few seconds."
E004_OVERLAPPING = "Origin and destination resolve to overlapping airports ({airports})."
E999_INTERNAL = "Internal error. request_id={request_id}"

N001_NO_NONSTOP = (
    "No nonstop flights found for this route. "
    "Try find_connections, or search_flights with include_stops=true."
)
N002_NONSTOP_EXISTS = "Nonstop flights exist for this route. Use search_flights to list them."
N003_NO_CONNECTIONS = "No connections found within {min}-{max} minutes. Try widening the connection window."
N004_NOT_FOUND = 'Location not found: "{input}". Use search_locations to look it up.'
N005_AMBIGUOUS = 'Location "{input}" is ambiguous. Choose one of the candidates and retry with its code.'


def join_notes(*notes: str) -> str:
    """Join several notes with a single space (skipping empty ones)."""
    return " ".join(n for n in notes if n)
