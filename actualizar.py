import json
import os
import time
import requests
from datetime import datetime

ARCHIVO_JSON = "flujos.json"
MAX_REQUESTS_DIARIAS = 15
PAUSA_SEGUNDOS = 7

DOCTA_CLIENT_ID = os.environ.get("DOCTA_CLIENT_ID")
DOCTA_CLIENT_SECRET = os.environ.get("DOCTA_CLIENT_SECRET")

BASE_URL_DOCTA = "https://api.doctacapital.com.ar/api/v1"


def cargar_json():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_json(data):
    data["ultima_actualizacion"] = datetime.utcnow().strftime("%Y-%m-%d")
    with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def obtener_token_docta():
    url = f"{BASE_URL_DOCTA}/auth/token"
    payload = {
        "grant_type": "client_credentials",
        "client_id": DOCTA_CLIENT_ID,
        "client_secret": DOCTA_CLIENT_SECRET,
    }
    resp = requests.post(url, json=payload, timeout=20)
    resp.raise_for_status()
    return resp.json()["access_token"]


def descubrir_tickers_data912():
    """Consulta Data912 (gratis y sin límite) para detectar tickers activos."""
    endpoints = [
        ("https://data912.com/live/arg_bonds", "Bono Soberano"),
        ("https://data912.com/live/arg_notes", "Letra"),
        ("https://data912.com/live/arg_corp", "Obligación Negociable"),
    ]
    encontrados = {}
    for url, tipo in endpoints:
        try:
            r = requests.get(url, timeout=15)
            if r.status_code == 200:
                for item in r.json():
                    sym = item.get("symbol", "").strip().upper()
                    # Tomamos solo tickers base (evitamos duplicados D y C de MEP/CCL)
                    if sym and not sym.endswith(("D", "C")):
                        encontrados[sym] = tipo
        except Exception as e:
            print(f"Error consultando {url}: {e}")
    return encontrados


def obtener_cashflow_docta(token, ticker):
    """Consulta el flujo de fondos proyectado en Docta (nominal_units=100 por defecto)."""
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{BASE_URL_DOCTA}/bonds/analytics/{ticker}/cashflow"
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code == 200:
        return r.json(), 200
    print(f"  -> Sin datos en Docta para {ticker} (status {r.status_code}: {r.text[:150]})")
    return None, r.status_code


def main():
    if not DOCTA_CLIENT_ID or not DOCTA_CLIENT_SECRET:
        print("Faltan DOCTA_CLIENT_ID o DOCTA_CLIENT_SECRET en GitHub Secrets.")
        return

    db = cargar_json()
    bonos_actuales = db.setdefault("bonos", {})
    ignorados = db.setdefault("ignorados", [])
    ignorados_set = set(ignorados)

    print("1. Buscando tickers activos en Data912...")
    tickers_mercado = descubrir_tickers_data912()
    faltantes = [
        t for t in tickers_mercado
        if t not in bonos_actuales and t not in ignorados_set
    ]
    print(f"   Tickers actuales en JSON: {len(bonos_actuales)}")
    print(f"   Tickers ignorados (404 previos): {len(ignorados)}")
    print(f"   Tickers nuevos detectados: {len(faltantes)}")

    if not faltantes:
        print("No hay tickers nuevos para agregar hoy.")
        return

    print("2. Autenticando en Docta...")
    token = obtener_token_docta()
    print("   Token obtenido correctamente.")

    a_consultar = faltantes[:MAX_REQUESTS_DIARIAS]
    agregados = 0
    nuevos_ignorados = 0

    for i, ticker in enumerate(a_consultar):
        if i > 0:
            time.sleep(PAUSA_SEGUNDOS)

        print(f"Consultando {ticker} en Docta ({i + 1}/{len(a_consultar)})...")
        cf, status = obtener_cashflow_docta(token, ticker)

        if status == 429:
            print("Límite de Docta alcanzado (429). Se detiene la ejecución por hoy.")
            break

        if status == 404:
            ignorados.append(ticker)
            ignorados_set.add(ticker)
            nuevos_ignorados += 1
            continue

        if not cf:
            continue

        pagos = []
        lista_pagos = cf if isinstance(cf, list) else cf.get("data", [])
        for p in lista_pagos:
            fecha = str(p.get("payment_date") or "")[:10]
            # Usamos el valor ajustado si existe y no es nulo; si no, el valor nominal
            renta = float(
                p.get("adj_interest_amount")
                if p.get("adj_interest_amount") is not None
                else (p.get("interest_amount") or 0)
            )
            amort = float(
                p.get("adj_capital")
                if p.get("adj_capital") is not None
                else (p.get("capital") or 0)
            )
            if fecha:
                pagos.append({
                    "fecha": fecha,
                    "renta": round(renta, 4),
                    "amortizacion": round(amort, 4),
                })

        if pagos:
            bonos_actuales[ticker] = {
                "nombre": ticker,
                "tipo": tickers_mercado.get(ticker, "Bono"),
                "moneda": "USD",
                "base_nominales": 100,
                "pagos": pagos,
            }
            agregados += 1

    if agregados > 0 or nuevos_ignorados > 0:
        db["ignorados"] = sorted(ignorados_set)
        guardar_json(db)
        print(
            f"Listo: se agregaron {agregados} nuevos activos "
            f"y se ignoraron {nuevos_ignorados} tickers (404) en {ARCHIVO_JSON}."
        )
    else:
        print("No hubo cambios para guardar en esta ejecución.")


if __name__ == "__main__":
    main()
