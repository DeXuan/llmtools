"""llmtools — shared core for the gateway checkup and the pitfall distiller.

Design notes
------------
Both CLIs used to duplicate gateway access, secret handling and HTML scaffolding.
Those parts now live here so a fix in one place fixes both, and so the test suite
can exercise the real code paths against a fake gateway instead of mocking internals.

Modules
-------
util     : time/format/percentile/redaction/response parsing helpers
config   : runtime settings (env > config file > defaults), path resolution
gateway  : OpenAI-compatible HTTP client (keep-alive pool + retries) and 9router combo store
state    : SQLite state store (run history, probe history, distilled entries, search)
probes   : what to send, how to classify failures, how to score survivors
ui       : shared dark-theme CSS and small HTML components
"""

__version__ = "2.0.0"
__all__ = ["__version__"]
