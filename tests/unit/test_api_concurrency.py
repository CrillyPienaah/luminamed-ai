"""The API must not run blocking model calls on the event loop.

Every request handler in main.py is `async def`, so anything called directly
inside one executes on the event loop rather than in a worker thread. The agent
graph and the LangChain LLM client are both synchronous, so calling them
directly froze the entire process for the duration of a generation -- not just
that request. /health stopped answering, and the radiologist portal's worklist
fetch failed with "The API did not respond within 20s" whenever any report was
in flight. With three model calls at a 90 second timeout each, a single report
could take the API offline for minutes, and a hung call took it offline until
the container was restarted.

This is checked at source level on purpose. Reproducing it at runtime means
holding a real request open while racing a second one against it, which is slow
and flaky; the property that actually matters -- no bare blocking invoke inside
an async handler -- is exact and cheap to read off the source.
"""
import ast
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parents[2] / "apps" / "api" / "app" / "main.py"

# Synchronous and slow: each must be handed to the threadpool.
BLOCKING_CALLS = {"graph.invoke", "llm.invoke"}


def _dotted_name(node: ast.AST) -> str:
    """Render `graph.invoke` from the AST node for that attribute call."""
    if isinstance(node, ast.Attribute):
        return f"{_dotted_name(node.value)}.{node.attr}"
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _async_handlers(tree: ast.AST):
    return [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)]


def _blocking_calls_not_awaited_elsewhere(fn: ast.AsyncFunctionDef):
    """Blocking calls made directly, i.e. not passed to run_in_threadpool.

    run_in_threadpool takes the callable itself (`graph.invoke`) as an
    argument rather than calling it, so a wrapped use never appears as a Call
    node with that function as its `func`.
    """
    found = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name in BLOCKING_CALLS:
                found.append((name, node.lineno))
    return found


def test_no_blocking_model_call_runs_on_the_event_loop():
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))

    offenders = []
    for fn in _async_handlers(tree):
        for name, lineno in _blocking_calls_not_awaited_elsewhere(fn):
            offenders.append(f"{name}() called directly in async {fn.name}() "
                             f"at main.py:{lineno}")

    assert not offenders, (
        "Blocking calls on the event loop will freeze the whole API, not just "
        "the request that made them. Wrap them in run_in_threadpool:\n  "
        + "\n  ".join(offenders)
    )


def test_the_threadpool_helper_is_actually_imported():
    """Guards against the wrapping being removed wholesale."""
    source = MAIN.read_text(encoding="utf-8")
    assert "from starlette.concurrency import run_in_threadpool" in source
    assert "run_in_threadpool(" in source


@pytest.mark.parametrize("handler", ["generate_report", "explain_report",
                                     "analyze_dicom"])
def test_the_model_calling_handlers_are_still_async(handler):
    """If one is made sync, FastAPI threadpools it automatically and the
    wrapping above becomes unnecessary -- but awaiting run_in_threadpool in a
    sync function is a syntax error, so the two must stay in step."""
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    names = {fn.name for fn in _async_handlers(tree)}
    assert handler in names
