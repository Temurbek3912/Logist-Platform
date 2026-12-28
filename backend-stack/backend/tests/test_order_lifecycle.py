"""
Проверка (на уровне текста реального исходника, не выполнения — для этого
нужен Postgres) двух SQL-переходов статуса заказа, введённых вместе с
клиентским отслеживанием:
  * drive_start переводит заказы маршрута 'planned' → 'in_transit'
    (app/routers/rto.py) — чтобы у клиента был осмысленный промежуточный
    статус «в пути», а не «запланирован» до самой доставки;
  * complete_route принимает оба статуса 'planned' И 'in_transit' при
    переводе в 'delivered' (app/routers/optimization.py) — иначе после
    появления in_transit этот UPDATE перестал бы находить заказы вообще
    (WHERE status = 'planned' больше не совпадал бы ни с чем).

Не проверяет, что SQL реально выполняется правильно на Postgres — только
что нужные условия физически присутствуют в файле, который отвечает за
маршрут заказа. Запуск: cd backend && python3 tests/test_order_lifecycle.py
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_drive_start_sets_in_transit():
    src = _read("app/routers/rto.py")
    i = src.index("event_type == \"drive_start\"")
    block = src[i:i + 1500]
    assert "UPDATE orders SET status = 'in_transit'" in block
    assert "WHERE status = 'planned'" in block  # только из 'planned', не трогает уже доставленные/отменённые


def test_complete_route_accepts_planned_or_in_transit():
    src = _read("app/routers/optimization.py")
    i = src.index("def complete_route")
    block = src[i:i + 3000]
    assert "UPDATE orders SET status = 'delivered'" in block
    assert "WHERE status IN ('planned', 'in_transit')" in block


def test_track_order_response_excludes_sensitive_fields():
    # Гарантия на уровне текста: track_order строит словарь ответа вручную
    # (а не `dict(row)`), поэтому даже если _ORDER_SELECT когда-нибудь
    # начнёт выбирать больше колонок, они не попадут в публичный ответ,
    # пока их явно не добавят в этот словарь.
    src = _read("app/routers/orders.py")
    i = src.index("def track_order")
    j = src.index("def list_orders", i)
    block = src[i:j]
    assert "client_phone" not in block and "client_name" not in block and "cargo_value" not in block
    assert '"status": row["status"]' in block
    assert 'ORDER BY r.created_at DESC' in block  # берём самый свежий незавершённый маршрут, не первый попавшийся


def test_track_eta_only_for_orders_still_to_be_delivered():
    # У недоставленного/доставленного заказа остановка «доставка» в активном маршруте всё
    # ещё существует — без проверки статуса клиент видел бы ETA посылки, которой уже не будет.
    src = _read("app/routers/orders.py")
    block = src[src.index("def track_order"):src.index("def list_orders")]
    assert 'row["status"] in ("planned", "in_transit")' in block


def test_tracking_response_never_carries_failure_reason():
    src = _read("app/routers/orders.py")
    block = src[src.index("def track_order"):src.index("def list_orders")]
    assert "failure_reason" not in block  # причина — внутренняя, клиенту её не показываем


def test_failure_reason_lives_only_in_the_dispatcher_model_not_in_input_or_public_ones():
    # Поле обязано быть в OrderOut и НЕ быть ни во входной OrderCreate/OrderUpdate (иначе клиент
    # сам выставил бы причину при создании заказа), ни в публичной OrderTrackingOut.
    import ast
    tree = ast.parse(_read("app/schemas.py"))
    holders = sorted(
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
        and any(isinstance(n, ast.AnnAssign) and getattr(n.target, "id", None) == "failure_reason" for n in node.body)
    )
    assert holders == ["OrderOut"], holders


def test_requeue_endpoint_uses_the_rule_and_resets_reason():
    src = _read("app/routers/orders.py")
    block = src[src.index("def requeue_order"):src.index("def delete_order")]
    assert "order_requeue_blocker(current[\"status\"])" in block
    assert "FOR UPDATE" in block  # два диспетчера не вернут один заказ дважды
    assert "SET status = 'new', failure_reason = NULL" in block


def test_order_select_exposes_failure_reason_to_dispatcher():
    assert "o.failure_reason," in _read("app/routers/orders.py")



if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"\n{len(tests)} успешно")
