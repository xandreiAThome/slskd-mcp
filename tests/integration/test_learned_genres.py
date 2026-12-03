from __future__ import annotations

from pathlib import Path

import pytest

from slskd_mcp.errors import LearnedGenresTooNew, LearnedGenresUnreadable
from slskd_mcp.state import LearnedGenres


def test_no_file_means_nothing_learned(tmp_path: Path):
    assert LearnedGenres.in_folder(tmp_path).read() == {}


def test_a_remembered_fit_is_read_back(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)

    learned.remember({"hyperpop": "Electronic"})
    learned.remember({"bubblegum bass": "Electronic", 'odd "quoted" genre': "Pop"})

    assert LearnedGenres.in_folder(tmp_path).read() == {
        "hyperpop": "Electronic",
        "bubblegum bass": "Electronic",
        'odd "quoted" genre': "Pop",
    }


def test_the_file_carries_version_1(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)

    learned.remember({"hyperpop": "Electronic"})

    assert learned.path.read_text(encoding="utf-8").startswith("version = 1\n")


def test_a_missing_version_is_read_as_1(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)
    learned.path.write_text('[mappings]\nhyperpop = "Electronic"\n', encoding="utf-8")

    assert learned.read() == {"hyperpop": "Electronic"}


def test_a_newer_version_is_an_error_and_the_file_is_never_overwritten(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)
    newer = 'version = 2\n\n[fits.hyperpop]\ntop = "Electronic"\n'
    learned.path.write_text(newer, encoding="utf-8")

    with pytest.raises(LearnedGenresTooNew):
        learned.read()
    learned.remember({"vaporwave": "Electronic"})

    assert learned.path.read_text(encoding="utf-8") == newer


def test_an_unreadable_file_is_an_error_and_is_left_alone(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)
    learned.path.write_text("this is not = = toml", encoding="utf-8")

    with pytest.raises(LearnedGenresUnreadable):
        learned.read()
    learned.remember({"vaporwave": "Electronic"})

    assert learned.path.read_text(encoding="utf-8") == "this is not = = toml"


def test_a_version_that_is_not_a_number_is_unreadable_not_newer(tmp_path: Path):
    learned = LearnedGenres.in_folder(tmp_path)
    learned.path.write_text('version = "one"\n\n[mappings]\n', encoding="utf-8")

    with pytest.raises(LearnedGenresUnreadable) as raised:
        learned.read()

    assert not isinstance(raised.value, LearnedGenresTooNew)
