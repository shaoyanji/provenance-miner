"""Tenancy is enforced by construction, and these tests keep it that way.

Every query lives in ``pmcloud.repositories`` and every function there takes
``tenant_id``. If a handler could build its own query, one forgotten ``WHERE
tenant_id = ...`` would leak another customer's data.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from pmcloud import repositories

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY_DIR = ROOT / "packages" / "common" / "src" / "pmcloud" / "repositories"
SOURCE_DIRS = [
    ROOT / "packages" / "common" / "src",
    ROOT / "apps" / "api" / "src",
    ROOT / "apps" / "worker" / "src",
]

# Session/connection methods that run a query.
QUERY_METHODS = {"execute", "scalar", "scalars", "query", "exec_driver_sql", "get", "merge"}
# Names a session or connection goes by in this codebase.
SESSION_NAMES = {"session", "db", "conn", "connection", "sess"}
# Query constructors: importing one outside the repository layer is the smell.
QUERY_BUILDERS = {"select", "insert", "update", "delete", "text"}


def find_raw_queries(source: str) -> list[tuple[int, str]]:
    """(line, description) for each raw DB query or query-builder import in ``source``."""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in QUERY_METHODS
        ):
            target = node.func.value
            name = (
                target.id
                if isinstance(target, ast.Name)
                else target.attr
                if isinstance(target, ast.Attribute)
                else ""
            )
            if name.lower().lstrip("_") in SESSION_NAMES:
                hits.append((node.lineno, f"{name}.{node.func.attr}(...)"))
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
            for alias in node.names:
                if alias.name in QUERY_BUILDERS:
                    hits.append((node.lineno, f"from {node.module} import {alias.name}"))
    return hits


def _service_files() -> list[Path]:
    files = [p for d in SOURCE_DIRS for p in d.rglob("*.py")]
    # models.py declares server defaults with text(); it defines schema, it does not query.
    exempt = {ROOT / "packages" / "common" / "src" / "pmcloud" / "models.py"}
    return [p for p in files if REPOSITORY_DIR not in p.parents and p not in exempt]


def test_no_raw_db_query_outside_the_repository_layer() -> None:
    files = _service_files()
    assert len(files) > 15, "source discovery is broken; this test would pass vacuously"
    offenders = [
        f"{path.relative_to(ROOT)}:{line}: {what}"
        for path in files
        for line, what in find_raw_queries(path.read_text())
    ]
    assert not offenders, (
        "raw DB access outside pmcloud.repositories - add a tenant-scoped repository "
        "function instead:\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize(
    "snippet",
    [
        "def f(session):\n    return session.execute('select * from runs')\n",
        "def f(db, Run):\n    return db.query(Run).all()\n",
        "def f(self):\n    return self.session.scalars(q)\n",
        "def f(session, Run, i):\n    return session.get(Run, i)\n",
        "from sqlalchemy import select\n",
        "from sqlalchemy.sql import text\n",
    ],
)
def test_the_detector_actually_detects(snippet: str) -> None:
    assert find_raw_queries(snippet)


def test_the_detector_ignores_innocent_code() -> None:
    assert not find_raw_queries(
        "from sqlalchemy.orm import Session\n"
        "def f(session, headers, repo):\n"
        "    session.commit()\n"
        "    headers.get('x')\n"
        "    return repo.runs.get(session, 1, 2)\n"
    )


def test_every_repository_function_requires_tenant_id() -> None:
    checked = 0
    for module_name in ("api_keys", "billing", "runs", "tenants", "usage", "health"):
        module = getattr(repositories, module_name)
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if fn.__module__ != module.__name__ or name.startswith("_"):
                continue
            checked += 1
            if f"{module_name}.{name}" in repositories.UNSCOPED:
                continue
            params = list(inspect.signature(fn).parameters.values())
            assert [p.name for p in params[:2]] == ["session", "tenant_id"], (
                f"repositories.{module_name}.{name} must take (session, tenant_id, ...)"
            )
            assert params[1].default is inspect.Parameter.empty, (
                f"repositories.{module_name}.{name}: tenant_id must not have a default"
            )
    assert checked >= 15


def test_unscoped_allowlist_is_small_and_real() -> None:
    # 8: key resolution, tenant creation, tenant lookup, readiness, the
    # cross-tenant stale-run reaper, and three for Stripe (customer -> tenant,
    # webhook dedupe, the list of subscribed tenants).
    assert len(repositories.UNSCOPED) <= 8
    for qualified in repositories.UNSCOPED:
        module_name, _, name = qualified.partition(".")
        assert callable(getattr(getattr(repositories, module_name), name))
