import json
import os
import re
import time
import requests
from datetime import datetime

ARCHIVO_JSON = "flujos.json"
MAX_REQUESTS_DIARIAS = 15
PAUSA_SEGUNDOS = 7

DOCTA_CLIENT_ID = os.environ.get("DOCTA_CLIENT_ID")
DOCTA_CLIENT_SECRET = os.environ.get("DOCTA_CLIENT_SECRET")

BASE_URL_DOCTA = "https://api.doctacapital.com.ar/api/v1"

SUBCLASES_USD = {"HARD_DOLLAR", "BOPREAL"}
SUBCLASES_ARS = {
    "DOLLAR_LINKED",
    "CER",
    "FIXED_RATE",
    "TAMAR",
    "BADLAR",
    "ON_FIXED_RATE",
    "ON_CER",
    "ON_BADLAR",
    "ON_TAMAR",
    "ON_DOLLAR_LINKED",
    "SUB_SOBERANO_FIXED_RATE",
    "SUB_SOBERANO_CER",
    "SUB_SOBERANO_BADLAR",
    "SUB_SOBERANO_TAMAR",
}


def cargar_json():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_json(data):
    data["ultima_actualizacion"] = datetime.utcnow().strftime("%Y-%m-%d")
    with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def obtener_tc_mayorista():
    """Obtiene el tipo de cambio oficial mayorista (venta) desde DolarApi."""
    try:
        r = requests.get("https://dolarapi.com/v1/dolares/mayorista", timeout=10)
        if r.status_code == 200:
            venta = r.json().get("venta")
            if venta and float(venta) > 0:
                return round(float(venta), 2)
    except Exception as e:
        print(f"No se pudo obtener TC mayorista: {e}")
    return None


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
    """Consulta Data912 (gratis y sin límite) para detectar tickers activos y sus operaciones (q_op)."""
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
                    if sym and not sym.endswith(("D", "C")):
                        q_op = float(item.get("q_op") or 0)
                        encontrados[sym] = {"tipo": tipo, "q_op": q_op}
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


def obtener_detalle_docta(token, ticker):
    """Consulta el detalle del instrumento (name, sub_asset_class, law)."""
    headers = {"Authorization": f"Bearer {token}"}
    # Sin barra final "/" para coincidir con la ruta OpenAPI de Docta
    url = f"{BASE_URL_DOCTA}/bonds/instruments/{ticker}"
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code == 200:
        data = r.json().get("data", [])
        if data:
            return data[0], 200
    print(f"  -> Sin detalle en Docta para {ticker} (status {r.status_code})")
    return None, r.status_code


def inferir_moneda_y_ajuste_por_nombre(nombre):
    """Intenta deducir moneda y ajuste mirando el nombre completo devuelto por Docta."""
    texto = (nombre or "").upper()

    ajuste = None
    if "CER" in texto or "UVA" in texto:
        ajuste = "CER"
    elif any(k in texto for k in ("DOLLAR LINKED", "DOLLAR_LINKED", "D/L", " DL ")):
        ajuste = "DOLLAR_LINKED"
    elif "BADLAR" in texto or "TAMAR" in texto:
        ajuste = "TASA_VARIABLE"

    moneda = None
    if ajuste in ("CER", "DOLLAR_LINKED", "TASA_VARIABLE"):
        moneda = "ARS"
    elif any(k in texto for k in ("ARS", "PESOS")):
        moneda = "ARS"
    elif re.search(r"\b(USD|U\$S|US\$|HD)\b", texto) or "U$S" in texto or "US$" in texto:
        moneda = "USD"
        if not ajuste:
            ajuste = "FIJO"

    if moneda == "ARS" and not ajuste:
        ajuste = "FIJO"

    return moneda, ajuste


def obtener_ajuste(subclase):
    sub = (subclase or "").strip().upper()
    if "CER" in sub:
        return "CER"
    if "DOLLAR_LINKED" in sub:
        return "DOLLAR_LINKED"
    if "BADLAR" in sub or "TAMAR" in sub:
        return "TASA_VARIABLE"
    if sub in SUBCLASES_USD or sub in {"FIXED_RATE", "ON_FIXED_RATE", "SUB_SOBERANO_FIXED_RATE"}:
        return "FIJO"
    return None


