import json
import os
import requests
from datetime import datetime

ARCHIVO_JSON = "flujos.json"
MAX_REQUESTS_DIARIAS = 15

DOCTA_CLIENT_ID = os.environ.get("DOCTA_CLIENT_ID")
DOCTA_CLIENT_SECRET = os.environ.get("DOCTA_CLIENT_SECRET")

def cargar_json():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        return json.load(f)

def guardar_json(data):
    data["ultima_actualizacion"] = datetime.utcnow().strftime("%Y-%m-%d")
    with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def obtener_token_docta():
    url = "https://auth.doctacapital.com.ar/oauth/token"
    payload = {
        "client_id": DOCTA_CLIENT_ID,
        "client_secret": DOCTA_CLIENT_SECRET,
        "audience": "https://api.doctacapital.com.ar",
        "grant_type": "client_credentials",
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
    """Consulta el flujo de fondos de un ticker en Docta."""
    headers = {"Authorization": f"Bearer {token}"}
    url = f"https://api.doctacapital.com.ar/v1/bonds/{ticker}/cashflow"
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code != 200:
        print(f"  -> Sin datos en Docta para {ticker} (status {r.status_code})")
        return None
    return r.json()

def main():
    if not DOCTA_CLIENT_ID or not DOCTA_CLIENT_SECRET:
        print("Faltan DOCTA_CLIENT_ID o DOCTA_CLIENT_SECRET en GitHub Secrets.")
        return

    db = cargar_json()
    bonos_actuales = db.setdefault("bonos", {})

    print("1. Buscando tickers activos en Data912...")
    tickers_mercado = descubrir_tickers_data912()
    faltantes = [t for t in tickers_mercado if t not in bonos_actuales]
    print(f"   Tickers actuales en JSON: {len(bonos_actuales)}")
    print(f"   Tickers nuevos detectados: {len(faltantes)}")

    if not faltantes:
        print("No hay tickers nuevos para agregar hoy.")
        return

    print("2. Autenticando en Docta...")
    token = obtener_token_docta()

    # Respetamos estrictamente el límite diario del plan gratuito
    a_consultar = faltantes[:MAX_REQUESTS_DIARIAS]
    agregados = 0

    for ticker in a_consultar:
        print(f"Consultando {ticker} en Docta...")
        cf = obtener_cashflow_docta(token, ticker)
        if not cf:
            continue

        pagos = []
        lista_pagos = cf if isinstance(cf, list) else cf.get("cashflow", cf.get("pagos", []))
        for p in lista_pagos:
            fecha = str(p.get("date") or p.get("fecha") or "")[:10]
            renta = float(p.get("coupon") or p.get("renta") or 0)
            amort = float(p.get("amortization") or p.get("amortizacion") or 0)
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

    if agregados > 0:
        guardar_json(db)
        print(f"Listo: se agregaron {agregados} nuevos activos a {ARCHIVO_JSON}.")
    else:
        print("No se agregaron nuevos activos en esta ejecución.")

if __name__ == "__main__":
    main()
