from __future__ import annotations

import os
import subprocess
from pathlib import Path

RUNTIME_CONFIG = Path("scripts/runtime-config.sh")


def parse_boolean(value: str | None) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    if value is None:
        environment.pop("TEST_BOOLEAN", None)
    else:
        environment["TEST_BOOLEAN"] = value
    return subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; parse_boolean_env TEST_BOOLEAN false',
            "bash",
            str(RUNTIME_CONFIG),
        ],
        env=environment,
        capture_output=True,
        text=True,
    )


def test_shell_boolean_parser_defaults_for_unset_or_empty_values() -> None:
    assert parse_boolean(None).stdout == "false\n"
    assert parse_boolean("").stdout == "false\n"


def test_shell_boolean_parser_accepts_case_insensitive_values() -> None:
    assert parse_boolean("TRUE").stdout == "true\n"
    assert parse_boolean("False").stdout == "false\n"


def test_shell_boolean_parser_rejects_non_boolean_values() -> None:
    result = parse_boolean("1")

    assert result.returncode == 2
    assert "TEST_BOOLEAN must be true or false" in result.stderr


def shell_snapshot_name(source: str | None) -> str:
    environment = os.environ.copy()
    environment.pop("SNAPSHOT_SOURCE", None)
    if source is not None:
        environment["SNAPSHOT_SOURCE"] = source
    return subprocess.run(
        ["bash", "-c", 'source "$1"; snapshot_name', "bash", str(RUNTIME_CONFIG)],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_archive_name_says_which_format_the_source_yields() -> None:
    from shared.snapshot_name import snapshot_name

    assert snapshot_name("upstream") == "nano-ledger-snapshot.7z"
    assert snapshot_name("nano-node") == "nano-ledger-snapshot.ldb.zst"


def test_shell_and_python_agree_on_the_archive_name() -> None:
    from shared.snapshot_name import snapshot_name

    assert shell_snapshot_name(None) == snapshot_name("upstream")
    assert shell_snapshot_name("upstream") == snapshot_name("upstream")
    assert shell_snapshot_name("nano-node") == snapshot_name("nano-node")
