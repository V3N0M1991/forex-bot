import os
import requests
import yfinance as yf
import pandas as pd
from datetime import datetime, timezone
from google import genai

BLOCCHI_VALUTE = {
    "EUR": ["EURUSD=X", "EURGBP=X", "EURJPY=X", "EURAUD=X", "EURCAD=X", "EURCHF=X"],
    "GBP": ["GBPUSD=X", "EURGBP=X", "GBPJPY=X", "GBPAUD=X", "GBPCAD=X", "GBPCHF=X"],
    "USD": ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDCAD=X", "AUDUSD=X", "USDCHF=X"]
}

def scarica_calendario_oggi():
    url = "https://nfs." + "faireconomy.media" + "/ff_calendar_thisweek.json"
    try:
        res = requests.get(url, timeout=15)
        if res.status_code != 200:
            return "Calendario non disponibile."
        eventi = res.json()
        oggi = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rilevanti = []
        for ev in eventi:
            data_ev = ev.get("date", "")[:10]
            valuta = ev.get("country", "")
            impatto = ev.get("impact", "")
            if data_ev == oggi and valuta in ["EUR", "GBP", "USD"] and impatto in ["High", "Medium", "Holiday"]:
                ora = ev.get("date", "")[11:16]
                rilevanti.append(f"{ora} UTC - {valuta} ({impatto}): {ev.get('title', '')}")
        return "\n".join(rilevanti) if rilevanti else "Nessuna news rilevante o festivita oggi per EUR, GBP, USD."
    except Exception as e:
        return f"Errore calendario: {e}"

def analizza_blocchi(modalita_giorno=False):
    risultati = {}
    cache_dati = {}

    for valuta, lista_coppie in BLOCCHI_VALUTE.items():
        rapporti = []
        for simbolo in lista_coppie:
            if simbolo not in cache_dati:
                try:
                    df_h1 = yf.download(simbolo, period="10d", interval="1h", progress=False)
                    if not df_h1.empty:
                        if isinstance(df_h1.columns, pd.MultiIndex):
                            df_h1.columns = df_h1.columns.get_level_values(0)
                        tr = df_h1['High'] - df_h1['Low']
                        atr_breve = float(tr.tail(3).mean()) if modalita_giorno else float(tr.tail(24).mean())
                        atr_lungo = float(tr.tail(120).mean())
                        cache_dati[simbolo] = round(atr_breve / atr_lungo, 2) if atr_lungo > 0 else 1.0
                except Exception:
                    continue
            if simbolo in cache_dati:
                rapporti.append(cache_dati[simbolo])

        if rapporti:
            risultati[valuta] = round(sum(rapporti) / len(rapporti), 2)
    return risultati

def chiedi_a_gemini(medie_vol, calendario, solo_alert=False):
    if not medie_vol:
        return None

    dati_testo = ""
    for valuta, media in medie_vol.items():
        dati_testo += f"- Blocco {valuta}: Indice Volatilita (24h vs 5gg) = {media}\n"

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    if solo_alert:
        prompt = (
            "Sei un sistema di alert Forex rapido. E' stata rilevata un'improvvisa espansione di volatilita' nelle ultime ore.\n"
            f"Dati attuali:\n{dati_testo}\n"
            f"Calendario oggi (UTC - aggiungi +1 ora per l'Italia):\n{calendario}\n\n"
            "Scrivi un messaggio flash di massimo 5-6 righe totali segnalando SOLO quali valute tra EUR, GBP e USD hanno appena superato la soglia di espansione (> 1.05) e se dipende da una news o da un movimento tecnico. Usa emoji pulite e niente asterischi doppi."
        )
    else:
        prompt = (
            "Sei un analista Forex pragmatico. NON fare l'analisi cross per cross.\n"
            "Dividi la risposta ESCLUSIVAMENTE in 3 sezioni: EUR, GBP, USD.\n\n"
            "Dati tecnici delle ultime 24 ore:\n"
            f"{dati_testo}\n"
            "Calendario economico oggi (orari in UTC - aggiungi +1 ora per l'Italia):\n"
            f"{calendario}\n\n"
            "Regole logiche fisse da seguire sempre:\n"
            "1. FESTIVITA (Holiday): Se nel calendario compare 'Holiday' per USD, EUR o GBP, segnalalo subito esplicitamente (es. 'Mercati USA chiusi per festivita') indicando liquidita ridotta.\n"
            "2. Sessione Europea (mattina): se nel calendario ci sono dati High o Medium Impact (come PMI, CPI, PIL, tassi) OPPURE l'indice 24h e' sopra 0.95, indica ATTESA VOLATILITA' / POSSIBILI STRAPPI DIREZIONALI (specificando l'ora italiana del dato). Indica LATERALITA' solo se il calendario e' vuoto e l'indice e' sotto 0.95.\n"
            "3. Apertura America (pomeriggio/sera, dopo le 12:30 UTC): indica VOLATILITA' se ci sono dati High o Medium Impact USA nel pomeriggio oppure se l'indice e' sopra 1.00 (e non e' festa in USA). Altrimenti indica MOVIMENTI CONTENUTI.\n"
            "4. Scrivi 2-3 righe chiare per valuta usando emoji pulite e senza asterischi doppi."
        )

    for modello in ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.0-flash"]:
        try:
            risposta = client.models.generate_content(
                model=modello,
                contents=prompt,
                config={"temperature": 0.1}
            )
            if risposta and risposta.text:
                return risposta.text
        except Exception as e:
            print(f"Tentativo con {modello} fallito: {e}")

    return None

def invia_telegram(testo):
    if not testo:
        return
    token = os.environ["TELEGRAM_TOKEN"]
    chat_ids = os.environ["TELEGRAM_CHAT_ID"].split(",")
    url = "https://api." + "telegram.org" + f"/bot{token}/sendMessage"
    for cid in chat_ids:
        try:
            requests.post(url, data={"chat_id": cid.strip(), "text": testo[:4000]}, timeout=30)
        except Exception as e:
            print("Errore invio Telegram:", e)

if __name__ == "__main__":
    try:
        ora_utc = datetime.now(timezone.utc).hour
        minuto_utc = datetime.now(timezone.utc).minute
        cal = scarica_calendario_oggi()

        # Alle 07:00 UTC (08:00 ora italiana) manda il briefing completo della giornata
        if ora_utc == 7 and minuto_utc < 15:
            medie = analizza_blocchi(modalita_giorno=False)
            print("Briefing mattina 08:00 | Medie 24h:", medie)
            messaggio = chiedi_a_gemini(medie, cal, solo_alert=False)
            invia_telegram(messaggio)
        else:
            # Negli altri orari (ogni 30 min) avvisa SOLO se scatta una forte variazione (> 1.05)
            medie = analizza_blocchi(modalita_giorno=True)
            print("Controllo giorno | Medie 3h:", medie)
            esplosioni = {k: v for k, v in medie.items() if v > 1.05}
            if esplosioni:
                messaggio = chiedi_a_gemini(medie, cal, solo_alert=True)
                invia_telegram("⚡ ALERT VARIAZIONE FOREX ⚡\n\n" + messaggio)
            else:
                print("Nessuna variazione rilevante: nessun messaggio inviato.")
    except Exception as e:
        print("Errore gestito:", e)
