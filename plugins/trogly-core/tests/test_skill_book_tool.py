import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trogly_books  # noqa: E402
import trogly_state  # noqa: E402
from trogly_state import TroglyError  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "books"
ERRORS = [TroglyError("RAID is not running."), OSError("disk unplugged"), ValueError("config is not JSON")]
AGENT = "no-such-folder/Trogly.Agent.exe"


@pytest.fixture
def mcp_module(tmp_path, monkeypatch):
    import trogly_mcp

    state_dir = tmp_path / "data" / "state"
    state_dir.mkdir(parents=True)
    (tmp_path / "data" / "knowledge").mkdir()
    shutil.copy(FIXTURES / "knowledge.json", tmp_path / "data" / "knowledge" / "knowledge.json")
    shutil.copy(FIXTURES / "state.json", state_dir / "trogly-state.json")
    monkeypatch.setenv("TROGLY_HOME", str(tmp_path))
    return trogly_mcp


def patch_reads(monkeypatch, agent=None, account=None, progress=None):
    """Replaces the three game reads; each is a callable or an exception to raise. Returns the calls made."""
    calls = []

    def fake(name, behaviour, default):
        def run(*args, **kwargs):
            calls.append(name)
            if isinstance(behaviour, BaseException):
                raise behaviour
            return default if behaviour is None else behaviour

        return run

    monkeypatch.setattr(trogly_state, "configured_agent_path", fake("agent", agent, AGENT))
    monkeypatch.setattr(trogly_state, "refresh_account", fake("account", account, {}))
    monkeypatch.setattr(trogly_books, "read_fresh_progress", fake("progress", progress, []))
    return calls


@pytest.mark.parametrize("error", ERRORS[:2], ids=lambda e: type(e).__name__)
def test_agent_location_errors_become_a_warning_and_skip_the_reads(mcp_module, monkeypatch, error):
    calls = patch_reads(monkeypatch, agent=error)
    result = mcp_module.skill_book_plan()
    assert "error" not in result and result["recommendations"]
    reason = str(error).rstrip(".")
    assert result["warnings"] == [
        f"Could not read the Agent location from data/config.json ({reason}). Using the last saved reads."]
    assert calls == ["agent"]


@pytest.mark.parametrize("error, warning", [
    (ValueError("Expecting value: line 1 column 1"), trogly_books.CONFIG_NOT_JSON),
    (AttributeError("'list' object has no attribute 'get'"), trogly_books.CONFIG_NOT_VALID),
    (TypeError("unhashable"), trogly_books.CONFIG_NOT_VALID),
], ids=["ValueError", "AttributeError", "TypeError"])
def test_unreadable_config_errors_become_short_warnings(mcp_module, monkeypatch, error, warning):
    calls = patch_reads(monkeypatch, agent=error)
    result = mcp_module.skill_book_plan()
    assert "error" not in result and result["recommendations"]
    assert result["warnings"] == [warning] and calls == ["agent"]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_account_read_errors_become_a_warning(mcp_module, monkeypatch, error):
    calls = patch_reads(monkeypatch, account=error)
    result = mcp_module.skill_book_plan()
    assert "error" not in result and result["recommendations"]
    reason = str(error).rstrip(".")
    assert result["warnings"] == [
        f"Could not read the account now ({reason}). Using the last saved account read."]
    assert ".)" not in result["warnings"][0]
    assert calls == ["agent", "account", "progress"]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_event_read_errors_become_a_warning(mcp_module, monkeypatch, error):
    patch_reads(monkeypatch, progress=error)
    result = mcp_module.skill_book_plan()
    assert "error" not in result and result["timing"]["verdict"] == "unknown"
    reason = str(error).rstrip(".")
    assert result["warnings"] == [f"Could not read events now ({reason}). Timing is unknown until a read works."]


def test_progress_warnings_are_returned(mcp_module, monkeypatch):
    patch_reads(monkeypatch, progress=["Could not read the game now (x). Using the last saved quest read."])
    assert mcp_module.skill_book_plan()["warnings"] == [
        "Could not read the game now (x). Using the last saved quest read."]


def test_refresh_off_skips_every_read(mcp_module, monkeypatch):
    calls = patch_reads(monkeypatch)
    result = mcp_module.skill_book_plan(refresh=False)
    assert calls == [] and result["warnings"] == []


