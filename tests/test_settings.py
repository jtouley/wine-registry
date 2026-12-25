import re

import pytest

from wine_registry import settings


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    monkeypatch.setattr(
        settings,
        "config",
        lambda name: {"liking_threshold": 7.0, "weights": {"structure": 0.5, "notes": 0.5}},
    )


def test_the_owners_settings_are_laid_over_the_defaults(tmp_path):
    assert settings.recommendations(tmp_path)["liking_threshold"] == 7.0
    (tmp_path / "profile.yaml").write_text("weights: {notes: 0.8}")
    assert settings.recommendations(tmp_path) == {
        "liking_threshold": 7.0,
        "weights": {"structure": 0.5, "notes": 0.8},
    }


def test_null_switches_a_setting_off(tmp_path):
    (tmp_path / "profile.yaml").write_text("liking_threshold:")
    assert settings.recommendations(tmp_path)["liking_threshold"] is None


@pytest.mark.parametrize(
    "text",
    [
        "likes: 8",
        "weights: 0.8",
        "weights:",
        "- 8",
        "weights: {structure: 1, looks: 2}",
        "liking_threshold: high",
        "liking_threshold: true",
        "liking_threshold: {a: 1}",
        "weights: {notes: lots}",
        "weights: {notes: 1",
    ],
)
def test_a_setting_that_does_not_exist_or_has_the_wrong_shape_is_refused(tmp_path, text):
    (tmp_path / "profile.yaml").write_text(text)
    with pytest.raises(ValueError, match="profile.yaml"):
        settings.recommendations(tmp_path)


def test_a_request_names_the_program_and_not_its_owner():
    assert re.fullmatch(r"wine-registry/[\d.]+", settings.USER_AGENT)
