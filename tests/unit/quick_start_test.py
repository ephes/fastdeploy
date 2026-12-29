"""Keep the documented first steps working when they are copied literally."""

import re
import subprocess
from pathlib import Path

import pytest

from deploy.config import Settings

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("page", ["README.md", "docs/index.md"])
def test_quick_start_writes_a_complete_env_file(page: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    block = re.search(r"^cat >> \.env <<EOF\n.*?^EOF\n", (ROOT / page).read_text(encoding="utf-8"), re.M | re.S)
    assert block is not None
    path = "/opt/with space/bin:/usr/bin:/bin"
    subprocess.run(["sh", "-c", block[0]], cwd=tmp_path, env={"PATH": path, "USER": "newcomer"}, check=True)

    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.delenv("SERVICES_ROOT", raising=False)
    settings = Settings(_env_file=tmp_path / ".env")  # type: ignore[call-arg]
    assert settings.path_for_deploy == path
    assert settings.origins == ["http://localhost:5173"]
    assert settings.services_root == ROOT / "services_development"
    assert settings.service_token_admin_users == ["newcomer"]
    assert settings.sudo_user == "newcomer"


def test_readme_and_documentation_show_the_same_quick_start() -> None:
    readme, index = ((ROOT / page).read_text(encoding="utf-8") for page in ("README.md", "docs/index.md"))
    steps = re.compile(r"^```shell\ngit clone .*^just dev\n```$", re.M | re.S)
    assert steps.findall(readme) == steps.findall(index) != []


@pytest.mark.parametrize("config", sorted((ROOT / "services_development").glob("*/config.json")), ids=str)
def test_example_services_need_no_extra_shell(config: Path) -> None:
    script = config.with_name("deploy.sh")
    assert script.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    assert script.stat().st_mode & 0o111
