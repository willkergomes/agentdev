"""Unit tests for `agentdev playbook` CLI subcommands."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentdev.cli.main import main


def test_playbook_cli_lifecycle_and_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["playbook", "presets"]) == 0
    presets_out = capsys.readouterr().out
    assert "feature-kickoff" in presets_out
    assert "cross-repo-evolution" in presets_out

    uninit = tmp_path / "uninit"
    assert main(["playbook", "list", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out

    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    assert main(["playbook", "list", "--home", str(home)]) == 0
    assert "no playbook runs" in capsys.readouterr().out

    assert main(["playbook", "run", "--preset", "unknown-pb", "--home", str(home)]) == 1
    assert "Unknown playbook preset" in capsys.readouterr().out

    assert (
        main(
            [
                "playbook",
                "run",
                "--preset",
                "feature-kickoff",
                "--duration",
                "10m",
                "--max-rounds",
                "2",
                "--max-cost-usd",
                "0.00",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    run_out = capsys.readouterr().out
    assert "mode=simulate" in run_out
    assert "status=SUCCEEDED" in run_out

    # Load from UTF-8 BOM JSON file
    pb_file = tmp_path / "custom_pb.json"
    pb_file.write_bytes(
        (
            '\ufeff{"name": "bom-pb", '
            '"cast": [{"role_id": "tester", "council_seat": "MAINTAINER"}]}'
        ).encode("utf-8")
    )
    assert main(["playbook", "run", "--file", str(pb_file), "--home", str(home)]) == 0
    assert "bom-pb" in capsys.readouterr().out

    missing_file = tmp_path / "missing.json"
    assert main(["playbook", "run", "--file", str(missing_file), "--home", str(home)]) == 1
    assert "not found" in capsys.readouterr().out

    assert main(["playbook", "list", "--home", str(home)]) == 0
    assert "feature-kickoff" in capsys.readouterr().out

    assert main(["playbook", "status", "1", "--home", str(home)]) == 0
    assert "Playbook #1" in capsys.readouterr().out
    assert main(["playbook", "status", "999", "--home", str(home)]) == 1

    export_file = tmp_path / "out_scenarios.json"
    assert (
        main(
            [
                "playbook",
                "report",
                "1",
                "--export-scenarios",
                str(export_file),
                "--home",
                str(home),
            ]
        )
        == 0
    )
    assert "Playbook Run #1" in capsys.readouterr().out
    assert export_file.is_file()
    assert main(["playbook", "report", "999", "--home", str(home)]) == 1
