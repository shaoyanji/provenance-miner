"""Shared platform code for provenance-miner Cloud.

Everything the API and the worker both need lives here: settings, the database
models, the tenant-scoped repository layer, report storage, the run queue, the
SSRF guard and structured logging.
"""

__version__ = "0.4.0"
