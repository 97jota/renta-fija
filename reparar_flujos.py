import json
import os
import re
import time
import requests

ARCHIVO_JSON = "flujos.json"
BASE_URL_DOCTA = "https://api.doctacapital.com.ar/api/v1"
DOCTA_CLIENT_ID = os.environ["DOCTA_CLIENT_ID"]
DOCTA_CLIENT_SECRET = os.environ["DOCTA_CLIENT_SECRET"]

PAUSA_SEGUNDOS = 7

# Los 27 bonos ambiguos (SUB_SOBERANO y ON)
AMBIGUOS = [
    "BDC33", "BDC36", "CO32", "CO35", "ERF25", "ERM33",
    "NDG34", "NDT25", "PMM29", "PUA36", "SFD34", "SJO35",
    "AEC3O", "AERDO", "AFCJO", "AFCKO", "AFCMO", "ARC1O",
    "BACGO", "BACHO", "BF40O", "BF45O", "BF49O", "BF51O",
    "BGC5O", "BPCTO", "BPCVO",
]


def obtener_token():
    r = requests.post(
        f"{BASE_URL_DOCTA}/auth/token",
        json={
            "grant_type": "client_credentials",
            "client_id": DOCTA_CLIENT_ID,
            "client_secret": DOCTA_CLIENT_SECRET,
        },
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def obtener_detalle(token, ticker):
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{BASE_URL_DOCTA}/bonds/instruments/{ticker}/"
    r = requests.get(url, headers=headers, timeout=20)
    if r.status_code == 200:
        data = r.json().get("data", [])
        return (data[0] if data else None), 200
    return None, r.status_code


def inferir_moneda_y_ajuste(nombre):
    texto = (nombre or "").upper()

    # Ajuste
    ajuste = None
    if "CER" in texto or "UVA" in texto:
        ajuste = "CER"
    elif any(k in texto for k in ("DOLLAR LINKED", "DOLLAR_LINKED", "D/L", " DL ")):
        ajuste = "DOLLAR_LINKED"
    elif "BADLAR" in texto or "TAMAR" in texto:
        ajuste = "TASA_VARIABLE"

    # Moneda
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


def main():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        db = json.load(f)

    bonos = db.get("bonos", {})
    corregidos = 0

    # 1. Corregimos BCIUO (ON_UVA) sin gastar request
    if "BCIUO" in bonos:
        info = bonos["BCIUO"]
        if (
            info.get("moneda") != "ARS"
            or info.get("tipo") != "Obligación Negociable"
            or info.get("ajuste") != "CER"
        ):
            info["moneda"] = "ARS"
            info["tipo"] = "Obligación Negociable"
            info["ajuste"] = "CER"
            corregidos += 1
            print("Corregido BCIUO (ON_UVA): ARS | Obligación Negociable | ajuste=CER")

    # 2. Filtramos solo los que todavía no tienen nombre descriptivo
    pendientes = [
        t for t in AMBIGUOS
        if t in bonos and bonos[t].get("nombre") == t
    ]
    print(f"Pendientes de consultar detalle en Docta: {len(pendientes)}\n")

    if not pendientes:
        if corregidos > 0:
            with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
                json.dump(db, f, ensure_ascii=False, indent=2)
            print(f"Listo: {corregidos} cambios guardados.")
        else:
            print("No queda ningún bono ambiguo pendiente.")
        return

    token = obtener_token()
    sin_determinar = []
    cortado_429 = False

    for i, ticker in enumerate(pendientes):
        if i > 0:
            time.sleep(PAUSA_SEGUNDOS)

        print(f"Consultando detalle de {ticker} ({i + 1}/{len(pendientes)})...")
        detalle, status = obtener_detalle(token, ticker)

        if status == 429:
            print("\nLímite de Docta alcanzado (429). Guardando lo procesado hasta ahora...")
            cortado_429 = True
            break

        if not detalle:
            print(f"  -> Sin datos para {ticker} (status {status})")
            sin_determinar.append((ticker, f"HTTP {status}"))
            continue

        nombre = detalle.get("name") or ticker
        sub = str(detalle.get("sub_asset_class") or "").strip().upper()
        ley = detalle.get("law")
        moneda, ajuste = inferir_moneda_y_ajuste(nombre)

        info = bonos[ticker]
        info["nombre"] = nombre
        if sub.startswith("SUB_SOBERANO"):
            info["tipo"] = "Bono Provincial"
        elif sub.startswith("ON"):
            info["tipo"] = "Obligación Negociable"
        if ley:
            info["ley"] = ley
        if moneda:
            info["moneda"] = moneda
        if ajuste:
            info["ajuste"] = ajuste

        corregidos += 1
        print(f"  -> {ticker}: '{nombre}' | moneda={moneda or 'REVISAR'} | ajuste={ajuste or 'REVISAR'} | ley={ley}")

        if not moneda:
            sin_determinar.append((ticker, nombre))

    if corregidos > 0:
        with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
        print(f"\nGuardado: {corregidos} activos actualizados en {ARCHIVO_JSON}.")

    if sin_determinar:
        print("\nRevisar manualmente (no se detectó moneda en el nombre):")
        for t, n in sin_determinar:
            print(f"  - {t}: {n}")

    if cortado_429:
        print("\nQuedaron pendientes por límite 429. Volvé a correr el workflow cuando se reinicie el cupo.")


if __name__ == "__main__":
    main()
