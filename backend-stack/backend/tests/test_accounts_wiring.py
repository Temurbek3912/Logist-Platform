"""
Структурные проверки обвязки учётных записей — разбором исходников (fastapi и Postgres в этой среде нет, и
реальный запрос через них здесь НЕ запускался): порядок действий при входе, что сессия сверяется с базой,
что секреты не уходят в ответы и журнал, что миграция совпадает со схемой. Логика (пароли, сессии, правила
изменения записи) — tests/test_accounts.py; доступ к эндпоинтам — tests/test_auth_policy.py.

Запуск: cd backend && python3 tests/test_accounts_wiring.py
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
APP = ROOT / "app"
DB = ROOT.parent / "db"

from app.services.audit import ACTIONS, clean_detail  # noqa: E402


def src(rel):
    return (APP / rel).read_text(encoding="utf-8")


def func(rel, name):
    text = src(rel)
    tree = ast.parse(text)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    return text, node, ast.get_source_segment(text, node)


def parents(root):
    out = {}
    for node in ast.walk(root):
        for child in ast.iter_child_nodes(node):
            out[child] = node
    return out


def calls(node, name):
    res = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if called == name:
                res.append(n)
    return res


# ------------------------------------------------------------------ вход

def test_login_checks_password_unconditionally_before_the_bootstrap_branch():
    text, fn, body = func("routers/auth.py", "dispatcher_login")
    par = parents(fn)
    verify = calls(fn, "verify_password")
    assert len(verify) == 1
    # scrypt считается всегда: между телом with и вызовом нет условий (ни `if row`, ни `if login`)
    chain, n = [], verify[0]
    while n in par and not isinstance(n, ast.With):
        n = par[n]
        chain.append(type(n).__name__)
    assert not {"If", "IfExp", "BoolOp", "Try", "For", "While"} & set(chain), f"verify_password под условием: {chain}"
    assert isinstance(par[verify[0]], ast.Assign), "результат проверки пароля должен просто присваиваться: ok = verify_password(...)"
    assert [ast.get_source_segment(text, a) for a in verify[0].args] == ['row["password_hash"] if row else None', "payload.password"], \
        "вторым аргументом должен идти хеш или None (тогда scrypt считается для пустышки), а не пропуск вызова"
    assert body.index("verify_password(") < body.index("_bootstrap_admin(")
    m = re.search(r"if not ok and login == BOOTSTRAP_LOGIN and check_dispatcher_password\(cfg, payload\.password\):\s+row = _bootstrap_admin", body)
    assert m, "первый администратор создаётся не только по логину admin И паролю из .env"
    assert len(calls(fn, "_bootstrap_admin")) == 1


def test_login_only_looks_at_dispatcher_and_admin_rows_never_drivers():
    for rel, name in (("routers/auth.py", "dispatcher_login"),):
        _, _, body = func(rel, name)
        assert "role IN ('admin', 'dispatcher')" in body
    # у записей водителей password_hash — заглушка; даже если бы строка водителя попала в выборку, заглушка не пройдёт
    assert "PLACEHOLDER_NOT_FOR_PROD" in src("routers/drivers.py")


def test_failed_login_is_one_response_for_wrong_login_and_wrong_password():
    text, fn, body = func("routers/auth.py", "dispatcher_login")
    raises = [ast.get_source_segment(text, n) for n in ast.walk(fn) if isinstance(n, ast.Raise)]
    codes = sorted(re.findall(r'"code": "(\w+)"', "\n".join(raises)))
    assert codes == ["account_disabled", "invalid_credentials"], codes     # и «слишком много попыток» (_too_many)
    assert sum("_too_many(wait)" in r for r in raises) == 1
    assert body.count('"invalid_credentials"') == 1
    # «отключена» говорится только ПОСЛЕ верного пароля
    assert body.index("if not ok:") < body.index("if not row[\"is_active\"]:")


def test_bootstrap_only_without_an_active_admin_and_is_race_safe():
    _, _, body = func("routers/auth.py", "_bootstrap_admin")
    assert re.search(r"count\(\*\) AS n FROM users WHERE role = 'admin' AND is_active", body)
    assert body.index("if active:") < body.index("INSERT INTO users")
    assert "ON CONFLICT (login) DO UPDATE" in body
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    line = re.search(r"CREATE UNIQUE INDEX users_login_key ON users \(login\)([^;]*);", schema)
    assert line and "WHERE" not in line.group(1), "ON CONFLICT (login) требует НЕчастичного уникального индекса"
    assert "sessions_valid_after = EXCLUDED.sessions_valid_after" in body and "password_hash = EXCLUDED.password_hash" in body


def test_password_change_is_not_a_401_and_revokes_other_sessions():
    text, fn, body = func("routers/auth.py", "change_password")
    raises = [ast.get_source_segment(text, n) for n in ast.walk(fn) if isinstance(n, ast.Raise)]
    assert not any("401" in r for r in raises), "401 приложение понимает как «сессия кончилась» и разлогинит человека"
    assert any("403" in r and '"wrong_current_password"' in r for r in raises)
    assert any("422" in r and '"weak_password"' in r for r in raises)
    assert "sessions_valid_after = :valid_after" in body and "issue_token(" in body
    assert body.index("verify_password(") < body.index("password_problem(") < body.index("hash_password(")
    assert 'key = f"pw:{principal.user_id}"' in body and body.index("retry_after(key)") < body.index("record_failure(key)")


def test_every_session_ending_change_sets_sessions_valid_after():
    _, _, reset = func("routers/dispatchers.py", "reset_password")
    assert "sessions_valid_after = :valid_after" in reset
    _, _, upd = func("routers/dispatchers.py", "update_account")
    assert 'disabling = changes.get("is_active") is False and target["is_active"]' in upd
    assert '"valid_after": datetime.fromtimestamp(time.time(), tz=timezone.utc) if disabling else None' in upd
    assert "sessions_valid_after = COALESCE(:valid_after, sessions_valid_after)" in upd


# ------------------------------------------------------------------ сверка сессии с базой

def test_dispatcher_token_is_confirmed_against_the_database_on_every_request():
    text, fn, body = func("auth_deps.py", "current_principal")
    assert body.index("verify_token(") < body.index("_confirm_dispatcher(principal)")
    assert re.search(r"if principal\.role == ROLE_DISPATCHER:\s+principal = _confirm_dispatcher\(principal\)", body)
    _, _, conf = func("auth_deps.py", "_confirm_dispatcher")
    assert "session_problem(row, principal.issued_at)" in conf
    assert "FROM users WHERE id = :id" in conf and "sessions_valid_after" in conf and "is_active" in conf
    assert 'is_admin=(row["role"] == "admin")' in conf, "права администратора должны браться из базы, а не из токена"
    assert "SESSION_MESSAGES[problem]" in conf and "_unauthorized(problem" in conf


def test_the_token_itself_can_never_claim_admin():
    auth = src("services/auth.py")
    verify = auth[auth.index("def verify_token"):auth.index("def bearer_token_from_header")]
    assert "is_admin" not in verify and '"a"' not in verify
    issue = auth[auth.index("def issue_token"):auth.index("def token_expiry")]
    assert "is_admin" not in issue


def test_require_admin_builds_on_require_dispatcher_and_answers_403():
    text, fn, body = func("auth_deps.py", "require_admin")
    assert "Depends(require_dispatcher)" in body and "if not principal.is_admin" in body and "403" in body


def test_optional_principal_goes_through_the_same_confirmation_and_never_raises():
    text, fn, body = func("auth_deps.py", "optional_principal")
    assert "current_principal(request)" in body and "except HTTPException" in body and "return None" in body


# ------------------------------------------------------------------ секреты

def _reads_column(text, column):
    """Колонку ВЫБИРАЮТ (в списке SELECT до FROM или в RETURNING) — в отличие от записи/поиска по ней."""
    return bool(re.search(rf"SELECT(?:(?!\bFROM\b).)*?\b{column}\b", text, re.S) or re.search(rf"RETURNING[^\"]*\b{column}\b", text))


def test_password_hash_and_session_marker_never_reach_a_response_model():
    schemas = src("schemas.py")
    assert "password_hash" not in schemas and "sessions_valid_after" not in schemas
    account_out = re.search(r"class AccountOut.*?\n\n\n", schemas, re.S).group(0)
    assert "password" not in account_out and "hash" not in account_out
    disp = src("routers/dispatchers.py")
    cols = re.search(r'_ACCOUNT_COLUMNS = "([^"]+)"', disp).group(1)
    assert "hash" not in cols and "sessions" not in cols
    for m in re.finditer(r"RETURNING\s+(\S+)", disp):
        assert m.group(1) == "{_ACCOUNT_COLUMNS}", m.group(1)
    for path in (APP / "routers").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "auth.py":
            continue       # единственное место, где хеш ВЫБИРАЕТСЯ — чтобы сверить пароль; наружу он не отдаётся
        assert not _reads_column(text, "password_hash"), f"{path.name}: password_hash выбирается из базы"
    login = func("routers/auth.py", "dispatcher_login")[2]
    assert "password_hash" in login and "password_hash" not in login.split("return _response")[1]
    # ответы входа собираются из явных полей, а не из строки целиком
    assert "account[\"login\"]" in src("routers/auth.py") and "dict(row)" not in src("routers/auth.py")


def test_audit_never_stores_secrets():
    raw = {"login": "ali", "password": "SECRET-pw-1", "new_password": "SECRET-pw-2",
           "nested": {"access_code": "SECRET-code-3", "token": "SECRET-tok-4", "ok": 1},
           "list": [{"password_hash": "SECRET-hash-5", "name": "Visible Name"}], "code": "SECRET-123"}
    out = clean_detail(raw)
    assert out is not None
    assert "SECRET" not in out and "password" not in out and "token" not in out and "access_code" not in out, out
    assert '"ali"' in out and '"ok": 1' in out and '"name": "Visible Name"' in out
    assert clean_detail(None) is None and "truncated" in clean_detail({"a": "x" * 5000})


def test_the_audit_writer_itself_refuses_unknown_actions():
    from app.services.audit import check_action
    for bad in ("", "LOGIN", "drop_table", None):
        try:
            check_action(bad)
        except ValueError:
            continue
        raise AssertionError(f"принято действие {bad!r}")
    assert '"action": check_action(action),' in src("audit.py")


def test_every_audit_call_uses_a_known_action_inside_the_transaction_and_every_action_is_used():
    used = set()
    for path in sorted((APP / "routers").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        par = parents(tree)
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "record"
                    and getattr(call.func.value, "id", None) == "audit"):
                continue
            action = call.args[2]
            assert isinstance(action, ast.Constant) and action.value in ACTIONS, f"{path.name}: {ast.get_source_segment(text, call)}"
            used.add(action.value)
            assert ast.get_source_segment(text, call.args[0]) == "conn"
            node = call
            while node in par and not (isinstance(node, ast.With) and "get_conn" in ast.get_source_segment(text, node.items[0].context_expr)):
                node = par[node]
            assert isinstance(node, ast.With), f"{path.name}: запись журнала вне транзакции действия"
    assert used == set(ACTIONS), set(ACTIONS) ^ used


def test_driver_handlers_that_write_the_audit_know_who_acts():
    for name in ("issue_access_code", "revoke_access_code", "delete_driver"):
        text, fn, body = func("routers/drivers.py", name)
        assert "principal: Principal = Depends(require_dispatcher)" in body and "principal.user_id" in body, name


# ------------------------------------------------------------------ учётные записи

def test_account_update_locks_admins_and_applies_the_safety_rules():
    _, _, body = func("routers/dispatchers.py", "update_account")
    assert "FROM users WHERE role = 'admin' AND is_active FOR UPDATE" in body
    assert "account_change_problem(target, changes, principal.user_id, others)" in body
    assert body.index("FOR UPDATE") < body.index("account_change_problem(") < body.index("UPDATE users SET")
    assert "login IS NOT NULL AND role IN ('admin', 'dispatcher')" in body       # записи водителей через этот эндпоинт не тронуть


def test_account_creation_validates_before_touching_the_database_and_maps_duplicates_to_409():
    text, fn, body = func("routers/dispatchers.py", "create_account")
    assert body.index("normalize_login(") < body.index("normalize_full_name(") < body.index("_checked_password(") < body.index("hash_password(") < body.index("get_conn()")
    assert "PG_UNIQUE_VIOLATION" in body and '"login_taken"' in body and "409" in body


def test_account_listing_shows_only_login_accounts_and_never_drivers():
    _, _, body = func("routers/dispatchers.py", "list_accounts")
    assert "login IS NOT NULL AND role IN ('admin', 'dispatcher')" in body


# ------------------------------------------------------------------ схема и миграция

def test_migration_006_matches_schema_sql():
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    migration = (DB / "migrations" / "006_dispatcher_accounts.sql").read_text(encoding="utf-8")
    for col in (r"login\s+TEXT", r"is_active\s+BOOLEAN NOT NULL DEFAULT TRUE", r"sessions_valid_after\s+TIMESTAMPTZ"):
        assert re.search(col, schema) and re.search(col, migration), col
    for token in ("CREATE TABLE audit_log", "id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
                  "user_id     UUID REFERENCES users(id) ON DELETE SET NULL", "detail      JSONB",
                  "CREATE INDEX audit_log_at_idx ON audit_log (at DESC)"):
        assert token in schema, token
    assert "CREATE TABLE IF NOT EXISTS audit_log" in migration and "CREATE INDEX IF NOT EXISTS audit_log_at_idx" in migration
    assert "CREATE UNIQUE INDEX IF NOT EXISTS users_login_key ON users (login)" in migration
    assert "ADD COLUMN IF NOT EXISTS" in migration and "IF NOT EXISTS" in migration
    # миграция повторно запускаема: каждое изменение защищено IF NOT EXISTS
    for stmt in re.findall(r"^(ALTER TABLE .*?;|CREATE .*?;)", migration, re.M | re.S):
        assert "IF NOT EXISTS" in stmt, stmt


def test_schema_uses_the_columns_the_sql_in_routers_names():
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    users = schema[schema.index("CREATE TABLE users"):schema.index("CREATE TABLE drivers")]
    for col in ("login", "is_active", "sessions_valid_after", "password_hash", "full_name", "role", "created_at"):
        assert re.search(rf"\b{col}\b", users), col
    audit_tbl = schema[schema.index("CREATE TABLE audit_log"):schema.index("audit_log_at_idx")]
    for col in ("user_id", "action", "target_type", "target_id", "detail", "at"):
        assert re.search(rf"\b{col}\b", audit_tbl), col
    audit_py = src("audit.py")
    assert "INSERT INTO audit_log (user_id, action, target_type, target_id, detail)" in audit_py and "CAST(:detail AS jsonb)" in audit_py


def test_settings_and_documentation_mention_the_new_model():
    env = (ROOT.parent / ".env.example").read_text(encoding="utf-8")
    assert "DISPATCHER_PASSWORD" in env
    readme = (ROOT.parent / "README.md").read_text(encoding="utf-8")
    for needle in ("Учётные записи диспетчеров", "006_dispatcher_accounts.sql"):
        assert needle in readme, f"в backend-stack/README.md нет: {needle}"


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {e!r}")
    print(f"\n{len(tests) - failed} успешно" + (f", {failed} с ошибкой" if failed else ""))
    sys.exit(1 if failed else 0)
