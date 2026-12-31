import shutil
import time

import pytest

from castellan.config import CONFIG_VERSION, Config, ConfigError, locations, read_yaml, set_value, template
from castellan.schema import FILES, SETTINGS


@pytest.fixture
def cfg(home):
    c = Config()
    c.ensure_dirs()
    return c


def test_templates_cover_every_setting_and_change_nothing(cfg):
    for file in FILES:
        assert all(v is None for v in read_yaml(template(file)).values()), file
        for s in (s for s in SETTINGS.values() if s.file == file):  # each commented default is valid once uncommented
            text = set_value(template(file), s.path, s.default)
            group, key = s.path.split(".")
            assert read_yaml(text)[group] == {key: s.default}, s.path
            assert set_value(text, s.path, s.default, comment_out=True) == template(file), s.path
    assert not cfg.problems and all(not d["overridden"] for d in cfg.describe())


def test_edits_keep_comments_and_name_their_source(cfg):
    path = cfg.config_dir / "providers/routing.yaml"
    path.write_text("# my notes\nrouting:\n  # keep me\n  fallback: false  # reason\n")
    cfg.reload()
    cfg.configure({"routing.policies.coding": ["ollama/auto"], "routing.default": "claude/opus"})
    text = path.read_text()
    assert "# my notes" in text and "# keep me" in text and "# reason" in text
    assert cfg.get("routing.policies")["coding"] == ["ollama/auto"] and cfg.get("routing.policies")["research"][0] == "claude/default"
    assert cfg.source("routing.default") == "providers/routing.yaml" and cfg.source("routing.learned") == "default"
    cfg.configure({"routing.default": None})
    assert cfg.get("routing.default") == "auto" and cfg.source("routing.default") == "default"


@pytest.mark.parametrize("file,text,message", [
    ("tasks/tasks.yaml", "limits:\n  max_turns: many\n", "expects a number"),
    ("tasks/tasks.yaml", "limits:\n  max_turn: 3\n", "unknown setting limits.max_turn"),
    ("tasks/tasks.yaml", "limits: [\n", "line"),
    ("tasks/tasks.yaml", "limits:\n  max_turns: 1\n  max_turns: 2\n", "twice"),
    ("tasks/tasks.yaml", "discord:\n  prefix: x\n", "belongs in discord/discord.yaml"),
    ("providers/routing.yaml", "routing:\n  policies:\n    coding: [nope/x]\n", "not a model"),
    ("security/access-control.yaml", "access:\n  accounts: [my-ipad]\n", "'my-ipad' is not a Discord ID"),
    ("agent/system-prompt.md", "Hello {{nobody}}", "unknown placeholder"),
    ("agents/developer.yaml", "description: Codes things\ninstructions: Write code\ntools: [root]\n", "unknown tool group"),
    ("agent/instructions.md", "use sk-or-v1-abcdefabcdefabcdef", "credential")])
def test_invalid_files_are_refused_and_the_running_configuration_stays(cfg, file, text, message):
    before = cfg.data
    with pytest.raises(ConfigError, match=message):
        cfg.save(file, text)
    (cfg.config_dir / file).write_text(text)
    with pytest.raises(ConfigError, match=message):
        cfg.reload()
    assert cfg.data == before and cfg.problems


def test_a_start_with_a_broken_file_uses_its_last_valid_version(cfg, home):
    cfg.configure({"limits.max_turns": 33})
    path = cfg.config_dir / "tasks/tasks.yaml"
    path.write_text(path.read_text() + "\nlimits: oops\n")
    again = Config()
    assert again.get("limits.max_turns") == 33 and again.problems[0]["file"] == "tasks/tasks.yaml"
    assert "oops" in path.read_text()  # the owner's edit is still there to fix


def test_versions_compare_and_restore(cfg):
    cfg.save("agent/personality.md", "Be formal.")
    time.sleep(0.002)
    cfg.save("agent/personality.md", "Be casual.")
    versions = cfg.versions("agent/personality.md")
    texts = [cfg.version_text("agent/personality.md", v["id"]) for v in versions]
    assert texts[0] == "Be casual.\n" and "Be formal.\n" in texts and len(texts) == 3
    with pytest.raises(ValueError):
        cfg.version_text("agent/personality.md", "../../secrets/castellan.env")
    with pytest.raises(ValueError):
        cfg.read("../data/secrets/castellan.env")


