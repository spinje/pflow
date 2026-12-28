"""Non-retriable file errors and quiet failure logging for the file nodes."""

import logging
from pathlib import Path

from pflow.nodes.file import CopyFileNode, MoveFileNode, ReadFileNode


def _count_exec_calls(node):
    calls = []
    original_exec = node.exec

    def counting_exec(prep_res):
        calls.append(prep_res)
        return original_exec(prep_res)

    node.exec = counting_exec
    return calls


def _noisy_file_logs(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name.startswith("pflow.nodes.file") and r.levelno >= logging.WARNING]


def test_read_missing_file_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    node = ReadFileNode()
    node.wait = 0
    node.set_params({"file_path": str(tmp_path / "missing.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "does not exist" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []


def test_read_directory_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    folder = tmp_path / "folder"
    folder.mkdir()
    node = ReadFileNode()
    node.wait = 0
    node.set_params({"file_path": str(folder)})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "is a directory, not a file" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []


def test_read_path_under_a_file_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    plain_file = tmp_path / "plain.txt"
    plain_file.write_text("not a directory", encoding="utf-8")
    node = ReadFileNode()
    node.wait = 0
    node.set_params({"file_path": str(plain_file / "child.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "parent path component is not a directory" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []


def test_copy_missing_source_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    node = CopyFileNode()
    node.wait = 0
    node.set_params({"source_path": str(tmp_path / "missing.txt"), "dest_path": str(tmp_path / "out.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "does not exist" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []
    assert not (tmp_path / "out.txt").exists()


def test_copy_destination_parent_is_a_file_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    source = tmp_path / "source.txt"
    source.write_text("content", encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    node = CopyFileNode()
    node.wait = 0
    node.set_params({"source_path": str(source), "dest_path": str(blocker / "out.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "not a directory" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_move_missing_source_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    node = MoveFileNode()
    node.wait = 0
    node.set_params({"source_path": str(tmp_path / "missing.txt"), "dest_path": str(tmp_path / "out.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "does not exist" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []


def test_move_destination_parent_is_a_file_fails_once_without_error_log(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="pflow.nodes.file")
    source = tmp_path / "source.txt"
    source.write_text("content", encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    node = MoveFileNode()
    node.wait = 0
    node.set_params({"source_path": str(source), "dest_path": str(blocker / "out.txt")})
    calls = _count_exec_calls(node)
    shared: dict = {}

    action = node.run(shared)

    assert action == "error"
    assert len(calls) == 1
    assert "not a directory" in shared["error"].lower()
    assert "after 3 attempts" not in shared["error"]
    assert _noisy_file_logs(caplog) == []
    assert source.exists()
