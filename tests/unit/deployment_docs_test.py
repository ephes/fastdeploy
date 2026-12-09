"""Protect the installation link shared by the three operator entry points."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("page", ["README.md", "docs/cli.md", "docs/auth.md"])
def test_operator_entry_points_link_to_installation(page):
    guide = ROOT / "docs/deployment.md"
    source = ROOT / page
    target = guide.relative_to(source.parent).as_posix()
    assert f"]({target}#installing-fastdeploy)" in source.read_text(encoding="utf-8")
    assert "## Installing FastDeploy\n" in guide.read_text(encoding="utf-8")