def test_a_new_agent_is_discovered_from_its_file(cfg):
    (cfg.config_dir / "agents/translator.yaml").write_text("description: Translates texts\ninstructions: Translate faithfully.\ntools: [web]\nmodel: ollama/auto\n")
    assert cfg.changed() and cfg.reload() == ["agents/translator.yaml"]
    assert cfg.agents["translator"]["memory"] == "full" and not cfg.changed()
    with pytest.raises(ValueError, match="bundled"):
        cfg.delete_agent("developer")
    cfg.delete_agent("translator")
    assert "translator" not in cfg.agents
    with pytest.raises(ConfigError, match="cannot be turned off"):
        cfg.save("agents/chat.yaml", cfg.read("agents/chat.yaml") + "enabled: false\n")


def test_upgrades_refresh_untouched_files_only(cfg, monkeypatch):
    cfg.save("agent/personality.md", "Mine.")
    shipped = Config.default_text
    monkeypatch.setattr(Config, "default_text", lambda self, f: "New release text.\n" if f in ("agent/personality.md", "agent/behavior.md") else shipped(self, f))
    cfg.ensure_files()
    assert cfg.read("agent/personality.md") == "Mine.\n" and cfg.read("agent/behavior.md") == "New release text.\n"


def test_layout_migrations_run_once_after_a_backup(cfg):
    ran = []
    cfg.migrate_files(CONFIG_VERSION + 1, {CONFIG_VERSION + 1: ran.append})
    cfg.migrate_files(CONFIG_VERSION + 1, {CONFIG_VERSION + 1: ran.append})
    assert ran == [cfg.config_dir] and list((cfg.home / "backups").glob(f"config-layout-{CONFIG_VERSION}-*"))
    with pytest.raises(RuntimeError, match="newer release"):
        cfg.migrate_files(CONFIG_VERSION)


def test_agents_get_the_mcp_group_also_after_an_undone_update(cfg):
    """Then the record of shipped files is newer than the files. Edited files stay as they are."""
    chat, general = (cfg.config_dir / f"agents/{n}.yaml" for n in ("chat", "general"))
    chat.write_text(chat.read_text().replace(", mcp]", "]"))
    general.write_text(general.read_text().replace(", mcp]", "]") + "# mine\n")
    (cfg.config_dir / "VERSION").write_text("1\n")
    cfg.ensure_files()
    assert "mcp" not in chat.read_text()  # so the record alone is not enough
    cfg.migrate_files()
    assert ", mcp]" in chat.read_text() and "mcp" not in general.read_text()


def test_undoing_an_update_brings_back_a_configuration_the_old_version_can_read(cfg, tmp_path):
    from scripts.bootguard import restore_config

    saved = tmp_path / "saved"
    shutil.copytree(cfg.config_dir, saved)
    (saved / "VERSION").write_text("1\n")
    cfg.save("agent/personality.md", "Changed since the update.")
    said = restore_config(cfg.config_dir, saved, everything=False)
    assert "was restored" in said[0] and "Changed since" not in cfg.read("agent/personality.md")
    assert "Changed since" in (next(tmp_path.rglob("*.failed-update-*")) / "agent/personality.md").read_text()


def test_locations_are_separate_and_follow_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("CASTELLAN_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    config, data, logs = locations()
    assert (config, data, logs) == (tmp_path / ".config/castellan", tmp_path / ".local/share/castellan", tmp_path / ".local/state/castellan/logs")
    monkeypatch.setenv("CASTELLAN_CONFIG_DIR", "/etc/castellan")
    assert str(locations()[0]) == "/etc/castellan"


def test_settings_of_earlier_versions_do_not_make_a_file_invalid(home):
    from castellan.config import Config

    cfg = Config(home)
    cfg.ensure_dirs()
    (cfg.config_dir / "security/access-control.yaml").write_text(
        "access:\n  owner_id: 111111111111111111\n  members_enabled: true\n  member_tools: [web]\n  member_daily_requests: 5\n")
    cfg = Config(home)
    assert cfg.problems == [] and cfg.get("access.owner_id") == 111111111111111111
