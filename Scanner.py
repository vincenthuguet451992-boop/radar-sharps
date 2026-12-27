import os
import time
import sqlite3
import requests
from datetime import datetime
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

BOOKMAKERS_SHARPS = ["Pinnacle", "SBOBET", "188BET", "12BET", "SBO", "Singbet", "Mansion88", "M88"]
SEUIL_BAISSE_LIVE = 9.0
SEUIL_BAISSE_PREMATCH = 9.0

def init_db():
    conn = sqlite3.connect("radar_cloud.db")
    c = conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS historique_cotes (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, type_scan TEXT, bookie TEXT, marche TEXT, ligne TEXT, minute TEXT, score TEXT, cote REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS alertes_envoyees (url TEXT, bookie TEXT, marche TEXT, ligne TEXT, PRIMARY KEY (url, bookie, marche, ligne))")
    conn.commit()
    return conn

def envoyer_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    domaine = "api.telegram" + ".org"
    try:
        requests.post(f"https://{domaine}/bot{TELEGRAM_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=10)
    except Exception:
        pass

def recuperer_argent_joue(titre_match):
    try:
        equipe_dom = titre_match.split("-")[0].strip() if "-" in titre_match else titre_match.split("vs")[0].strip()
        if len(equipe_dom) < 3:
            return "Non disponible"
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
        bf_dom = "www.betfair" + ".com"
        res = requests.get(f"https://{bf_dom}/www/sports/navigation/facet/v1/search?textQuery={requests.utils.quote(equipe_dom)}&eventTypeIds=1", headers=headers, timeout=6)
        if res.status_code != 200:
            return "Non disponible (IP restreinte)"
        events = res.json().get("attachments", {}).get("events", {})
        if not events:
            return "Non coté sur Exchange"
        event_id = list(events.keys())[0]
        res_mkt = requests.get(f"https://{bf_dom}/www/sports/exchange/readonly/v1/bymarket?_ak=nzIFcwyWhrlwYMrh&alt=json&eventIds={event_id}&types=MARKET_STATE", headers=headers, timeout=6)
        if res_mkt.status_code == 200:
            total = sum(float(m.get("state", {}).get("totalMatched", 0.0)) for et in res_mkt.json().get("eventTypes", []) for ev in et.get("eventNodes", []) for m in ev.get("marketNodes", []))
            return f"{total:,.0f} € / £".replace(",", " ") if total > 0 else "0 € engagé"
    except Exception:
        return "Non disponible"
    return "Non coté"

def creer_navigateur():
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--blink-settings=imagesEnabled=false")
    options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
    return webdriver.Chrome(options=options)

def verifier_et_alerter(c, url_match, titre, ligue_info, type_scan, bookie, nom_marche, nom_colonne, ligne_jeu, minute_actu, score_actu, cote_actu):
    if cote_actu <= 1.05:
        return
    c.execute("INSERT INTO historique_cotes (url, type_scan, bookie, marche, ligne, minute, score, cote) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (url_match, type_scan, bookie, nom_colonne, ligne_jeu, minute_actu, score_actu, cote_actu))
    c.execute("SELECT minute, score, ligne, cote FROM historique_cotes WHERE url=? AND bookie=? AND marche=? AND ligne=? ORDER BY id DESC LIMIT 15", (url_match, bookie, nom_colonne, ligne_jeu))
    historique = c.fetchall()

    if len(historique) >= 2:
        hist_meme_score = [h for h in historique if h[1] == score_actu]
        if len(hist_meme_score) >= 2:
            cote_depart = hist_meme_score[-1][3]
            baisse = ((cote_depart - cote_actu) / cote_depart) * 100
            seuil = SEUIL_BAISSE_LIVE if type_scan == "LIVE" else SEUIL_BAISSE_PREMATCH
            if baisse >= seuil:
                c.execute("SELECT 1 FROM alertes_envoyees WHERE url=? AND bookie=? AND marche=? AND ligne=?", (url_match, bookie, nom_colonne, ligne_jeu))
                if c.fetchone() is None:
                    argent_joue = recuperer_argent_joue(titre)
                    tableau = f"Min | Score | Line | {nom_colonne}\n"
                    for h_min, h_score, h_ligne, h_cote in hist_meme_score:
                        tableau += f"{h_min:<3} | {h_score:<5} | {h_ligne:<4} | {h_cote:.2f}\n"
                    
                    msg = (
                        f"<b>{bookie}</b>\n"
                        f"⚽ {ligue_info}\n"
                        f"{titre}\n\n"
                        f"{nom_marche} | {baisse:.2f}% drop ({cote_depart:.2f} -> {cote_actu:.2f})\n"
                        f"💰 Argent joué : <b>{argent_joue}</b>\n\n"
                        f"<pre>{tableau}</pre>"
                    )
                    envoyer_telegram(msg)
                    c.execute("INSERT INTO alertes_envoyees VALUES (?, ?, ?, ?)", (url_match, bookie, nom_colonne, ligne_jeu))

def analyser_url(driver, conn, url_match, type_scan):
    c = conn.cursor()
    try:
        driver.get(url_match)
        time.sleep(3)
        titre = driver.title.replace(" Odds, Predictions & H2H | OddsPortal", "").replace(" - ", " vs ")
        parties_url = url_match.split("/")
        ligue_info = f"{parties_url[4].capitalize()} {parties_url[5].replace('-', ' ').title()}" if len(parties_url) > 5 else "Football"

        score_el = driver.find_elements(By.CSS_SELECTOR, "div[data-testid='game-score'], p.text-2xl")
        score_actu = score_el[0].text.strip().replace("\n", "-") if score_el else "0-0"
        min_el = driver.find_elements(By.CSS_SELECTOR, "div[data-testid='game-time'], span.text-red-dark")
        minute_actu = min_el[0].text.strip().replace("'", "") if min_el else ("PRE" if type_scan == "PRE" else "LIVE")
        if "half" in minute_actu.lower() or "45+" in minute_actu:
            minute_actu = "HT"

        issues_1x2 = ["1", "X", "2"]
        for ligne in driver.find_elements(By.CSS_SELECTOR, "div.border-black-borders"):
            html_ligne = ligne.get_attribute("innerHTML")
            bookie = next((b for b in BOOKMAKERS_SHARPS if b.lower() in html_ligne.lower()), None)
            cellules = ligne.find_elements(By.CSS_SELECTOR, "p[data-testid*='odd-container']")
            if bookie and len(cellules) >= 3:
                for i in range(3):
                    try:
                        verifier_et_alerter(c, url_match, titre, ligue_info, type_scan, bookie, "1X2", issues_1x2[i], "FT", minute_actu, score_actu, float(cellules[i].text.strip()))
                    except Exception:
                        continue

        driver.get(url_match.rstrip("/") + "/#over-under;2")
        time.sleep(2.5)
        for bloc in driver.find_elements(By.CSS_SELECTOR, "div.border-black-borders"):
            texte_bloc = bloc.text.strip()
            html_bloc = bloc.get_attribute("innerHTML")
            ligne_buts = next((mot.replace("+", "") for mot in texte_bloc.split() if mot.startswith("+") and any(ch.isdigit() for ch in mot)), "2.50")
            bookie = next((b for b in BOOKMAKERS_SHARPS if b.lower() in html_bloc.lower()), None)
            cellules = bloc.find_elements(By.CSS_SELECTOR, "p[data-testid*='odd-container']")
            if bookie and len(cellules) >= 2:
                try:
                    verifier_et_alerter(c, url_match, titre, ligue_info, type_scan, bookie, "Totals", "Over", ligne_buts, minute_actu, score_actu, float(cellules[0].text.strip()))
                    verifier_et_alerter(c, url_match, titre, ligue_info, type_scan, bookie, "Totals", "Under", ligne_buts, minute_actu, score_actu, float(cellules[1].text.strip()))
                except Exception:
                    continue
        conn.commit()
    except Exception:
        pass

if __name__ == "__main__":
    envoyer_telegram("✅ Test connexion Cloud OK - Radar actif !")
    conn = init_db()
    driver = creer_navigateur()
    op_dom = "www.oddsportal" + ".com"
    try:
        driver.get(f"https://{op_dom}/inplay-odds/live-now/football/")
        time.sleep(4)
        hrefs_live = driver.execute_script("return Array.from(document.querySelectorAll('a')).map(a => a.href);")
        liens_live = list({h for h in hrefs_live if h and len(h.split("/")) > 7 and not any(x in h for x in ["results", "standings", "outrights"])})[:15]
        for u in liens_live:
            analyser_url(driver, conn, u, "LIVE")

        driver.get(f"https://{op_dom}/dropping-odds/")
        time.sleep(4)
        hrefs_pre = driver.execute_script("return Array.from(document.querySelectorAll('a')).map(a => a.href);")
        liens_pre = list({h for h in hrefs_pre if h and len(h.split("/")) > 7 and not any(x in h for x in ["results", "standings", "outrights"])})[:20]
        print(f"Cloud Scan OK | Live: {len(liens_live)} | Pre-match: {len(liens_pre)}")
        for u in liens_pre:
            analyser_url(driver, conn, u, "PRE")
    finally:
        driver.quit()
        conn.close()
