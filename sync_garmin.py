import os
import json
import time
import base64
from datetime import date, timedelta
import urllib.parse
import urllib.request
import urllib.error

GARMIN_TOKEN_URL = (
    "https://personal.connectapi.garmin.com/"
    "personalapitoken-service/personal-api/personal-api-key/token"
)
GARMIN_API_KEY = os.getenv("GARMIN_ACCESS_TOKEN", "").strip()
GARMIN_BASE_URL = (
    os.getenv("GARMIN_BASE_URL", "https://personal.connectapi.garmin.com")
    .strip()
    .rstrip("/")
)

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]

SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()

DAYS_BACK = int(os.getenv("DAYS_BACK", "2"))
START_DATE_ENV = os.getenv("START_DATE", "").strip()
END_DATE_ENV = os.getenv("END_DATE", "").strip()

ACTIVITY_LIMIT = int(os.getenv("ACTIVITY_LIMIT", "50"))
MAX_ACTIVITIES_TOTAL = int(os.getenv("MAX_ACTIVITIES_TOTAL", "500"))
FETCH_ACTIVITY_EXTRAS = os.getenv("FETCH_ACTIVITY_EXTRAS", "false").lower() == "true"
DOWNLOAD_FIT_FILES = os.getenv("DOWNLOAD_FIT_FILES", "false").lower() == "true"
INCLUDE_WOMENS_HEALTH = os.getenv("INCLUDE_WOMENS_HEALTH", "false").lower() == "true"
SKIP_PER_DAY_HEALTH = os.getenv("SKIP_PER_DAY_HEALTH", "false").lower() == "true"


def get_garmin_access_token() -> str:
    if not GARMIN_API_KEY:
        raise ValueError("GARMIN_ACCESS_TOKEN está vacío.")

    req = urllib.request.Request(
        GARMIN_TOKEN_URL,
        data=b"",
        method="POST",
        headers={
            "Authorization": f"ApiKey {GARMIN_API_KEY}",
            "Accept": "*/*",
            "Content-Length": "0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8").strip()
            print(f"[OK] Token obtenido (HTTP {resp.status}).")
            try:
                data = json.loads(raw)
                token = (
                    data.get("access_token")
                    or data.get("accessToken")
                    or data.get("token")
                    or raw
                ) if isinstance(data, dict) else raw
            except json.JSONDecodeError:
                token = raw
            return "".join(str(token).strip().strip('"').split())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Error al obtener token HTTP {e.code}: {body}")


def garmin_get(path: str, access_token: str, params: dict | None = None, binary: bool = False):
    query = "?" + urllib.parse.urlencode(params) if params else ""
    url = f"{GARMIN_BASE_URL}{path}{query}"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "*/*" if binary else "application/json",
    }

    for attempt in range(2):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                content = resp.read()
                time.sleep(0.25)
                if binary:
                    return {
                        "content_type": resp.headers.get("Content-Type", "application/octet-stream"),
                        "size_bytes": len(content),
                        "base64_data": base64.b64encode(content).decode("ascii"),
                    }
                text = content.decode("utf-8", errors="replace").strip()
                if not text:
                    return None
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    return {"raw_text": text}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")[:220]
            if e.code == 429 and attempt == 0:
                wait_s = 50
                try:
                    retry_val = json.loads(body).get("retryInSeconds")
                    if retry_val:
                        wait_s = min(int(retry_val) + 2, 75)
                except Exception:
                    pass
                print(f"[RATE LIMIT] 429 en {path}, esperando {wait_s}s...")
                time.sleep(wait_s)
                continue
            print(f"[AVISO] {path}{query} -> HTTP {e.code}: {body}")
            return None


