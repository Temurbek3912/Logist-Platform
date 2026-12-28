"""
Политика доступа: каждый эндпоинт обязан ЯВНО заявить уровень доступа, и этот
уровень сверяется с таблицей ниже.

Тест читает исходники роутеров (AST), а не импортирует приложение: в окружении,
где он писался, нет fastapi, да и «что фактически написано в декораторах» —
как раз то, что нужно проверить. Четыре уровня:
  * admin      — `dependencies=[Depends(require_admin)]` (учётные записи, журнал);
  * dispatcher — `dependencies=[Depends(require_dispatcher)]`;
  * actor      — `dependencies=[Depends(require_actor)]` + параметр
                 `principal` + вызов `ensure_driver_access(...)` в теле
                 (водитель не должен действовать за другого);
  * public     — ничего. Таких всего пять, и они перечислены ниже поимённо.

ЧТО ЭТО ЛОВИТ: новый эндпоинт без решения о доступе (он оказался бы молча
открытым) — тест падает, пока в таблицу не добавят строку; уровень, сменённый
по ошибке; «общий» обработчик без проверки владельца; роутер, маршруты которого
регистрируются в обход декораторов (`add_api_route`).
ЧЕГО НЕ ЛОВИТ: поведение при реальных запросах (нужен fastapi) — только то,
что написано в исходниках. Логика токенов проверяется в tests/test_auth.py.

Запуск: cd backend && python3 tests/test_auth_policy.py
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
METHODS = {"get", "post", "patch", "delete", "put"}

# (метод, полный путь) -> уровень. Единственное место, где решается, кто что может.
EXPECTED = {
    # ---- публичные по замыслу
    ("GET", "/health"): "public",
    ("POST", "/orders"): "public",                       # форма «отправить посылку» (и диспетчер тоже)
    ("GET", "/orders/{order_id}/track"): "public",       # отслеживание по коду — клиент без входа
    ("POST", "/auth/dispatcher-login"): "public",
    ("POST", "/auth/driver-login"): "public",
    # ---- каждый диспетчер о себе
    ("GET", "/auth/me"): "dispatcher",
    ("POST", "/auth/change-password"): "dispatcher",
    # ---- только администратор
    ("GET", "/dispatchers"): "admin",
    ("POST", "/dispatchers"): "admin",
    ("PATCH", "/dispatchers/{account_id}"): "admin",
    ("POST", "/dispatchers/{account_id}/password"): "admin",
    ("GET", "/audit"): "admin",
    # ---- диспетчер или сам водитель (обработчик проверяет, чьи данные)
    ("GET", "/drivers/{driver_id}/route"): "actor",
    ("POST", "/routes/{route_id}/stops/{sequence_no}/done"): "actor",
    ("POST", "/routes/{route_id}/stops/{sequence_no}/fail"): "actor",
    ("POST", "/rto/events"): "actor",
    ("POST", "/driver/position"): "actor",                 # позиция водителя; чужую слать нельзя (ensure_driver_access)
    ("GET", "/positions"): "dispatcher",                   # где сейчас водители — только диспетчеру
    ("GET", "/rto/status/{driver_id}"): "actor",
    ("POST", "/routes/{route_id}/complete"): "actor",
    ("POST", "/routes/{route_id}/emergency-refuel"): "actor",
    # ---- только диспетчер
    ("POST", "/drivers"): "dispatcher",
    ("GET", "/drivers"): "dispatcher",                   # список водителей — водитель не должен перебирать коллег
    ("PATCH", "/drivers/{driver_id}"): "dispatcher",
    ("DELETE", "/drivers/{driver_id}"): "dispatcher",
    ("POST", "/drivers/{driver_id}/access-code"): "dispatcher",
    ("DELETE", "/drivers/{driver_id}/access-code"): "dispatcher",
    ("POST", "/vehicles"): "dispatcher",
    ("GET", "/vehicles"): "dispatcher",
    ("PATCH", "/vehicles/{vehicle_id}/location"): "dispatcher",
    ("PATCH", "/vehicles/{vehicle_id}"): "dispatcher",
    ("DELETE", "/vehicles/{vehicle_id}"): "dispatcher",
    ("GET", "/orders"): "dispatcher",
    ("PATCH", "/orders/{order_id}"): "dispatcher",
    ("POST", "/orders/{order_id}/requeue"): "dispatcher",
    ("DELETE", "/orders/{order_id}"): "dispatcher",
    ("POST", "/routes/plan"): "dispatcher",
    ("GET", "/routes"): "dispatcher",
    ("GET", "/routes/{route_id}"): "dispatcher",
    ("DELETE", "/routes/{route_id}"): "dispatcher",
    ("GET", "/fuel-stations/nearby"): "dispatcher",
    ("GET", "/reports/routes"): "dispatcher",             # отчёты: имена водителей и адреса — только диспетчеру
    ("GET", "/reports/routes/{route_id}"): "dispatcher",
    ("GET", "/routing/eta"): "dispatcher",
}


def _prefix(tree):
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if getattr(call.func, "id", None) == "APIRouter":
                for kw in call.keywords:
                    if kw.arg == "prefix":
                        return kw.value.value
                return ""
    return None


def _level(call):
    names = set()
    for kw in call.keywords:
        if kw.arg == "dependencies" and isinstance(kw.value, ast.List):
            for el in kw.value.elts:
                if isinstance(el, ast.Call) and getattr(el.func, "id", None) == "Depends" and el.args:
                    names.add(getattr(el.args[0], "id", None))
    declared = [lvl for lvl, dep in (("admin", "require_admin"), ("dispatcher", "require_dispatcher"), ("actor", "require_actor"))
                if dep in names]
    if len(declared) > 1:
        return "conflict"
    return declared[0] if declared else "public"


def parse_endpoints():
    """[(METHOD, путь, уровень, FunctionDef, исходник файла, имя модуля)] по всем роутерам и main.py."""
    found = []
    for path in sorted((APP / "routers").glob("*.py")) + [APP / "main.py"]:
        if path.name == "__init__.py":
            continue
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        is_main = path.name == "main.py"
        prefix = "" if is_main else _prefix(tree)
        owner = "app" if is_main else "router"
        assert is_main or prefix is not None, f"{path.name}: не найден APIRouter(...)"
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for dec in node.decorator_list:
                if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and getattr(dec.func.value, "id", None) == owner and dec.func.attr in METHODS):
                    route = dec.args[0].value if dec.args else ""
                    found.append((dec.func.attr.upper(), prefix + route, _level(dec), node, src, path.stem))
    return found


# ------------------------------------------------------------------ тесты

def test_every_endpoint_has_the_access_level_in_the_table_and_nothing_else_exists():
    actual = {(m, p): lvl for m, p, lvl, *_ in parse_endpoints()}
    missing = sorted(set(EXPECTED) - set(actual))
    unexpected = sorted(set(actual) - set(EXPECTED))
    assert not unexpected, f"эндпоинты без решения о доступе (добавьте в таблицу осознанно): {unexpected}"
    assert not missing, f"в таблице есть эндпоинты, которых нет в коде: {missing}"
    wrong = {k: (EXPECTED[k], actual[k]) for k in EXPECTED if EXPECTED[k] != actual[k]}
    assert not wrong, f"уровень доступа не совпадает (ожидали, нашли): {wrong}"


def test_exactly_five_endpoints_are_public():  # и ни один из новых — публичным не стал
    public = sorted((m, p) for m, p, lvl, *_ in parse_endpoints() if lvl == "public")
    assert public == sorted(k for k, v in EXPECTED.items() if v == "public")
    assert len(public) == 5


def test_no_endpoint_declares_both_levels():
    assert not [(m, p) for m, p, lvl, *_ in parse_endpoints() if lvl == "conflict"]


def test_all_actor_handlers_check_whose_data_it_is():
    for m, p, lvl, node, src, mod in parse_endpoints():
        if lvl != "actor":
            continue
        args = {a.arg for a in node.args.args}
        assert "principal" in args, f"{mod}.{node.name}: нет параметра principal"
        body = ast.get_source_segment(src, node)
        assert "ensure_driver_access(principal" in body, f"{mod}.{node.name}: не проверяет, чьи это данные"


def test_actor_ownership_check_happens_before_any_database_access():
    # Проверка владельца должна стоять ДО первого обращения к базе — иначе чужой водитель
    # сначала получил бы 404/409 (то есть узнал бы, существует ли объект), а уже потом 403.
    for m, p, lvl, node, src, mod in parse_endpoints():
        if lvl != "actor":
            continue
        body = ast.get_source_segment(src, node)
        i_check = body.index("ensure_driver_access(principal")
        db_calls = [body.find(token) for token in ("get_conn()", "conn.execute(")]
        first_db = min(x for x in db_calls if x != -1)
        if (mod, node.name) == ("fuel", "emergency_refuel"):
            # здесь владелец известен только из маршрута — проверка стоит сразу после его чтения,
            # но ДО каких-либо изменений
            assert i_check > first_db
            assert body.index("insert_refuel_stop_after(") > i_check, "перестройка маршрута раньше проверки владельца"
        else:
            assert i_check < first_db, f"{mod}.{node.name}: проверка владельца после обращения к базе"


def test_emergency_refuel_reads_the_route_driver_from_the_database():
    src = (APP / "routers/fuel.py").read_text(encoding="utf-8")
    body = src[src.index("def emergency_refuel"):]
    assert "SELECT id, vehicle_id, driver_id FROM routes" in body
    assert 'ensure_driver_access(principal, route["driver_id"])' in body


def test_dispatcher_and_admin_handlers_take_a_principal_only_as_the_same_dependency():
    # Опечатка вида Depends(require_actor) вместо require_dispatcher видна по таблице выше; здесь — что у
    # диспетчерских и администраторских обработчиков нет «лишнего» принципала, делающего их общими. Принципал
    # нужен им, чтобы знать, КТО действует (журнал, смена своего пароля), но только как та же зависимость,
    # что стоит в декораторе, — а не собранный вручную из заголовка.
    dep = {"dispatcher": "require_dispatcher", "admin": "require_admin"}
    for m, p, lvl, node, src, mod in parse_endpoints():
        if lvl not in dep:
            continue
        names = [a.arg for a in node.args.args]
        if "principal" not in names:
            continue
        default = node.args.defaults[names.index("principal") - len(names)]
        assert ast.get_source_segment(src, default) == f"Depends({dep[lvl]})", f"{mod}.{node.name}: principal не из {dep[lvl]}"


def test_no_route_is_registered_around_the_decorators():
    for path in list((APP / "routers").glob("*.py")) + [APP / "main.py"]:
        text = path.read_text(encoding="utf-8")
        for bad in ("add_api_route", "add_route(", "app.mount(", ".mount("):
            assert bad not in text, f"{path.name}: маршрут может быть заведён в обход проверки доступа ({bad})"


def test_no_router_level_dependencies_that_would_hide_a_decision():
    for path in (APP / "routers").glob("*.py"):
        if path.name == "__init__.py":
            continue
        for m in re.finditer(r"APIRouter\((.*?)\)", path.read_text(encoding="utf-8"), re.S):
            assert "dependencies" not in m.group(1), f"{path.name}: зависимости на уровне роутера — решение о доступе спрятано"


def test_main_includes_every_router_module_and_checks_auth_config_first():
    main = (APP / "main.py").read_text(encoding="utf-8")
    routers = sorted(p.stem for p in (APP / "routers").glob("*.py") if p.name != "__init__.py")
    for name in routers:
        assert f"app.include_router({name}.router)" in main, f"роутер {name} не подключён"
    assert main.index("\nauth_config()") < main.index("app.include_router("), "настройки не проверяются до подключения роутеров"
    assert "from .auth_deps import auth_config" in main


def test_cors_explicitly_allows_the_authorization_header():
    main = (APP / "main.py").read_text(encoding="utf-8")
    m = re.search(r"allow_headers=\[(.*?)\]", main, re.S)
    assert m and "Authorization" in m.group(1) and '"*"' not in m.group(1)


def test_access_code_hash_never_leaves_the_server():
    schemas = (APP / "schemas.py").read_text(encoding="utf-8")
    assert "access_code_hash" not in schemas, "хеш кода не должен быть полем ни одной модели ответа"
    for path in (APP / "routers").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        # Хеш можно ИСКАТЬ (WHERE access_code_hash = :hash) и ЗАПИСЫВАТЬ (UPDATE … SET), но не
        # ВЫБИРАТЬ: ни в списке колонок SELECT (до FROM), ни в RETURNING.
        assert not re.search(r"SELECT(?:(?!\bFROM\b).)*?access_code_hash", text, re.S), f"{path.name}: хеш кода выбирается в SELECT"
        assert not re.search(r"RETURNING[^\"]*access_code_hash", text), f"{path.name}: хеш кода возвращается в RETURNING"
        assert "d.access_code_hash" not in text
    drivers = (APP / "routers/drivers.py").read_text(encoding="utf-8")
    assert "d.access_code_issued_at" in drivers          # дату выдачи показывать можно, сам код/хеш — нет
    out = schemas[schemas.index("class DriverAccessCodeOut"):schemas.index("class DriverUpdate")]
    assert "code: str" in out and "hash" not in out


def test_login_errors_do_not_reveal_whether_a_code_is_well_formed():
    src = (APP / "routers/auth.py").read_text(encoding="utf-8")
    body = src[src.index("def driver_login"):]
    # и «не похож на код», и «такого кода нет» ведут в одну ветку с одним ответом
    assert body.count('"invalid_code"') == 1
    assert "if code_hash is not None:" in body and "if row is None:" in body
    # И других отказов у входа быть не должно: добавленная ветка с отдельным кодом/статусом
    # («не похоже на код» → 422) снова выдала бы формат кода подбирающему. Разрешено ровно
    # два: «слишком много попыток» и единый «неверный код».
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "driver_login")
    raises = [ast.get_source_segment(src, n) for n in ast.walk(fn) if isinstance(n, ast.Raise)]
    assert len(raises) == 2, raises
    assert any("_too_many(wait)" in r for r in raises)
    assert any("401" in r and '"invalid_code"' in r for r in raises)


def test_login_endpoints_throttle_before_checking_credentials():
    src = (APP / "routers/auth.py").read_text(encoding="utf-8")
    for fn in ("def dispatcher_login", "def driver_login"):
        body = src[src.index(fn):]
        end = body.find("\n@router.", 5)
        body = body if end == -1 else body[:end]
        assert body.index("retry_after(") < body.index("record_failure("), fn
        assert "record_success(" in body, f"{fn}: успешный вход не сбрасывает счётчик"
        assert "_too_many(wait)" in body


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
