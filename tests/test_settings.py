import pytest
from pydantic import ValidationError

from config.settings import OllamaSettings, SettingsError, load_settings


def test_defaults_load_from_repo_file():
    s = load_settings()
    assert s.ollama.model == "qwen2.5:7b"
    assert s.ollama.url.startswith("http://127.0.0.1")


def test_local_file_overrides_only_given_keys(tmp_path):
    default = tmp_path / "settings.toml"
    default.write_text('[ollama]\nmodel = "qwen2.5:7b"\nnum_ctx = 4096\n', encoding="utf-8")
    local = tmp_path / "local.toml"
    local.write_text("[ollama]\nnum_ctx = 8192\n", encoding="utf-8")
    s = load_settings(default, local)
    assert s.ollama.num_ctx == 8192
    assert s.ollama.model == "qwen2.5:7b"


def test_missing_local_file_is_fine(tmp_path):
    s = load_settings(tmp_path / "none.toml", tmp_path / "also-none.toml")
    assert s.ollama.model == "qwen2.5:7b"


def test_unknown_key_is_rejected(tmp_path):
    f = tmp_path / "settings.toml"
    f.write_text("[ollama]\nmodle = \"typo\"\n", encoding="utf-8")
    with pytest.raises(SettingsError, match="modle"):
        load_settings(f, tmp_path / "none.toml")


def test_file_with_byte_order_mark_is_accepted(tmp_path):
    """PowerShell's Set-Content -Encoding utf8 and some editors add a BOM."""
    local = tmp_path / "local.toml"
    local.write_bytes(b"\xef\xbb\xbf[ollama]\nnum_ctx = 8192\n")
    assert load_settings(tmp_path / "none.toml", local).ollama.num_ctx == 8192


def test_broken_toml_names_the_file(tmp_path):
    local = tmp_path / "local.toml"
    local.write_text("[ollama\nurl = ", encoding="utf-8")
    with pytest.raises(SettingsError, match="local.toml"):
        load_settings(tmp_path / "none.toml", local)


def test_remote_url_in_file_gives_readable_error(tmp_path):
    local = tmp_path / "local.toml"
    local.write_text('[ollama]\nurl = "http://192.168.1.50:11434"\n', encoding="utf-8")
    with pytest.raises(SettingsError, match="not this PC"):
        load_settings(tmp_path / "none.toml", local)


@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:11434", "http://[::1]:11434"])
def test_local_urls_allowed(url):
    assert OllamaSettings(url=url).url == url


def test_remote_url_rejected_unless_allowed():
    with pytest.raises(ValidationError, match="not this PC"):
        OllamaSettings(url="http://192.168.1.50:11434")
    assert OllamaSettings(url="http://192.168.1.50:11434", allow_remote=True).allow_remote


def test_garbage_url_rejected():
    with pytest.raises(ValidationError):
        OllamaSettings(url="ftp://127.0.0.1")


def test_settings_file_not_in_utf8_is_a_settings_error(tmp_path):
    import pytest as _pytest
    from config.settings import DEFAULT_FILE, SettingsError, load_settings
    bad = tmp_path / "local.toml"
    bad.write_bytes('[n8n]\nhome_place = "S\xe3o"\n'.encode("cp1252"))
    with _pytest.raises(SettingsError):
        load_settings(DEFAULT_FILE, bad)
