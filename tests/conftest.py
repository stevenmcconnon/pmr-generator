"""Shared fixtures. Every run here is made with no API key, so the tests need no network and no credit."""

import shutil
from pathlib import Path

import pytest

from pmr import pipeline

INPUTS = Path(__file__).parent.parent / "inputs"


@pytest.fixture(autouse=True)
def no_keys(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # the model cache is written under the working directory


@pytest.fixture(scope="session")
def golden(tmp_path_factory):
    """One run on the supplied 4Q25 package: (review state, run folder, graph state)."""
    mp = pytest.MonkeyPatch()
    mp.delenv("ANTHROPIC_API_KEY", raising=False)
    mp.delenv("OPENAI_API_KEY", raising=False)
    out = tmp_path_factory.mktemp("golden")
    review = pipeline.start("CPERS", "4Q25", INPUTS, out)
    mp.undo()
    folder = pipeline.run_dir(out, "CPERS", "4Q25")
    return review, folder, pipeline.state_of(folder)


@pytest.fixture
def package(tmp_path):
    """A private copy of the inputs that a test may damage."""
    return Path(shutil.copytree(INPUTS, tmp_path / "inputs"))


@pytest.fixture
def inputs():
    return INPUTS
