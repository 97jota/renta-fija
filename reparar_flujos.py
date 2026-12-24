import json
import os
import time
import requests

ARCHIVO_JSON = "flujos.json"
BASE_URL_DOCTA = "https://api.doctacapital.com.ar/api/v1"
DOCTA_CLIENT_ID = os.environ["DOCTA_CLIENT_ID"]
DOCTA_CLIENT_SECRET = os.environ["DOCTA_CLIENT_SECRET"]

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


def obtener_ajuste(subclase):
    sub = (subclase or "").strip().upper()
    if "CER" in sub:
        return "CER"
    if "DOLLAR_LINKED" in sub:
        return "DOLLAR_LINKED"
    if "BADLAR" in sub or "TAMAR" in sub:
        return "TASA_VARIABLE"
    if sub in {"HARD_DOLLAR", "BOPREAL", "FIXED_RATE", "ON_FIXED_RATE", "SUB_SOBERANO_FIXED_RATE"}:
        return "FIJO"
    return None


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


def traer_mapa_subclases(token):
    headers = {"Authorization": f"Bearer {token}"}
    mapa = {}
    cursor = None
    pagina = 1

    while True:
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor

        print(f"Consultando página {pagina} de /bonds/instruments...")
        r = requests.get(
            f"{BASE_URL_DOCTA}/bonds/instruments",
            headers=headers,
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        body = r.json()

        for item in body.get("data", []):
            ticker = str(item.get("ticker") or "").strip().upper()
            sub = str(item.get("sub_asset_class") or "").strip().upper()
            if ticker and sub:
                mapa[ticker] = sub

        pag = body.get("pagination", {})
        if not pag.get("has_next") or not pag.get("next_cursor"):
            break
        cursor = pag["next_cursor"]
        pagina += 1
        time.sleep(2)

    return mapa


def main():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        db = json.load(f)

    bonos = db.get("bonos", {})
    token = obtener_token()
    mapa = traer_mapa_subclases(token)
    print(f"Total de instrumentos traídos de Docta: {len(mapa)}\n")

    corregidos = 0
    ambiguos = []
    no_encontrados = []

    for ticker, info in bonos.items():
        # Si fue cargado manualmente con nombre descriptivo, solo le agregamos "ajuste" si no lo tiene
        es_manual = info.get("nombre") != ticker

        sub = mapa.get(ticker.upper())
        if not sub:
            if not es_manual:
                no_encontrados.append(ticker)
            continue

        ajuste_nuevo = obtener_ajuste(sub)

        if es_manual:
            if ajuste_nuevo and info.get("ajuste") != ajuste_nuevo:
                info["ajuste"] = ajuste_nuevo
                print(f"Etiquetado ajuste en {ticker} (manual): {ajuste_nuevo} ({sub})")
                corregidos += 1
            continue

        tipo_nuevo = info.get("tipo", "Bono")
        if sub.startswith("SUB_SOBERANO"):
            tipo_nuevo = "Bono Provincial"
        elif sub.startswith("ON"):
            tipo_nuevo = "Obligación Negociable"

        if sub in SUBCLASES_USD:
            moneda_nueva = "USD"
        elif sub in SUBCLASES_ARS:
            moneda_nueva = "ARS"
        else:
            ambiguos.append((ticker, sub))
            continue

        if (
            info.get("moneda") != moneda_nueva
            or info.get("tipo") != tipo_nuevo
            or (ajuste_nuevo and info.get("ajuste") != ajuste_nuevo)
        ):
            print(
                f"Corrigiendo {ticker}: {info.get('moneda')} -> {moneda_nueva} "
                f"| {info.get('tipo')} -> {tipo_nuevo} | ajuste={ajuste_nuevo} ({sub})"
            )
            info["moneda"] = moneda_nueva
            info["tipo"] = tipo_nuevo
            if ajuste_nuevo:
                info["ajuste"] = ajuste_nuevo
            corregidos += 1

    if corregidos > 0:
        with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
        print(f"\nListo: {corregidos} activos actualizados en {ARCHIVO_JSON}.")
    else:
        print("\nNo hubo cambios para aplicar.")

    if ambiguos:
        print("\nRevisar manualmente (subclase ambigua):")
        for t, s in ambiguos:
            print(f"  - {t}: {s}")

    if no_encontrados:
        print("\nNo aparecieron en /bonds/instruments:")
        print("  " + ", ".join(no_encontrados))


if __name__ == "__main__":
    main()
