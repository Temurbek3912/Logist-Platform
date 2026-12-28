"""
Тесты настройки CORS (app/cors_config.py) и того, что она реально
подключена в app/main.py. Без fastapi — разбор списка чистый.

Сам заголовок ответа на настоящий preflight-запрос здесь НЕ проверяется
(нужен установленный fastapi) — проверяется, что middleware зарегистрирован
и получает именно этот список.

Запуск: cd backend && python3 tests/test_cors.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.cors_config import DEFAULT_ORIGINS, parse_cors_origins  # noqa: E402


def test_default_covers_all_three_dev_apps_on_both_hosts():
    for port in (5173, 5174, 5175):  # диспетчер, клиент, водитель
        assert f"http://localhost:{port}" in DEFAULT_ORIGINS
        assert f"http://127.0.0.1:{port}" in DEFAULT_ORIGINS
    assert len(DEFAULT_ORIGINS) == 6


def test_unset_or_blank_means_defaults_not_deny_all():
    assert parse_cors_origins(None) == DEFAULT_ORIGINS
    assert parse_cors_origins("") == DEFAULT_ORIGINS
    assert parse_cors_origins("   ") == DEFAULT_ORIGINS
    assert parse_cors_origins(" , ,") == DEFAULT_ORIGINS


def test_explicit_list_replaces_defaults():
    got = parse_cors_origins("https://driver.example.com,https://track.example.com")
    assert got == ["https://driver.example.com", "https://track.example.com"]
    assert "http://localhost:5173" not in got  # заданное — это ВСЁ, что разрешено


def test_whitespace_trailing_slash_and_duplicates_are_cleaned():
    got = parse_cors_origins(" http://192.168.1.10:5175/ , http://192.168.1.10:5175,https://a.b/ ")
    assert got == ["http://192.168.1.10:5175", "https://a.b"]  # «…/» никогда не совпал бы с Origin браузера


def test_wildcard_and_null_pass_through_when_explicit():
    assert parse_cors_origins("*") == ["*"]
    assert parse_cors_origins("null,http://localhost:5173") == ["null", "http://localhost:5173"]
    assert "null" not in DEFAULT_ORIGINS and "*" not in DEFAULT_ORIGINS  # по умолчанию — осознанно нет


def test_returns_a_copy_defaults_cannot_be_mutated_by_callers():
    a = parse_cors_origins(None)
    a.append("http://evil.example")
    assert "http://evil.example" not in parse_cors_origins(None)
    assert "http://evil.example" not in DEFAULT_ORIGINS


def test_main_registers_cors_middleware_with_env_driven_list():
    src = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "from fastapi.middleware.cors import CORSMiddleware" in src
    assert "app.add_middleware(" in src and "CORSMiddleware" in src
    assert 'parse_cors_origins(os.environ.get("CORS_ORIGINS"))' in src
    # middleware зарегистрирован ДО подключения роутеров
    assert src.index("add_middleware") < src.index("app.include_router(orders.router)")


def test_compose_passes_cors_origins_to_backend():
    compose = (ROOT.parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "CORS_ORIGINS:" in compose


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
