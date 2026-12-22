import os
import json
from datetime import date, timedelta
import urllib.request
import urllib.error

# =========================
# CONFIGURACIÓN (usa variables de entorno en GitHub Actions)
# =========================
GARMIN_BASE_URL = os.getenv("GARMIN_BASE_URL", "https://apis.garmin.com/wellness-api/rest").rstrip("/")
GARMIN_TOKEN = os.getenv("GARMIN_ACCESS_TOKEN", "TU_TOKEN_DE_GARMIN")

SUPABASE_URL = os.getenv("SUPABASE_URL", "TU_SUPABASE_URL").rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "TU_SUPABASE_SERVICE_ROLE_KEY")

DAYS_BACK = int(os.getenv("DAYS_BACK", "7"))

# Endpoints típicos de salud diaria (ajusta los nombres si tu documentación de Personal API usa rutas distintas)
HEALTH_ENDPOINTS = {
    "dailies": "/dailies",          # Pasos, calorías, FC reposo/máx, estrés resumen, Body Battery
    "sleep": "/sleeps",             # Puntuación de sueño, fases (profundo, ligero, REM, despierto)
    "stress": "/stressDetails",     # Detalle de estrés a lo largo del día y Body Battery
    "hrv": "/hrv",                  # Variabilidad de la frecuencia cardiaca (HRV status)
    "pulse_ox": "/pulseOx",         # SpO2
    "respiration": "/respiration",  # Frecuencia respiratoria
    "user_metrics": "/userMetrics", # VO2 Max, edad fitness, etc.
}

GARMIN_BASE_URL = os.getenv("GARMIN_BASE_URL", "").strip().rstrip("/")
if not GARMIN_BASE_URL.startswith(("http://", "https://")):
    raise ValueError(f"GARMIN_BASE_URL inválida: {GARMIN_BASE_URL!r}. Debe iniciar con https://")
def garmin_get(path, params=None):
    query = ""
    if params:
        query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{GARMIN_BASE_URL}{path}{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {GARMIN_TOKEN}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"[AVISO] {path} devolvió HTTP {e.code}: {e.read().decode('utf-8', errors='ignore')[:200]}")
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
    today = date.today()
    start_day = today - timedelta(days=DAYS_BACK)

    # 1. Descargar métricas diarias
    daily_rows = []
    for i in range(DAYS_BACK + 1):
        d = start_day + timedelta(days=i)
        d_str = d.isoformat()
        for endpoint_name, endpoint_path in HEALTH_ENDPOINTS.items():
            payload = garmin_get(endpoint_path, {"calendarDate": d_str})
            if payload:
                daily_rows.append({
                    "metric_date": d_str,
                    "endpoint_type": endpoint_name,
                    "raw_data": payload,
                })

    if daily_rows:
        supabase_upsert("garmin_daily_health", daily_rows, "metric_date,endpoint_type")

    # 2. Descargar actividades recientes
    activities = garmin_get("/activities", {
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
