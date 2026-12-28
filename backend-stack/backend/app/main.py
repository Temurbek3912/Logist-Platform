import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .auth_deps import auth_config
from .body_limit import BodySizeLimit
from .cors_config import parse_cors_origins
from .db import get_conn, text
from .routers import (
    audit_log, auth, dispatchers, driver_app, drivers, fuel, optimization, orders, positions, reports, routing, rto, vehicles,
)

app = FastAPI(
    title="TMS — Фаза 0+1+2+3+4+5",
    description=(
        "CRUD (создание, редактирование, удаление) заказов/машин/водителей, геокодирование адресов, "
        "проверка связи с OSRM, построение маршрутов через OR-Tools "
        "(POST /routes/plan), учёт РТО (POST /rto/events, "
        "GET /rto/status/{driver_id}), топливо/АЗС "
        "(GET /fuel-stations/nearby, POST /routes/{id}/emergency-refuel), "
        "проверка 3D-упаковки груза (packing_warnings в ответе /routes/plan) "
        "и поправка ETA на погоду (weather_warnings в ответе /routes/plan), "
        "эндпоинты приложения водителя (GET /drivers/{id}/route, "
        "POST /routes/{id}/stops/{n}/done) и вход (POST /auth/dispatcher-login, "
        "POST /auth/driver-login), учётные записи диспетчеров (/dispatchers, /audit — только администратор): все эндпоинты, кроме отправки/отслеживания заказа "
        "клиентом и /health, требуют токен."
    ),
    version="0.12.0",
)

# Настройки аутентификации проверяются ЗДЕСЬ, при импорте: без AUTH_SECRET и
# DISPATCHER_PASSWORD (или с заготовками из .env.example) приложение не запускается и
# говорит почему, а не стартует с открытым API. Режима «защита выключена» нет намеренно.
auth_config()
# То же для лимитов анонимных заявок (PUBLIC_ORDERS_*): неверное значение — ошибка запуска.
orders.intake_guard()

# Ограничение размера тела запроса (app/body_limit.py). Добавляется ДО CORS, то есть лежит ВНУТРИ него: последний добавленный
# слой — внешний, а ответ 413 должен пройти через CORS и получить его заголовки, иначе браузер показал бы «сбой CORS».
app.add_middleware(BodySizeLimit)

# Без этого ни одно из трёх браузерных приложений не достучится до API —
# см. app/cors_config.py (что разрешено по умолчанию и как расширить).
app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_cors_origins(os.environ.get("CORS_ORIGINS")),
    allow_methods=["*"],
    # Authorization перечислен явно: «*» в спецификации CORS заголовок Authorization НЕ
    # покрывает, и положиться на то, что конкретная версия Starlette его всё же вернёт,
    # значило бы получить «входит, но каждый запрос отклоняется браузером».
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth.router)
app.include_router(dispatchers.router)
app.include_router(audit_log.router)
app.include_router(orders.router)
app.include_router(vehicles.router)
app.include_router(drivers.router)
app.include_router(routing.router)
app.include_router(optimization.router)
app.include_router(rto.router)
app.include_router(fuel.router)
app.include_router(driver_app.router)
app.include_router(positions.router)
app.include_router(reports.router)


@app.get("/health")
def health():
    with get_conn() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
