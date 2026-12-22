import os
import json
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
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
DAYS_BACK = int(os.getenv("DAYS_BACK", "2"))
DOWNLOAD_FIT_FILES = os.getenv("DOWNLOAD_FIT_FILES", "false").lower() == "true"
INCLUDE_WOMENS_HEALTH = os.getenv("INCLUDE_WOMENS_HEALTH", "false").lower() == "true"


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
                if isinstance(data, dict):
                    token = (
                        data.get("access_token")
                        or data.get("accessToken")
                        or data.get("token")
                        or raw
                    )
                else:
                    token = raw
            except json.JSONDecodeError:
                token = raw
            token_str = "".join(str(token).strip().strip('"').split())
            return token_str
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Error al obtener token HTTP {e.code}: {body}")


def garmin_get(path: str, access_token: str, params: dict | None = None, binary: bool = False):
    query = ""
    if params:
        query = "?" + urllib.parse.urlencode(params)
    url = f"{GARMIN_BASE_URL}{path}{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "*/*" if binary else "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            content = resp.read()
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
        print(f"[AVISO] {path}{query} -> HTTP {e.code}: {body}")
        return None


def supabase_upsert(table: str, rows: list[dict], on_conflict: str):
    if not rows or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={on_conflict}"
    payload = json.dumps(rows).encode("utf-8")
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
            print(f"[OK] {table}: {len(rows)} registros guardados/actualizados.")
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
    today = date.today()
    start_day = today - timedelta(days=DAYS_BACK)
    start_str = start_day.isoformat()
    end_str = today.isoformat()

    health_rows: list[dict] = []

    # =========================
    # 1. USER PROFILE
    # =========================
    profile_payload = garmin_get("/userprofile-service/userprofile/settings", token)
    add_health_row(health_rows, end_str, "user_profile_settings", profile_payload)

    # =========================
    # 2. ACTIVITY (catálogos y resúmenes por rango)
    # =========================
    activity_types_payload = garmin_get(
        "/activity-service/activity/activityTypes/simple", token
    )
    add_health_row(health_rows, end_str, "activity_types_simple", activity_types_payload)

    summary_range_payload = garmin_get(
        f"/wellnessactivity-service/activity/summary/range/{start_str}/{end_str}",
        token,
    )
    add_health_row(health_rows, end_str, "activity_summary_range", summary_range_payload)

    # =========================
    # 3. HEALTH (endpoints por rango de fechas)
    # =========================
    range_endpoints = {
        "hrv_daily": f"/hrv-service/hrv/daily/{start_str}/{end_str}",
        "maxmet_daily": f"/metrics-service/metrics/maxmet/daily/{start_str}/{end_str}",
        "hydration_daily": f"/usersummary-service/stats/hydration/daily/{start_str}/{end_str}",
        "steps_daily": f"/usersummary-service/stats/steps/daily/{start_str}/{end_str}",
        "stress_daily": f"/usersummary-service/stats/stress/daily/{start_str}/{end_str}",
        "weight_all": f"/weight-service/weight/all/{start_str}/{end_str}",
        "weight_range": f"/weight-service/weight/range/{start_str}/{end_str}",
    }
    for ep_name, ep_path in range_endpoints.items():
        payload = garmin_get(ep_path, token)
        add_health_row(health_rows, end_str, ep_name, payload)

    # Endpoints de rango con goal
    weight_goal_payload = garmin_get(
        f"/goal-service/goal/user/effective/weightgoal/{start_str}/{end_str}", token
    )
    add_health_row(health_rows, end_str, "effective_weight_goal", weight_goal_payload)

    # Endpoints de salud con query params de rango / fecha
    query_range_endpoints = {
        "sleep_daily_summaries": (
            "/sleep-service/sleep/dailySleepSummariesByDate",
            {"startDate": start_str, "endDate": end_str},
        ),
        "usersummary_daily": (
            "/usersummary-service/usersummary/daily",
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
    for ep_name, (ep_path, params) in query_range_endpoints.items():
        payload = garmin_get(ep_path, token, params=params)
        add_health_row(health_rows, end_str, ep_name, payload)

    # =========================
    # 4. HEALTH (endpoints día por día)
    # =========================
    for i in range(DAYS_BACK + 1):
        d_str = (start_day + timedelta(days=i)).isoformat()

        per_day_endpoints = {
            "heart_rate_zones": ("/biometric-service/heartRateZones/v2", {"date": d_str}),
            "fitness_age": (f"/fitnessage-service/fitnessage/v2/{d_str}", None),
            "hrv_day": (f"/hrv-service/hrv/{d_str}", None),
            "nutrition_food_logs": (f"/nutrition-service/food/logs/{d_str}", None),
            "spo2_acclimation": (
                f"/wellness-service/wellness/daily/spo2acclimation/{d_str}",
                None,
            ),
        }

        if INCLUDE_WOMENS_HEALTH:
            per_day_endpoints["menstrual_summary"] = (
                f"/periodichealth-service/menstrualcycle/summary/{d_str}",
                None,
            )
            per_day_endpoints["menstrual_dayview"] = (
                f"/periodichealth-service/menstrualcycle/dayview/{d_str}",
                None,
            )

        for ep_name, (ep_path, params) in per_day_endpoints.items():
            payload = garmin_get(ep_path, token, params=params)
            add_health_row(health_rows, d_str, ep_name, payload)

    supabase_upsert("garmin_daily_health", health_rows, "metric_date,endpoint_type")

    # =========================
    # 5. ACTIVITIES (listado + detalle + workouts + .FIT opcional)
    # =========================
    activities = garmin_get(
        "/activitylist-service/activities/search/activities",
        token,
        params={"start": "0", "limit": "50"},
    )
    act_list = activities if isinstance(activities, list) else (
        activities.get("activities", []) if isinstance(activities, dict) else []
    )

    if act_list:
        act_rows = []
        detail_health_rows = []
        for act in act_list:
            if not isinstance(act, dict):
                continue
            act_id = str(act.get("activityId") or "")
            if not act_id:
                continue

            act_type = act.get("activityType", {})
            type_key = act_type.get("typeKey") if isinstance(act_type, dict) else str(act_type or "")

            act_rows.append({
                "activity_id": act_id,
                "start_time": act.get("startTimeLocal") or act.get("startTimeGMT"),
                "activity_type": type_key,
                "raw_data": act,
            })

            act_date = str(act.get("startTimeLocal") or end_str)[:10]

            detail = garmin_get(f"/activity-service/activity/{act_id}", token)
            add_health_row(detail_health_rows, act_date, f"activity_detail_{act_id}", detail)

            workouts = garmin_get(f"/activity-service/activity/{act_id}/workouts", token)
            add_health_row(detail_health_rows, act_date, f"activity_workouts_{act_id}", workouts)

            if DOWNLOAD_FIT_FILES:
                fit_payload = garmin_get(
                    f"/download-service/files/activity/{act_id}", token, binary=True
                )
                add_health_row(detail_health_rows, act_date, f"activity_file_{act_id}", fit_payload)

        supabase_upsert("garmin_activities", act_rows, "activity_id")
        supabase_upsert("garmin_daily_health", detail_health_rows, "metric_date,endpoint_type")
    else:
        print("[INFO] Sin actividades devueltas por /activitylist-service/activities/search/activities.")


if __name__ == "__main__":
    main()
