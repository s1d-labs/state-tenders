"""`stop` is a threading.Event. An Event object is always true, so `if stop:` ends a crawler at once and `not stop` never lets its
loop start; only `stop.is_set()` tells whether the runner asked for the end. Two checks: no script uses `stop` itself as a value,
and each main() works through its queue while the flag is clear and stops when it is set."""
import ast
import importlib
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TASKS = ["aptms", "bihar", "cg", "nprocure"]


def bare_uses(source):
    """Lines that read `stop` other than through an attribute (stop.is_set())."""
    tree = ast.parse(source)
    through_attribute = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    return sorted(n.lineno for n in ast.walk(tree)
                  if isinstance(n, ast.Name) and n.id == "stop" and isinstance(n.ctx, ast.Load) and id(n) not in through_attribute)


def test_bare_uses_finds_the_fault():
    assert bare_uses("if stop:\n    pass\nwhile go and not stop:\n    pass\nif stop.is_set():\n    pass\n") == [1, 3]


@pytest.mark.parametrize("path", sorted(ROOT.glob("*.py")), ids=lambda p: p.name)
def test_stop_is_only_read_through_is_set(path):
    assert bare_uses(path.read_text()) == []


class Hub:
    settings = {"delay_ms": 500}

    def __init__(self, items):
        self.items, self.done, self.closed, self.failures = list(items), [], None, []

    def claim(self, n, **k):
        return [self.items.pop(0)] if self.items else []

    def complete(self, keys, status, **k):
        self.done += [(k, status) for k in keys]

    def failure(self, *a, **k):
        self.failures.append(a)

    def close(self, state, note=""):
        self.closed = (state, note)


@pytest.fixture
def run(monkeypatch):
    """run(task, keys, flag) -> the stand-in hub after main(); the portal session is a stand-in too."""
    import scrape_hub_client

    def go(task, items, flag):
        m = importlib.import_module(task)
        hub = Hub(items)
        monkeypatch.setenv("SCRAPE_POOL_PROJECT", f"state-tenders-{task}")
        monkeypatch.setattr(scrape_hub_client, "HubClient", lambda *a, **k: hub)
        monkeypatch.setattr(scrape_hub_client, "stop_flag", lambda *a, **k: flag)
        monkeypatch.setattr(m, "stop", m.stop)      # main() replaces it; put the module's own back afterwards
        monkeypatch.setattr(m, "Portal", lambda *a, **k: type("P", (), {"fresh": lambda self: None})())
        monkeypatch.setattr(m, "run_tender", lambda hub, P, item: hub.complete([item["key"]], "done"))
        monkeypatch.setattr(m, "fetch", lambda *a, **k: True, raising=False)
        m.main()
        return hub
    return go


@pytest.mark.parametrize("task", TASKS)
def test_main_works_through_the_queue(run, task):
    hub = run(task, [{"key": "t-1", "payload": {}}, {"key": "t-2", "payload": {}}], threading.Event())
    assert hub.done == [("t-1", "done"), ("t-2", "done")]
    assert hub.closed == ("finished", "")


@pytest.mark.parametrize("task", TASKS)
def test_main_stops_on_the_signal(run, task):
    flag = threading.Event()
    flag.set()
    hub = run(task, [{"key": "t-1", "payload": {}}], flag)
    assert hub.done == []
    assert hub.closed == ("failed", "stopped by signal")


@pytest.mark.parametrize("task", ["aptms", "nprocure"])
def test_id_range_is_read_to_its_end(run, task):
    hub = run(task, [{"key": "r-1", "payload": {"start": 1, "n": 3, "skip": [2]}}], threading.Event())
    assert hub.done == [("r-1", "done")] and hub.failures == []


def test_poll_reads_every_page(monkeypatch):
    import aptms
    monkeypatch.setattr(aptms, "row_fields", lambda r: {"procurement_id": r, "indent_id": "0"})
    pages = []

    class P:
        def page(self, start):
            pages.append(start)
            return 250, [str(start)]
    hub, seeded = Hub([]), []
    aptms.run_poll(hub, P(), {"key": "poll-x"}, lambda project, items: seeded.extend(items), "state-tenders-ts")
    assert pages == [0, 100, 200] and len(seeded) == 3