def supabase_upsert(table: str, rows: list[dict], on_conflict: str):
    if not rows:
        return
    if not SUPABASE_URL.startswith(("http://", "https://")):
        print(f"[ERROR] SUPABASE_URL inválida: {SUPABASE_URL!r}")
        return
    if not SUPABASE_SERVICE_KEY:
        print("[ERROR] SUPABASE_SERVICE_KEY vacío.")
        return

    chunk_size = 100
    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={on_conflict}"
        payload = json.dumps(chunk).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                print(f"[OK] {table}: {len(chunk)} registros guardados/actualizados.")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")[:300]
            print(f"[ERROR] Supabase {table} HTTP {e.code}: {body}")


def add_health_row(rows: list[dict], metric_date: str, endpoint_type: str, payload):
    if payload is None:
        return
    if isinstance(payload, (list, dict)) and len(payload) == 0:
        return
    rows.append({
        "metric_date": metric_date,
        "endpoint_type": endpoint_type,
        "raw_data": payload,
    })


def main():
    token = get_garmin_access_token()

    today = date.fromisoformat(END_DATE_ENV) if END_DATE_ENV else date.today()
    if START_DATE_ENV:
        start_day = date.fromisoformat(START_DATE_ENV)
    else:
        start_day = today - timedelta(days=DAYS_BACK)

    if start_day > today:
        raise ValueError(f"START_DATE ({start_day}) no puede ser mayor que END_DATE ({today}).")

    start_str = start_day.isoformat()
    end_str = today.isoformat()
    print(f"[INFO] Rango de sincronización: {start_str} -> {end_str}")

    health_rows: list[dict] = []

    # 1. Perfil y catálogos
    add_health_row(
        health_rows, end_str, "user_profile_settings",
        garmin_get("/userprofile-service/userprofile/settings", token),
    )
    add_health_row(
        health_rows, end_str, "activity_types_simple",
        garmin_get("/activity-service/activity/activityTypes/simple", token),
    )
    add_health_row(
        health_rows, end_str, "activity_summary_range",
        garmin_get(f"/wellnessactivity-service/activity/summary/range/{start_str}/{end_str}", token),
    )

    # 2. Salud por rango
    range_endpoints = {
        "hrv_daily": f"/hrv-service/hrv/daily/{start_str}/{end_str}",
        "maxmet_daily": f"/metrics-service/metrics/maxmet/daily/{start_str}/{end_str}",
        "hydration_daily": f"/usersummary-service/stats/hydration/daily/{start_str}/{end_str}",
        "steps_daily": f"/usersummary-service/stats/steps/daily/{start_str}/{end_str}",
        "stress_daily": f"/usersummary-service/stats/stress/daily/{start_str}/{end_str}",
        "weight_all": f"/weight-service/weight/all/{start_str}/{end_str}",
        "weight_range": f"/weight-service/weight/range/{start_str}/{end_str}",
        "effective_weight_goal": f"/goal-service/goal/user/effective/weightgoal/{start_str}/{end_str}",
    }
    for ep_name, ep_path in range_endpoints.items():
        add_health_row(health_rows, end_str, ep_name, garmin_get(ep_path, token))

    # 3. Salud con query params
    query_endpoints = {
        "sleep_daily_summaries": (
            "/sleep-service/sleep/dailySleepSummariesByDate",
            {"startDate": start_str, "endDate": end_str},
        ),
        "v2_dailysummaries": (
            "/usersummary-service/v2/dailysummaries",
            {"startDate": start_str, "endDate": end_str},
        ),
        "body_battery_reports": (
            "/wellness-service/wellness/bodyBattery/reports/daily",
            {"startDate": start_str, "endDate": end_str},
        ),
        "daily_heart_rate": (
            "/wellness-service/wellness/dailyHeartRate",
            {"date": end_str},
        ),
        "daily_sleep": (
            "/sleep-service/sleep/dailySleep",
            {"date": end_str},
        ),
    }
    for ep_name, (ep_path, params) in query_endpoints.items():
        add_health_row(health_rows, end_str, ep_name, garmin_get(ep_path, token, params=params))

    # 4. Salud día por día (opcional en backfills largos para ahorrar cuota)
    if not SKIP_PER_DAY_HEALTH:
        total_days = (today - start_day).days + 1
        for i in range(total_days):
            d_str = (start_day + timedelta(days=i)).isoformat()
            per_day = {
                "heart_rate_zones": ("/biometric-service/heartRateZones/v2", {"date": d_str}),
                "fitness_age": (f"/fitnessage-service/fitnessage/v2/{d_str}", None),
                "hrv_day": (f"/hrv-service/hrv/{d_str}", None),
                "nutrition_food_logs": (f"/nutrition-service/food/logs/{d_str}", None),
                "spo2_acclimation": (f"/wellness-service/wellness/daily/spo2acclimation/{d_str}", None),
            }
            if INCLUDE_WOMENS_HEALTH:
                per_day["menstrual_summary"] = (f"/periodichealth-service/menstrualcycle/summary/{d_str}", None)
                per_day["menstrual_dayview"] = (f"/periodichealth-service/menstrualcycle/dayview/{d_str}", None)

            for ep_name, (ep_path, params) in per_day.items():
                add_health_row(health_rows, d_str, ep_name, garmin_get(ep_path, token, params=params))

    supabase_upsert("garmin_daily_health", health_rows, "metric_date,endpoint_type")

    # 5. Actividades paginadas dentro del rango
    all_activities: list[dict] = []
    offset = 0
    page_size = max(1, min(ACTIVITY_LIMIT, 100))

    while len(all_activities) < MAX_ACTIVITIES_TOTAL:
        page = garmin_get(
            "/activitylist-service/activities/search/activities",
            token,
            params={"start": str(offset), "limit": str(page_size)},
        )
        page_list = page if isinstance(page, list) else (
            page.get("activities", []) if isinstance(page, dict) else []
        )
        if not page_list:
            break

        stop_paging = False
        for act in page_list:
            if not isinstance(act, dict):
                continue
            start_local = str(act.get("startTimeLocal") or act.get("startTimeGMT") or "")
            act_date_str = start_local[:10]
            if act_date_str and act_date_str < start_str:
                stop_paging = True
                continue
            if act_date_str and act_date_str > end_str:
                continue
            all_activities.append(act)
            if len(all_activities) >= MAX_ACTIVITIES_TOTAL:
                break

        if stop_paging or len(page_list) < page_size:
            break
        offset += page_size

    if all_activities:
        act_rows = []
        detail_rows = []
        seen_ids = set()

        for act in all_activities:
            act_id = str(act.get("activityId") or "")
            if not act_id or act_id in seen_ids:
                continue
            seen_ids.add(act_id)

            act_type = act.get("activityType", {})
            type_key = act_type.get("typeKey") if isinstance(act_type, dict) else str(act_type or "")
            act_rows.append({
                "activity_id": act_id,
                "start_time": act.get("startTimeLocal") or act.get("startTimeGMT"),
                "activity_type": type_key,
                "raw_data": act,
            })

            if FETCH_ACTIVITY_EXTRAS:
                act_date = str(act.get("startTimeLocal") or end_str)[:10]
                add_health_row(
                    detail_rows, act_date, f"activity_detail_{act_id}",
                    garmin_get(f"/activity-service/activity/{act_id}", token),
                )
                add_health_row(
                    detail_rows, act_date, f"activity_workouts_{act_id}",
                    garmin_get(f"/activity-service/activity/{act_id}/workouts", token),
                )
                if DOWNLOAD_FIT_FILES:
                    add_health_row(
                        detail_rows, act_date, f"activity_file_{act_id}",
                        garmin_get(f"/download-service/files/activity/{act_id}", token, binary=True),
                    )

        supabase_upsert("garmin_activities", act_rows, "activity_id")
        if detail_rows:
            supabase_upsert("garmin_daily_health", detail_rows, "metric_date,endpoint_type")
    else:
        print("[INFO] Sin actividades devueltas en el rango.")


if __name__ == "__main__":
    main()
