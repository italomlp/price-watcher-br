from pathlib import Path

from price_watcher.config import ensure_default_config, load_yaml_config


def test_ensure_default_config_creates_file_when_missing(tmp_path):
    cfg_path = tmp_path / "config" / "config.yaml"
    assert not cfg_path.exists()

    created = ensure_default_config(cfg_path)
    assert created is True
    assert cfg_path.is_file()

    loaded = load_yaml_config(cfg_path)
    assert "kabum.com.br" in loaded.domain_selectors
    assert len(loaded.priority_domains) > 0


def test_ensure_default_config_preserves_existing_file(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    custom_content = "priority_domains:\n  - minhaloja.com.br\ncatalog_stores: []\nwatches: []\n"
    cfg_path.write_text(custom_content, encoding="utf-8")

    created = ensure_default_config(cfg_path)
    assert created is False
    assert cfg_path.read_text(encoding="utf-8") == custom_content

    loaded = load_yaml_config(cfg_path, create_if_missing=True)
    assert loaded.priority_domains == ["minhaloja.com.br"]


def test_load_yaml_config_create_if_missing_with_fallback(tmp_path):
    cfg_path = tmp_path / "nested" / "config.yaml"
    non_existent_template = Path(tmp_path / "does-not-exist.yaml")

    created = ensure_default_config(cfg_path, template_path=non_existent_template)
    assert created is True
    assert cfg_path.is_file()
    loaded = load_yaml_config(cfg_path)
    assert "amazon.com.br" in loaded.priority_domains