def test_refresh_on_reads_with_the_configured_agent(mcp_module, monkeypatch):
    seen = []
    monkeypatch.setattr(trogly_state, "configured_agent_path", lambda: AGENT)
    monkeypatch.setattr(trogly_state, "refresh_account", lambda path: seen.append(("account", path)))
    monkeypatch.setattr(trogly_books, "read_fresh_progress", lambda path: seen.append(("progress", path)) or [])
    assert mcp_module.skill_book_plan()["warnings"] == []
    assert seen == [("account", AGENT), ("progress", AGENT)]


def test_real_reads_failing_still_return_advice(mcp_module, monkeypatch, tmp_path):
    (tmp_path / "data" / "config.json").write_text(json.dumps({"agent_path": str(tmp_path / "missing.exe")}),
                                                   encoding="utf-8")
    monkeypatch.delenv("TROGLY_AGENT_PATH", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the Agent must not run"))
    result = mcp_module.skill_book_plan()
    assert "error" not in result and len(result["warnings"]) == 2
    assert "no longer at" in result["warnings"][0] and "no longer at" in result["warnings"][1]


def test_tool_passes_rarity_limit_and_focus_through(mcp_module, monkeypatch):
    patch_reads(monkeypatch)
    result = mcp_module.skill_book_plan(refresh=False, rarity="Epic", limit=1, focus_champions=["Fodder"],
                                        focus_label="Doom Tower")
    assert len(result["recommendations"]) == 1 and result["stock"] == {"Epic": 2}
    assert [r["champion"] for r in result["focus"]] == ["Fodder"]
    assert result["focus_priority"]["place"] == "Doom Tower"


def test_advice_errors_come_back_as_an_error(mcp_module, monkeypatch):
    patch_reads(monkeypatch)
    assert "Unknown tome rarity" in mcp_module.skill_book_plan(refresh=False, rarity="Uncommon")["error"]


def test_agent_path_to_a_folder_says_so_and_skips_the_reads(mcp_module, monkeypatch, tmp_path):
    calls = patch_reads(monkeypatch, agent=str(tmp_path))
    result = mcp_module.skill_book_plan()
    assert result["warnings"] == ["The saved Agent path points to a folder, not Trogly.Agent.exe. Call set_agent_path "
                                  "with the full path to Trogly.Agent.exe; using the last saved reads."]
    assert calls == ["agent"]


def test_corrupt_config_names_the_config_file(mcp_module, monkeypatch, tmp_path):
    (tmp_path / "data" / "config.json").write_text("{not json", encoding="utf-8")
    monkeypatch.delenv("TROGLY_AGENT_PATH", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the Agent must not run"))
    result = mcp_module.skill_book_plan()
    assert "error" not in result
    assert result["warnings"] == ["data/config.json isn't valid JSON, so Trogly can't find the Agent; using the last "
                                  "saved reads. Delete data/config.json, then call set_agent_path."]


@pytest.mark.parametrize("config", ["[1, 2]", "null", '"x"', '{"agent_path": 5}', '{"agent_path": ["a"]}'])
def test_config_that_is_not_a_trogly_config_becomes_a_warning(mcp_module, monkeypatch, tmp_path, config):
    (tmp_path / "data" / "config.json").write_text(config, encoding="utf-8")
    monkeypatch.delenv("TROGLY_AGENT_PATH", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the Agent must not run"))
    result = mcp_module.skill_book_plan()
    assert "error" not in result and result["recommendations"]
    assert result["warnings"] == [trogly_books.CONFIG_NOT_VALID]
    assert result["warnings"][0] == ("data/config.json isn't a valid Trogly config, so Trogly can't find the Agent; "
                                     "using the last saved reads. Delete data/config.json, then call set_agent_path.")


def test_empty_agent_path_asks_for_the_agent_not_about_a_folder(mcp_module, monkeypatch):
    monkeypatch.delenv("TROGLY_AGENT_PATH", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the Agent must not run"))
    result = mcp_module.skill_book_plan()
    assert "error" not in result and len(result["warnings"]) == 2
    assert all("doesn't know where the Agent is yet" in w for w in result["warnings"])
    assert not any("points to a folder" in w for w in result["warnings"])
