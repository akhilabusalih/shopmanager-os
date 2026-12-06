"""Provider-specific diagnostic adapters."""


class InspectionUnavailable(Exception):
    """A configured inspector could not complete its bounded read."""
