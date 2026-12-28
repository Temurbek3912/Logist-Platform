"""
Синхронизация АЗС из OSM Overpass API в таблицу fuel_stations.

Разовый/периодический скрипт, а не HTTP-эндпоинт: заливка АЗС для
целого региона — это операция "раз в дни/недели", а не то, что должно
висеть в основном API. Запускайте вручную или по cron.

Использование:
    cd backend
    python3 scripts/sync_fuel_stations.py --bbox 41.2,69.1,41.4,69.4
    (south,west,north,east — как в Overpass QL; координаты для примера
    условные, подставьте реальный bbox нужного региона, например с
    https://boundingbox.klokantech.com/)

ЧЕСТНОЕ ПРЕДУПРЕЖДЕНИЕ: не запускался — в песочнице, где готовился
проект, нет доступа в интернет ни к Overpass API, ни для установки
httpx. Запрос Overpass QL и разбор ответа написаны по документированному
формату API (https://wiki.openstreetmap.org/wiki/Overpass_API), логика
upsert сверена со схемой db/schema.sql, но живого прогона не было —
проверьте на небольшом bbox перед тем, как заливать целый регион.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db import engine  # noqa: E402

OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass-api.de/api/interpreter")


def fetch_fuel_stations_from_osm(south: float, west: float, north: float, east: float) -> list:
    query = f"""
        [out:json][timeout:120];
        node["amenity"="fuel"]({south},{west},{north},{east});
        out body;
    """
    response = httpx.post(OVERPASS_URL, data={"data": query}, timeout=130.0)
    response.raise_for_status()
    data = response.json()
    return data.get("elements", [])


def guess_fuel_types(tags: dict) -> list:
    """Очень грубая эвристика по тегам OSM вида fuel:diesel=yes — лучше, чем ничего."""
    types = []
    for key, value in tags.items():
        if key.startswith("fuel:") and value == "yes":
            types.append(key.split("fuel:", 1)[1])
    return types


def upsert_fuel_station(conn, element: dict) -> None:
    tags = element.get("tags", {})
    conn.execute(
        text("""
            INSERT INTO fuel_stations (osm_id, name, brand, location, fuel_types, is_active, last_synced_at)
            VALUES (:osm_id, :name, :brand,
                    ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                    :fuel_types, TRUE, now())
            ON CONFLICT (osm_id) DO UPDATE SET
                name = EXCLUDED.name,
                brand = EXCLUDED.brand,
                location = EXCLUDED.location,
                fuel_types = EXCLUDED.fuel_types,
                is_active = TRUE,
                last_synced_at = now()
        """),
        {
            "osm_id": element["id"],
            "name": tags.get("name"),
            "brand": tags.get("brand"),
            "lon": element["lon"],
            "lat": element["lat"],
            "fuel_types": guess_fuel_types(tags),
        },
    )


def main():
    parser = argparse.ArgumentParser(description="Синхронизация АЗС из OSM для заданного bbox")
    parser.add_argument(
        "--bbox", required=True,
        help="south,west,north,east — например 41.2,69.1,41.4,69.4",
    )
    args = parser.parse_args()
    south, west, north, east = (float(x) for x in args.bbox.split(","))

    print(f"Запрашиваю АЗС в bbox ({south},{west},{north},{east}) у Overpass API...")
    elements = fetch_fuel_stations_from_osm(south, west, north, east)
    print(f"Получено {len(elements)} точек с amenity=fuel")

    with engine.begin() as conn:
        for element in elements:
            upsert_fuel_station(conn, element)

    print(f"Готово: обновлено/добавлено {len(elements)} записей в fuel_stations")


if __name__ == "__main__":
    main()
