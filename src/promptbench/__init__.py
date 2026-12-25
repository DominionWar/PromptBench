"""Version, test and compare prompts."""

__version__ = "0.1.0"


class PromptBenchError(ValueError):
    """A problem the user can fix. The message is shown without a traceback."""
