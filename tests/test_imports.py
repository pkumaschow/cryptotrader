"""Every module must import cleanly.

The TUI is not exercised by any other test, so a renamed helper broke
`--tui` with an ImportError while the whole suite stayed green.
"""
from __future__ import annotations

import importlib
import pkgutil

import pytest

import cryptotrader

MODULES = sorted(
    m.name for m in pkgutil.walk_packages(cryptotrader.__path__, prefix="cryptotrader.")
)


def test_walk_finds_the_tui():
    assert "cryptotrader.tui.app" in MODULES


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)
