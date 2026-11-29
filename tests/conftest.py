import pytest

from edge.backends.headless import HeadlessBackend
from edge.engine import Runner
from edge.model import Experiment
from edge.runtime import Session


def make_exp(d, tmp_path=None):
    return Experiment.from_dict(d, base_dir=tmp_path)


def run_headless(exp_dict, tmp_path, script=None, vp=None, simulate=False, **backend_kw):
    """Run an experiment on the headless backend. ``script(backend)`` can schedule input up front."""
    exp = Experiment.from_dict(exp_dict, base_dir=tmp_path)
    be = HeadlessBackend(size=tuple(exp.settings["window"]["size"]), **backend_kw)
    if script:
        script(be)
    session = Session(exp, be, data_dir=tmp_path / "data", virtual_participant=vp, simulate_devices=simulate,
                      log=lambda *a: None)
    runner = Runner(session)
    summary = runner.run()
    return summary, session, be


def pytest_configure(config):
    config.addinivalue_line("markers", "feature_defaults: run with EDGE's own feature defaults (the assistant off), "
                                       "not with the assistant turned on for the test")


@pytest.fixture(autouse=True)
def _assistant_on_for_tests(request, monkeypatch):
    """The assistant is off by default (edge/features.py); the suite exercises it, so it is turned on here the way a
    lab would (EDGE_FEATURES), also for subprocesses. Tests of the defaults use @pytest.mark.feature_defaults."""
    if request.node.get_closest_marker("feature_defaults") is None:
        monkeypatch.setenv("EDGE_FEATURES", "assistant=on")
    else:
        monkeypatch.delenv("EDGE_FEATURES", raising=False)


@pytest.fixture
def run(tmp_path):
    def _run(d, **kw):
        return run_headless(d, tmp_path, **kw)
    return _run
