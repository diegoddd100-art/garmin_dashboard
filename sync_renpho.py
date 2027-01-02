import os
import json
from datetime import datetime, timezone, timedelta
import urllib.request
from renpho import RenphoClient
from renpho.exceptions import RenphoAPIError

RENPHO_EMAIL = os.getenv("RENPHO_EMAIL", "").strip()
RENPHO_PASSWORD = os.getenv("RENPHO_PASSWORD", "").strip()

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()


def supabase_upsert(table: str, rows: list[dict], on_conflict: str):
    if not rows:
        print(f"[INFO] {table}: sin filas de RENPHO para upsert.")
        return
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise ValueError("Faltan SUPABASE_URL o SUPABASE_SERVICE_KEY.")

    chunk_size = 100
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={on_conflict}"
        req = urllib.request.Request(
            url,
            data=json.dumps(chunk).encode("utf-8"),
            method="POST",
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates",
            },
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            print(f"[OK] {table} (RENPHO): {len(chunk)} registros guardados (HTTP {resp.status}).")


def parse_measure_date(m: dict) -> tuple[str, int]:
    """Devuelve (YYYY-MM-DD en CDMX UTC-6, timestamp_ms) para quedarse con la última pesada del día."""
    cdmx_tz = timezone(timedelta(hours=-6))
    ts = m.get("timeStamp") or m.get("timestamp") or m.get("createdAt")
    if isinstance(ts, (int, float)) and ts > 0:
        ts_sec = ts / 1000.0 if ts > 1e11 else float(ts)
        dt = datetime.fromtimestamp(ts_sec, tz=cdmx_tz)
        return dt.strftime("%Y-%m-%d"), int(ts_sec * 1000)

    for key in ("localCreatedAt", "date", "calendarDate", "measureTime"):
        val = str(m.get(key) or "").strip()
        if len(val) >= 10 and val[4] == "-" and val[7] == "-":
            return val[:10], 0

    today_str = datetime.now(cdmx_tz).strftime("%Y-%m-%d")
    return today_str, 0


def fetch_measurements_resilient(client: RenphoClient) -> list[dict]:
    try:
        return client.get_all_measurements()
    except RenphoAPIError as exc:
        print(f"[AVISO] get_all_measurements falló ({exc}). Usando recuperación parcial por tabla...")

    uid = client.user_id
    device_info = client.get_device_info() or {}
    scales = device_info.get("scale", []) or []

    targets: list[tuple[str, int]] = []
    for scale in scales:
        table_name = scale.get("tableName")
        if not table_name:
            continue
        count = int(scale.get("count") or 0)
        user_ids = scale.get("userIds") or []
        target_uid = uid if (not user_ids or uid in user_ids) else user_ids[0]
        targets.append((table_name, count, target_uid))

    if not targets:
        for table_name in client.discover_user_tables(uid):
            targets.append((table_name, 200, uid))

    collected: list[dict] = []
    seen: set[tuple[str, object]] = set()

    def add_records(table_name: str, recs: list[dict] | None):
        for r in recs or []:
            if not isinstance(r, dict):
                continue
            rid = r.get("id")
            key = (table_name, rid if rid is not None else (r.get("timeStamp"), r.get("weight")))
            if key in seen:
                continue
            seen.add(key)
            collected.append(r)

    for table_name, count, target_uid in targets:
        # 1) Intento directo por composición corporal
        try:
            body_rows = client.get_body_composition_measurements(table_name, target_uid)
            add_records(table_name, body_rows)
        except Exception as e:
            print(f"[AVISO] body_composition {table_name} falló: {e}")

        # 2) Rescate por páginas en get_measurements (bajando el tope si corta antes)
        max_try = max(count, 50)
        for limit_try in (max_try, 100, 50, 20):
            if limit_try > max_try:
                continue
            try:
                rows = client.get_measurements(table_name, target_uid, limit_try)
                add_records(table_name, rows)
                break
            except RenphoAPIError as e:
                print(f"[AVISO] get_measurements({table_name}, {limit_try}) cortó: {e}")
                # Si la librería expone caché interna de páginas parciales, intenta rescatarla
                for attr in ("_cache", "cache", "_measurements_cache"):
                    cache_obj = getattr(client, attr, None)
                    if isinstance(cache_obj, dict):
                        for v in cache_obj.values():
                            if isinstance(v, list):
                                add_records(table_name, v)

    collected.sort(key=lambda m: m.get("timeStamp", 0) or 0, reverse=True)
    return collected


def main():
    if not RENPHO_EMAIL or not RENPHO_PASSWORD:
        raise ValueError("Faltan RENPHO_EMAIL o RENPHO_PASSWORD en los secrets.")

    client = RenphoClient(RENPHO_EMAIL, RENPHO_PASSWORD)
    client.login()
    print(f"[OK] Login RENPHO correcto (primary user_id={client.user_id}).")

    measurements = fetch_measurements_resilient(client)
    print(f"[INFO] Mediciones totales recibidas de RENPHO: {len(measurements)}")
    if not measurements:
        print("[AVISO] 0 mediciones devueltas.")
        return

    by_day: dict[str, tuple[int, dict]] = {}
    for m in measurements:
        if not isinstance(m, dict):
            continue
        weight = m.get("weight")
        bodyfat = m.get("bodyfat")
        # Evita guardar registros vacíos de alta de perfil sin impedancia ni grasa
        if weight is None or (bodyfat == 0 and not m.get("impedance")):
            continue

        day_str, ts_ms = parse_measure_date(m)
        prev = by_day.get(day_str)
        if prev is None or ts_ms >= prev[0]:
            by_day[day_str] = (ts_ms, m)

    if not by_day:
        print("[AVISO] No quedaron mediciones válidas tras filtrar registros sin impedancia/grasa.")
        return

    rows = [
        {
            "metric_date": day_str,
            "endpoint_type": "renpho_scale",
            "raw_data": payload,
        }
        for day_str, (_, payload) in sorted(by_day.items())
    ]

    latest_day = rows[-1]["metric_date"]
    latest_w = rows[-1]["raw_data"].get("weight")
    latest_bf = rows[-1]["raw_data"].get("bodyfat")
    print(f"[INFO] Días únicos: {len(rows)} | Último: {latest_day} -> {latest_w} kg, grasa: {latest_bf}%")

    supabase_upsert("garmin_daily_health", rows, "metric_date,endpoint_type")


if __name__ == "__main__":
    main()
