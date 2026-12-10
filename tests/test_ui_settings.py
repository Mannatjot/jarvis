"""Settings for the floating avatar, and the updater that writes tray choices into local_settings.toml."""

import tomllib

from config.local_update import set_local
from config.settings import Settings


def test_defaults():
    s = Settings()
    assert s.ui.hide_after == 10 and s.ui.summon_hotkey == "ctrl+alt+j"
    assert s.ui.speak_typed_replies is False and s.ui.avatar_size == 96
    assert s.voice.wake_enabled is True


def test_set_local_keeps_comments(tmp_path):
    p = tmp_path / "local_settings.toml"
    p.write_text('# mine\n[n8n]\nhome_place = "Springfield"  # city\n', encoding="utf-8")
    set_local("voice", "wake_enabled", False, p)
    set_local("n8n", "home_place", "Pune", p)
    text = p.read_text(encoding="utf-8")
    assert "# mine" in text and 'home_place = "Pune"' in text and "[voice]\nwake_enabled = false" in text
    data = tomllib.loads(text)
    assert data == {"n8n": {"home_place": "Pune"}, "voice": {"wake_enabled": False}}


def test_set_local_replaces_only_in_its_section(tmp_path):
    p = tmp_path / "local_settings.toml"
    p.write_text('[a]\nx = 1\n\n[b]\nx = 2\n', encoding="utf-8")
    set_local("b", "x", 5, p)
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {"a": {"x": 1}, "b": {"x": 5}}


def test_set_local_removes(tmp_path):
    p = tmp_path / "local_settings.toml"
    p.write_text('[voice]\ninput_device = "Old mic"\nwake_enabled = true\n', encoding="utf-8")
    set_local("voice", "input_device", None, p)
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {"voice": {"wake_enabled": True}}


def test_set_local_quotes_paths(tmp_path):
    p = tmp_path / "missing.toml"
    set_local("voice", "input_device", 'Mic (Realtek) "USB" \\ 2', p)
    assert tomllib.loads(p.read_text(encoding="utf-8"))["voice"]["input_device"] == 'Mic (Realtek) "USB" \\ 2'
