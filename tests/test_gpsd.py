"""Finding gpsd when it is not on the PATH, as on Debian, and saying how to install it."""

from pathlib import Path

import pytest

from asterpipe import gpsd


def _program(folder: Path, name: str) -> Path:
    path = folder / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A PATH and an sbin folder of our own, both empty, in place of the system's."""
    path, sbin = tmp_path / "bin", tmp_path / "sbin"
    path.mkdir()
    sbin.mkdir()
    monkeypatch.setenv("PATH", str(path))
    monkeypatch.setattr(gpsd, "SBIN_DIRS", (str(sbin),))
    return path, sbin


def test_gpsd_on_the_path_comes_first(folders):
    path, sbin = folders
    expected = _program(path, "gpsd")
    _program(sbin, "gpsd")
    assert gpsd.find_gpsd() == str(expected)


def test_gpsd_off_the_path_is_found_in_sbin(folders):
    _, sbin = folders
    expected = _program(sbin, "gpsd")
    assert gpsd.find_gpsd() == str(expected)


def test_without_gpsd_there_is_nothing_to_find(folders):
    assert gpsd.find_gpsd() is None


@pytest.mark.parametrize(
    ("manager", "command"),
    [("pacman", "sudo pacman -S gpsd"), ("apt", "sudo apt install gpsd")],
)
def test_the_install_step_uses_the_package_manager_there_is(folders, manager, command):
    path, _ = folders
    _program(path, manager)
    assert gpsd.install_step() == f"Install gpsd:\n`{command}`"


def test_without_a_known_package_manager_the_step_names_the_package(folders):
    assert gpsd.install_step() == "Install your distribution's gpsd package."