def clasificar_activo(subclase, tipo_base, nombre=None):
    """Devuelve (moneda, tipo_ajustado, requiere_detalle)."""
    sub = (subclase or "").strip().upper()

    tipo = tipo_base
    if sub.startswith("SUB_SOBERANO"):
        tipo = "Bono Provincial"
    elif sub.startswith("ON"):
        tipo = "Obligación Negociable"

    if sub in SUBCLASES_USD:
        return "USD", tipo, False
    if sub in SUBCLASES_ARS:
        return "ARS", tipo, False

    # Casos ambiguos: SUB_SOBERANO, ON o vacío
    moneda_nombre, _ = inferir_moneda_y_ajuste_por_nombre(nombre)
    if moneda_nombre:
        return moneda_nombre, tipo, False
    return None, tipo, True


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
    # Ordenar de mayor a menor según cantidad de operaciones (q_op)
    faltantes.sort(key=lambda t: tickers_mercado[t]["q_op"], reverse=True)

    print(f"   Tickers actuales en JSON: {len(bonos_actuales)}")
    print(f"   Tickers ignorados (404 previos): {len(ignorados)}")
    print(f"   Tickers nuevos detectados: {len(faltantes)}")

    if not faltantes:
        print("No hay tickers nuevos para agregar hoy.")
        return

    print("2. Obteniendo TC mayorista de referencia (DolarApi)...")
    tc_mayorista_hoy = obtener_tc_mayorista()
    if tc_mayorista_hoy:
        print(f"   TC mayorista hoy: ${tc_mayorista_hoy}")
    else:
        print("   [AVISO] Sin TC mayorista disponible hoy; si entra algún DL quedará sin tc_base.")

    print("3. Autenticando en Docta...")
    token = obtener_token_docta()
    print("   Token obtenido correctamente.")

    requests_usadas = 0
    agregados = 0
    nuevos_ignorados = 0
    hoy_str = datetime.utcnow().strftime("%Y-%m-%d")

    for ticker in faltantes:
        if requests_usadas >= MAX_REQUESTS_DIARIAS:
            print(f"Tope diario interno alcanzado ({MAX_REQUESTS_DIARIAS} requests).")
            break

        if requests_usadas > 0:
            time.sleep(PAUSA_SEGUNDOS)

        q_op = int(tickers_mercado[ticker]["q_op"])
        print(f"Consultando cashflow de {ticker} (q_op={q_op}) ({requests_usadas + 1}/{MAX_REQUESTS_DIARIAS})...")
        cf, status = obtener_cashflow_docta(token, ticker)
        requests_usadas += 1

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

        if not pagos:
            ignorados.append(ticker)
            ignorados_set.add(ticker)
            nuevos_ignorados += 1
            print(f"  -> Sin pagos para {ticker}. Agregado a ignorados.")
            continue

        ultima_fecha = max(p["fecha"] for p in pagos)
        if ultima_fecha < hoy_str:
            ignorados.append(ticker)
            ignorados_set.add(ticker)
            nuevos_ignorados += 1
            print(f"  -> {ticker} ya venció ({ultima_fecha}). Agregado a ignorados.")
            continue

        meta = cf.get("metadata", {}) if isinstance(cf, dict) else {}
        subclase = meta.get("subasset_class") or meta.get("sub_asset_class") or ""
        subclase_final = subclase
        raw_base = meta.get("nominal_units")
        base_nominales = (
            int(raw_base)
            if isinstance(raw_base, (int, float)) and float(raw_base).is_integer()
            else (raw_base or 100)
        )
        tipo_base = tickers_mercado.get(ticker, {}).get("tipo", "Bono")
        moneda, tipo, requiere_detalle = clasificar_activo(subclase, tipo_base)
        ajuste = obtener_ajuste(subclase_final)
        nombre_final = ticker
        ley = None

        # Solo gastamos una request extra al endpoint de detalle si la subclase es ambigua
        if requiere_detalle and requests_usadas < MAX_REQUESTS_DIARIAS:
            time.sleep(PAUSA_SEGUNDOS)
            print(f"  -> {ticker} tiene subasset_class ambiguo ('{subclase}'). Consultando detalle...")
            detalle, det_status = obtener_detalle_docta(token, ticker)
            requests_usadas += 1
            if det_status == 429:
                print("Límite de Docta alcanzado (429) al pedir detalle. Se detiene.")
                break
            if detalle:
                nombre_final = detalle.get("name") or ticker
                ley = detalle.get("law")
                subclase_final = detalle.get("sub_asset_class") or subclase
                moneda, tipo, _ = clasificar_activo(subclase_final, tipo_base, nombre_final)
                ajuste = obtener_ajuste(subclase_final)
                if not moneda or not ajuste:
                    mon_nom, aj_nom = inferir_moneda_y_ajuste_por_nombre(nombre_final)
                    moneda = moneda or mon_nom
                    ajuste = ajuste or aj_nom

        if not moneda:
            print(
                f"   [OMITIDO] No se pudo determinar moneda para {ticker} "
                f"(subclase='{subclase_final}', nombre='{nombre_final}'). "
                f"No se guarda en {ARCHIVO_JSON} para evitar datos erróneos."
            )
            continue

        entry = {
            "nombre": nombre_final,
            "tipo": tipo,
            "moneda": moneda,
            "base_nominales": base_nominales,
            "pagos": pagos,
        }
        if ajuste:
            entry["ajuste"] = ajuste
        if ajuste == "DOLLAR_LINKED" and tc_mayorista_hoy:
            entry["tc_base"] = tc_mayorista_hoy
        if ley:
            entry["ley"] = ley
        bonos_actuales[ticker] = entry
        agregados += 1
        extra_tc = f", tc_base={entry['tc_base']}" if "tc_base" in entry else ""
        print(f"   -> Guardado {ticker}: tipo='{tipo}', moneda='{moneda}', ajuste='{ajuste}'{extra_tc}, base={base_nominales}, nombre='{nombre_final}'")

    if agregados > 0 or nuevos_ignorados > 0:
        db["ignorados"] = sorted(ignorados_set)
        guardar_json(db)
        print(
            f"Listo: se agregaron {agregados} nuevos activos "
            f"y se ignoraron {nuevos_ignorados} tickers (404 o vencidos) en {ARCHIVO_JSON}."
        )
    else:
        print("No hubo cambios para guardar en esta ejecución.")


if __name__ == "__main__":
    main()
