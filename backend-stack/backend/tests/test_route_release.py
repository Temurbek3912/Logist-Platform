"""
Проверка управляющей логики app/routers/optimization.py::_release_orders_and_delete_route
без Postgres и без установленного fastapi.

Импортировать сам модуль нельзя (нужны fastapi/pydantic/sqlalchemy/ortools),
поэтому исходник функции достаётся из файла через ast и выполняется с
подставными зависимостями — так проверяется РЕАЛЬНЫЙ код, а не его копия.
Что проверяется: порядок (сначала заказы возвращаются в 'new', потом маршрут
удаляется), перевод нарушения внешнего ключа в понятный 409 и то, что любое
другое нарушение целостности не глотается. Сам SQL против настоящей базы
здесь не проверяется — это невозможно без Postgres.

Запуск: cd backend && python3 tests/test_route_release.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.crud import PG_FOREIGN_KEY_VIOLATION, PG_UNIQUE_VIOLATION, pg_error_code  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "app" / "routers" / "optimization.py"


class FakeHTTPException(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class FakeIntegrityError(Exception):
    def __init__(self, pgcode):
        super().__init__(pgcode)

        class Orig:
            pass

        self.orig = Orig()
        self.orig.pgcode = pgcode


def load_helper():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_release_orders_and_delete_route"
    )
    namespace = {
        "text": lambda sql: sql,  # вместо sqlalchemy.text — SQL остаётся строкой
        "HTTPException": FakeHTTPException,
        "IntegrityError": FakeIntegrityError,
        "pg_error_code": pg_error_code,
        "PG_FOREIGN_KEY_VIOLATION": PG_FOREIGN_KEY_VIOLATION,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SRC), "exec"), namespace)
    return namespace["_release_orders_and_delete_route"]


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class FakeConn:
    def __init__(self, delete_error=None):
        self.calls = []
        self.delete_error = delete_error

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if "DELETE FROM routes" in sql:
            if self.delete_error is not None:
                raise self.delete_error
            return FakeResult([])
        return FakeResult([{"id": "o1"}, {"id": "o2"}])


def test_release_then_delete_in_order():
    helper = load_helper()
    conn = FakeConn()
    released = helper(conn, "route-1")
    assert len(conn.calls) == 2
    assert "UPDATE orders SET status = 'new'" in conn.calls[0][0]
    assert "DELETE FROM routes" in conn.calls[1][0]
    assert conn.calls[0][1] == {"id": "route-1"} and conn.calls[1][1] == {"id": "route-1"}
    assert [r["id"] for r in released] == ["o1", "o2"]


def test_foreign_key_violation_becomes_409():
    helper = load_helper()
    conn = FakeConn(delete_error=FakeIntegrityError(PG_FOREIGN_KEY_VIOLATION))
    try:
        helper(conn, "route-1")
    except FakeHTTPException as exc:
        assert exc.status_code == 409 and "начат" in exc.detail
    else:
        raise AssertionError("ожидался 409")


def test_other_integrity_error_is_not_swallowed():
    helper = load_helper()
    conn = FakeConn(delete_error=FakeIntegrityError(PG_UNIQUE_VIOLATION))
    try:
        helper(conn, "route-1")
    except FakeIntegrityError as exc:
        assert exc.orig.pgcode == PG_UNIQUE_VIOLATION
    else:
        raise AssertionError("ожидалось исходное IntegrityError")


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
