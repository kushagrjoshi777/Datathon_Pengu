import shutil
from pathlib import Path

import pytest

from src.config import ROOT, Settings
from src.data_loader import load_dataset


@pytest.fixture(scope="session")
def ds():
    return load_dataset(ROOT / "data")


@pytest.fixture
def data_copy(tmp_path) -> Path:
    """A disposable copy of data/, safe to damage."""
    return Path(shutil.copytree(ROOT / "data", tmp_path / "data"))


@pytest.fixture
def offline() -> Settings:
    return Settings(api_key="")
