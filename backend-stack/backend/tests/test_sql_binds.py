"""
Статическая сверка параметров SQL во ВСЕХ роутерах: каждый `:имя` в тексте запроса должен иметь ключ в словаре параметров
того же вызова `conn.execute(text(...), {...})`, и наоборот. Опечатка вида `:valid_after` без ключа `valid_after` падает
только при первом настоящем запросе — а настоящих запросов к Postgres в этой среде нет, так что это один из немногих видов
ошибок SQL, который можно поймать заранее.

Что проверяется: вызовы, где словарь параметров записан литералом (`{"id": ...}`) и текст запроса восстанавливается из
строк, f-строк (берутся только постоянные части) и констант модуля. Остальное (`params`, собранные заранее, `**{...}`) —
пропускается и ПОДСЧИТЫВАЕТСЯ: тест печатает, сколько вызовов не удалось проверить. Синтаксис SQL и существование
колонок это не проверяет (колонки сверяют отдельные тесты со schema.sql).

Запуск: cd backend && python3 tests/test_sql_binds.py
"""
import ast
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
FILES = sorted(list((APP / "routers").glob("*.py")) + [APP / "audit.py", APP / "auth_deps.py"])
BIND_RE = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def module_strings(tree):
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = flatten(node.value, out)
            if value is not None:
                out[node.targets[0].id] = value
    return out


def flatten(node, consts):
    """Постоянная часть строки SQL или None, если восстановить нельзя."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else " " for v in node.values)
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = flatten(node.left, consts), flatten(node.right, consts)
        return None if left is None or right is None else left + right
    return None


def analyse():
    checked, skipped, problems = 0, [], []
    for path in FILES:
        text_src = path.read_text(encoding="utf-8")
        tree = ast.parse(text_src)
        consts = module_strings(tree)
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "execute"):
                continue
            if not call.args or not (isinstance(call.args[0], ast.Call) and getattr(call.args[0].func, "id", None) == "text"):
                continue
            where = f"{path.name}:{call.lineno}"
            sql = flatten(call.args[0].args[0], consts)
            params = call.args[1] if len(call.args) > 1 else None
            if sql is None:
                skipped.append((where, "текст запроса собирается динамически"))
                continue
            binds = set(BIND_RE.findall(sql))
            if params is None:
                if binds:
                    problems.append(f"{where}: в запросе есть параметры {sorted(binds)}, а словаря параметров нет")
                checked += 1
                continue
            if not isinstance(params, ast.Dict) or any(k is None for k in params.keys) or \
                    not all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in params.keys):
                skipped.append((where, "словарь параметров не литерал"))
                continue
            keys = {k.value for k in params.keys}
            checked += 1
            if binds - keys:
                problems.append(f"{where}: в запросе есть {sorted(binds - keys)}, но в словаре параметров этих ключей нет")
            if keys - binds:
                problems.append(f"{where}: в словаре есть {sorted(keys - binds)}, которых нет в запросе")
    return checked, skipped, problems


def test_every_literal_sql_call_binds_exactly_the_parameters_it_names():
    checked, skipped, problems = analyse()
    assert not problems, "\n  " + "\n  ".join(problems)
    assert checked >= 60, f"проверено подозрительно мало вызовов: {checked}"


def test_the_checker_itself_sees_a_mismatch():
    # без этого тест выше мог бы «проходить», ничего не разбирая
    src = 'conn.execute(text("UPDATE t SET a = :a, b = :b WHERE id = :id"), {"a": 1, "id": 2})'
    tree = ast.parse(src)
    call = tree.body[0].value
    sql = flatten(call.args[0].args[0], {})
    assert set(BIND_RE.findall(sql)) == {"a", "b", "id"}
    assert {k.value for k in call.args[1].keys} == {"a", "id"}
    assert set(BIND_RE.findall("SELECT ANY(:ids::uuid[]), x::text, :n")) == {"ids", "n"}      # приведения типов `::` — не параметры


def test_new_account_and_audit_sql_is_actually_covered():
    checked, skipped, _ = analyse()
    unchecked = [w for w, _ in skipped if w.split(":")[0] in ("auth.py", "dispatchers.py", "audit_log.py", "audit.py", "auth_deps.py")]
    assert not unchecked, f"SQL учётных записей и журнала должен проверяться целиком, пропущено: {unchecked}"


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {e}")
    checked, skipped, _ = analyse()
    print(f"\nпроверено вызовов: {checked}; пропущено (не литерал/динамика): {len(skipped)}")
    for where, why in skipped:
        print(f"  пропущено {where}: {why}")
    print(f"\n{len(tests) - failed} успешно" + (f", {failed} с ошибкой" if failed else ""))
    sys.exit(1 if failed else 0)
