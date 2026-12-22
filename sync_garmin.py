import os
import json
from datetime import date, timedelta
import urllib.request
import urllib.error

# =========================
# CONFIGURACIÓN (viene de GitHub Secrets)
# =========================
GARMIN_TOKEN_URL = "https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token"
GARMIN_API_KEY = os.getenv("GARMIN_ACCESS_TOKEN", "").strip()
GARMIN_BASE_URL = os.getenv("GARMIN_BASE_URL", "https://apis.garmin.com/wellness-api/rest").strip().rstrip("/")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
DAYS_BACK = int(os.getenv("DAYS_BACK", "2"))

HEALTH_ENDPOINTS = {
    "dailies": "/dailies",
    "sleep": "/sleeps",
    "stress": "/stressDetails",
    "hrv": "/hrv",
    "pulse_ox": "/pulseOx",
    "respiration": "/respiration",
    "user_metrics": "/userMetrics",
}

def get_garmin_access_token():
    if not GARMIN_API_KEY:
        raise ValueError("GARMIN_ACCESS_TOKEN (tu Personal API Key) está vacío.")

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
            print(f"[OK] Token obtenido de Garmin (HTTP {resp.status}).")
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    print("[DEBUG] Claves en respuesta de token:", list(data.keys()))
                    token = (
                        data.get("access_token")
                        or data.get("accessToken")
                        or data.get("token")
                        or (data.get("data", {}).get("access_token") if isinstance(data.get("data"), dict) else None)
                        or raw
                    )
                else:
                    print("[DEBUG] Tipo de respuesta de token:", type(data).__name__)
                    token = raw
                token_str = str(token).strip().strip('"')
                print("[DEBUG] Longitud token:", len(token_str))
                return token_str
            except json.JSONDecodeError:
                token_str = raw.strip('"')
                print("[DEBUG] Respuesta de token no-JSON, longitud:", len(token_str))
                return token_str
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Error al obtener token de Garmin HTTP {e.code}: {body}")
def garmin_get(path, access_token, params=None):
    query = ""
    if params:
        query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{GARMIN_BASE_URL}{path}{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[AVISO] {path} devolvió HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:250]}")
        return None

def supabase_upsert(table, rows, on_conflict):
    if not rows:
        return
    url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={on_conflict}"
    data = json.dumps(rows).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "apikey": SUPABASE_SERVICE_KEY,
            "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"[OK] {table}: {len(rows)} registros guardados/actualizados.")
    except urllib.error.HTTPError as e:
        print(f"[ERROR] Supabase {table} HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')}")

def main():
    access_token = get_garmin_access_token()

    today = date.today()
    start_day = today - timedelta(days=DAYS_BACK)

    # 1. Métricas diarias de salud
    daily_rows = []
    for i in range(DAYS_BACK + 1):
        d = start_day + timedelta(days=i)
        d_str = d.isoformat()
        for endpoint_name, endpoint_path in HEALTH_ENDPOINTS.items():
            payload = garmin_get(endpoint_path, access_token, {"calendarDate": d_str})
            if payload:
                daily_rows.append({
                    "metric_date": d_str,
                    "endpoint_type": endpoint_name,
                    "raw_data": payload,
                })

    if daily_rows:
        supabase_upsert("garmin_daily_health", daily_rows, "metric_date,endpoint_type")

    # 2. Actividades recientes
    activities = garmin_get("/activities", access_token, {
        "startDate": start_day.isoformat(),
        "endDate": today.isoformat(),
    })
    if isinstance(activities, list) and activities:
        act_rows = []
        for act in activities:
            act_id = str(act.get("activityId") or act.get("summaryId") or "")
            if not act_id:
                continue
            act_rows.append({
                "activity_id": act_id,
                "start_time": act.get("startTimeLocal") or act.get("startTimeGMT"),
                "activity_type": act.get("activityType", {}).get("typeKey") if isinstance(act.get("activityType"), dict) else str(act.get("activityType", "")),
                "raw_data": act,
            })
        supabase_upsert("garmin_activities", act_rows, "activity_id")
    else:
        print("[INFO] Sin actividades nuevas en el rango o el endpoint requiere otro parámetro de fecha.")

if __name__ == "__main__":
    main()
