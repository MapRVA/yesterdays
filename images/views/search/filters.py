"""Parsing helpers shared by the search endpoints' advanced filters."""


def parse_id_list(raw, param_name):
    """Parse a comma-separated list of integer ids, e.g. ``"3,14,15"``.

    Blank entries are skipped, so a trailing comma is harmless. Returns an
    empty list for a missing or empty value. Raises ``ValueError`` carrying a
    message fit to send back to the client when any entry isn't an integer.
    """
    if not raw:
        return []
    try:
        return [int(part) for part in raw.split(",") if part.strip()]
    except ValueError:
        raise ValueError(
            f"Invalid {param_name} parameter. Must be comma-separated integers."
        ) from None
