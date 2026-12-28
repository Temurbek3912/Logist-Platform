"""
Регрессионный тест на баг, найденный при добавлении пооста́новочного
отслеживания: вставка заправки (app/services/fuel.py::insert_refuel_stop_after,
она же — кнопка «Срочная АЗС») сдвигала номера остановок одним
`UPDATE route_stops SET sequence_no = sequence_no + 1 ...`. А в
db/schema.sql стоит `UNIQUE (route_id, sequence_no)` без DEFERRABLE —
Postgres проверяет его построчно, и первая же сдвинутая строка (N → N+1)
сталкивалась с ещё не сдвинутой соседней. Результат — `duplicate key` на
КАЖДОЙ вставке заправки в середину маршрута; бывает ли вставка в самый
конец без коллизий — случайность, а не исправность.

Тест берёт ИЗ ИСХОДНИКА fuel.py настоящий текст двух UPDATE-ов и выполняет
его на реальном SQL-движке (SQLite из стандартной библиотеки) с такой же
уникальностью. Это не Postgres, но поведение «уникальность проверяется
построчно» у обоих одинаковое — и именно оно здесь решает. Заодно тест
показывает, что прежний «наивный» вариант на этих же данных падает.

Запуск: cd backend && python3 tests/test_stop_renumbering.py
"""
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FUEL_SRC = (ROOT / "app/services/fuel.py").read_text(encoding="utf-8")


def _shift_statements():
    start = FUEL_SRC.index("# Освобождаем sequence_no под новую точку")
    block = FUEL_SRC[start:start + 2500]
    stmts = re.findall(r'text\("""\s*(UPDATE route_stops SET sequence_no[^"]*?)\s*"""\)', block)
    assert len(stmts) == 2, f"ожидалось два UPDATE сдвига, найдено {len(stmts)}"
    return stmts


def _db(rows_by_route):
    c = sqlite3.connect(":memory:")
    c.execute(
        "CREATE TABLE route_stops (id INTEGER PRIMARY KEY, route_id TEXT NOT NULL, "
        "sequence_no INTEGER NOT NULL, UNIQUE (route_id, sequence_no))"
    )
    for route_id, n in rows_by_route.items():
        for i in range(n):
            c.execute("INSERT INTO route_stops (route_id, sequence_no) VALUES (?, ?)", (route_id, i))
    return c


def _seqs(c, route_id):
    return [r[0] for r in c.execute(
        "SELECT sequence_no FROM route_stops WHERE route_id = ? ORDER BY id", (route_id,))]


def _shift(c, route_id, after):
    for stmt in _shift_statements():
        c.execute(stmt, {"route_id": route_id, "seq": after})


def test_naive_single_update_really_collides():
    # Доказательство, что проблема настоящая, а не придуманная.
    c = _db({"r": 6})
    try:
        c.execute("UPDATE route_stops SET sequence_no = sequence_no + 1 WHERE route_id = 'r' AND sequence_no > 1")
    except sqlite3.IntegrityError:
        return
    raise AssertionError("наивный сдвиг не упал — тест перестал доказывать то, ради чего написан")


def test_source_no_longer_uses_naive_shift():
    assert "SET sequence_no = sequence_no + 1" not in FUEL_SRC


def test_shift_in_the_middle_leaves_a_hole_for_the_new_stop():
    c = _db({"r": 6})  # 0..5, вставляем после 1
    _shift(c, "r", 1)
    assert sorted(_seqs(c, "r")) == [0, 1, 3, 4, 5, 6]  # номер 2 свободен под заправку


def test_shift_keeps_relative_order_of_stops():
    c = _db({"r": 6})
    _shift(c, "r", 1)
    # Строки по id (порядок создания = исходный порядок остановок) остались в том же порядке.
    seqs = _seqs(c, "r")
    assert seqs == sorted(seqs)


def test_shift_after_last_stop_changes_nothing():
    c = _db({"r": 4})
    _shift(c, "r", 3)
    assert _seqs(c, "r") == [0, 1, 2, 3]


def test_shift_after_first_stop():
    c = _db({"r": 3})
    _shift(c, "r", 0)
    assert sorted(_seqs(c, "r")) == [0, 2, 3]


def test_other_routes_are_not_touched():
    c = _db({"r": 5, "other": 5})
    _shift(c, "r", 1)
    assert _seqs(c, "other") == [0, 1, 2, 3, 4]


def test_no_negative_numbers_left_behind():
    c = _db({"r": 8})
    _shift(c, "r", 3)
    assert all(s >= 0 for s in _seqs(c, "r"))


def test_repeated_insertions_stay_consistent():
    # Две «Срочные АЗС» подряд: после каждой вставляем новую строку в освободившийся номер.
    c = _db({"r": 5})
    for after in (1, 2):
        _shift(c, "r", after)
        c.execute("INSERT INTO route_stops (route_id, sequence_no) VALUES ('r', ?)", (after + 1,))
    assert sorted(_seqs(c, "r")) == list(range(7))


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
