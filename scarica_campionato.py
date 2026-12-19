from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth
from bs4 import BeautifulSoup
import re
import csv
import time
import os
import sys
import subprocess
import random
import json
# 8.11.2026 (richiesta del proprietario: «non vedo i progressi» nel registro del NAS): senza schermo Python scrive a blocchi e
# le righe arrivano in /dati/log/giri.log solo alla fine; così ogni riga va nel registro subito, come quando girava sul PC
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# Dettagli del giro in corso per il M11 Monitor (9.11.2026, richiesta del proprietario: «più dettagli mentre gira sul NAS»):
# categorie fatte / in corso / da fare, partita che si sta scaricando, cosa ha trovato nella precedente, pausa in corso,
# ultime righe del registro e avvisi. Vanno nella colonna «dettagli» di monitor_giro_corrente con ogni avanza().
import collections
DETT = {'categorie': [], 'partita': '', 'prima': '', 'attesa': None, 'registro': [], 'avvisi': [], 'cat_inizio': None}
_RIGHE = collections.deque(maxlen=10)
class _Copia:
    # copia di ogni riga stampata: le ultime 10 per il monitor, quelle con ATTENZIONE/AVVISO/ERRORE tra gli avvisi
    def __init__(self, f):
        self.f, self.resto = f, ''
    def write(self, t):
        try:
            self.resto += t
            while '\n' in self.resto:
                riga, self.resto = self.resto.split('\n', 1)
                riga = riga.rstrip()
                if riga.strip():
                    _RIGHE.append(time.strftime('%H:%M:%S ') + riga.strip()[:160])
                    if re.search(r'ATTENZIONE|AVVISO|ERRORE|tengo i dati salvati', riga) and len(DETT['avvisi']) < 12:
                        DETT['avvisi'].append(riga.strip()[:200])
        except Exception:
            pass
        return self.f.write(t)
    def __getattr__(self, n):
        return getattr(self.f, n)
sys.stdout = _Copia(sys.stdout)
def data_breve(d):
    # «2026-11-08» → «8.11»
    try:
        return f"{int(d[8:10])}.{int(d[5:7])}"
    except (ValueError, TypeError):
        return d or '?'
def _ora_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t if t is not None else time.time()))

import socket
# Indirizzo del sito della federazione. Il 29.10.2026 sera «matchcenter-ftc.football.ch» è sparito dal DNS (football.ch passato
# a Cloudflare, anche gli altri «matchcenter-<regione>» spariti): si usa il vecchio finché esiste, altrimenti «matchcenter.football.ch»
# (stesse pagine, stessi oid/t/sg/ls). Scelto una volta all'avvio; i link letti dalle pagine passano da «sul_sito()».
VECCHIO_SITO = "https://matchcenter-ftc.football.ch"
def _scegli_sito():
    for h in ("matchcenter-ftc.football.ch", "matchcenter.football.ch"):
        try:
            socket.gethostbyname(h)
            return "https://" + h
        except OSError:
            print(f"   (il sito {h} non risponde al DNS)")
    return "https://matchcenter.football.ch"
SITO = _scegli_sito()
def sul_sito(url):
    return url.replace(VECCHIO_SITO, SITO) if url else url
URL_HOME = SITO + "/"

# Pause larghe e mai uguali, come una persona che guarda le pagine con calma (scelta del proprietario:
# meglio lento che bloccato). Tempi in secondi: (minimo, massimo).
# Accorciate di circa un terzo il 24.10 (richiesta del proprietario: con la coppa diventava lunghissimo).
# Accorciate ancora di circa la metà l'8.11.2026 (richiesta del proprietario, con la C1 in più): se il sito comincia a bloccare
# («Just a moment» o pagine vuote nel registro), tornare ai valori di prima: (4, 9), (15, 30), (60, 100), (90, 150).
# 19.12.2026: il sito ha bloccato il NAS (pagine di 1,5 KB in tutte le categorie): tornati ai valori lunghi.
PAUSA_LETTURA = (4, 9)         # su ogni pagina, dopo il caricamento (con un po' di scorrimento)
PAUSA_PARTITE = (15, 30)       # tra una partita e l'altra
PAUSA_LUNGA = (60, 100)        # ogni 6 partite, con passaggio dalla pagina iniziale
PAUSA_CATEGORIE = (90, 150)    # tra una categoria e l'altra
PAUSA_CATEGORIE_SERA = (20, 40)   # la sera (giro dei risultati): poche pagine, il risultato deve arrivare presto
PAUSA_CATEGORIE_CORTA = (15, 25)  # dopo una categoria che non ha aperto nessuna partita (es. girone finito): poche pagine lette (24.11.2026)
OGNI = 6
def pausa(intervallo, perche=""):
    t = random.uniform(*intervallo)
    if perche:
        print(f"   ({perche}: {int(t)} secondi)")
        # nel monitor «pausa di N s …» con il conto alla rovescia (le brevi pause di lettura non si segnalano)
        DETT['attesa'] = {'cosa': perche, 'secondi': int(t), 'fino': _ora_iso(time.time() + t)}
        avanza(None)
    time.sleep(t)
    DETT['attesa'] = None
URL_BASE = SITO + "/default.aspx?oid=12&lng=3&v=584"
# Categorie scaricate: t = categoria, sg = girone, ls = lega (dai link del sito della federazione).
# La C resta nei file di sempre (li usa l'app); le altre in file con il prefisso (es. b_partite.csv).
CATEGORIE = [
    {'nome': 'Youth League C', 'prefisso': '', 't': '32635', 'sg': '71103', 'ls': '26129'},
    {'nome': 'Youth League B', 'prefisso': 'b_', 't': '32631', 'sg': '71102', 'ls': '26128'},
    # Coppa Ticino C («Coppa Bancastato Allievi C», link dato dal proprietario): niente classifica, partite a turni
    # («Girone preliminare», «1/16 finale»…), file ct_*.csv (per ora non usati dall'app). Si aprono tutte le partite
    # giocate (scelta del proprietario: risultati e marcatori di tutte), anche delle squadre di livello 1 e 2.
    {'nome': 'Coppa Ticino C', 'prefisso': 'ct_', 'coppa': True,
     'url': SITO + '/default.aspx?oid=12&lng=3&s=2027&cp=5344'},
    # Seniori 40+ / Gruppo 2 (app a parte, senior.myeleven.ch; link dato dal proprietario dalla pagina di AS Villa Luganese,
    # società v 673): file s_*.csv, scaricati solo con «--senior» (aggiorna_senior.bat), mai insieme ai ragazzi.
    {'nome': 'Seniori 40+', 'prefisso': 's_', 'senior': True, 'v': '673', 't': '79475', 'sg': '70715', 'ls': '25982'},
    # Seniori 40+ / Gruppo 1 (27.10.2026, richiesta del proprietario; link della pagina di FC Rapid Lugano, società v 584, squadra t 76892):
    # file s1_*.csv. Girone e lega letti al primo giro da trova_gruppo() (27.10.2026: sg 70714, ls 25982); senza, li ricerca da solo.
    {'nome': 'Seniori 40+ Gruppo 1', 'prefisso': 's1_', 'senior': True, 'v': '584', 't': '76892', 'sg': '70714', 'ls': '25982'},
    # Allievi C1 (8.11.2026, richiesta del proprietario; link della pagina «Risultati + classifiche» di una squadra: società v 621,
    # squadra t 79481): file c1_*.csv, per ora solo scaricati (l'app li userà dopo). Girone e lega non sono nel link: li cerca
    # trova_gruppo() al primo giro (poi vanno scritti qui, come per il Gruppo 1 dei seniori). Nel giro del mattino e della sera come C e B.
    {'nome': 'Allievi C1', 'prefisso': 'c1_', 'gruppo_da_squadra': True, 'v': '621', 't': '79481', 'sg': '71159', 'ls': '26151'},   # girone e lega trovati l'8.11
    # Allievi B1 e B2 (24.11.2026, richiesta del proprietario; link «Risultati + classifiche» di una squadra, come per la C1):
    # B1 = Allievi B livello 1 (società v 543, squadra t 49106: ABC), B2 = livello 2 (FC Rapid Lugano 2, v 584, t 32634; corretto il 24.11: erano invertiti). Girone e lega li trova
    # trova_gruppo() al primo giro (poi vanno scritti qui). File b1_*.csv e b2_*.csv, per ora solo scaricati (l'app dopo).
    {'nome': 'Allievi B1', 'prefisso': 'b1_', 'gruppo_da_squadra': True, 'v': '543', 't': '49106', 'sg': '71136', 'ls': '26143'},   # girone trovato il 24.11
    {'nome': 'Allievi B2', 'prefisso': 'b2_', 'gruppo_da_squadra': True, 'v': '584', 't': '32634', 'sg': '71140', 'ls': '26145'},   # girone trovato il 24.11
    # 24.11.2026 (richiesta del proprietario): Allievi B livello 2, gruppo 2 (FC Locarno 2, v 575, t 60739; 6 squadre). La B2 di sopra è il gruppo 1
    {'nome': 'Allievi B2 Gruppo 2', 'prefisso': 'b2g2_', 'gruppo_da_squadra': True, 'v': '575', 't': '60739', 'sg': '71141', 'ls': '26145'},
]
# 23.11.2026 (richiesta del proprietario): cambio di girone automatico (primavera). I numeri trovati dal NAS si tengono in
# gironi.json ({prefisso: {sg, ls, dal}}) e valgono più di quelli scritti qui sopra (vedi controlla_gironi).
GIRONI_FILE = 'gironi.json'
def _carica_gironi():
    try:
        g = json.load(open(GIRONI_FILE, encoding='utf-8')) if os.path.exists(GIRONI_FILE) else {}
    except Exception as e:
        print(f"   ({GIRONI_FILE} illeggibile: {e})")
        return
    for c in CATEGORIE:
        v = g.get(c['prefisso'])
        if v and v.get('sg') and v.get('ls'):
            c['sg'], c['ls'], c['girone_auto'] = str(v['sg']), str(v['ls']), True
_carica_gironi()
CAT = CATEGORIE[0]   # categoria in lavorazione
SOLO = None          # giro della sera («--sera»): codici delle sole partite da visitare (le altre restano come sono)
def file_cat(nome):
    return CAT['prefisso'] + nome
LINK_GARE = {}   # coppa: indirizzo della pagina di ogni partita, preso così com'è dalla pagina della coppa
def url_base():
    # società della pagina: quella della categoria (senior: AS Villa Luganese), altrimenti FC Rapid Lugano
    return URL_BASE.replace('v=584', 'v=' + CAT['v']) if CAT.get('v') else URL_BASE
def url_gara(g):
    if CAT.get('coppa'):
        return sul_sito(LINK_GARE.get(g)) or f"{SITO}/default.aspx?oid=12&lng=3&tg={g}"
    return f"{url_base()}&t={CAT['t']}&sg={CAT['sg']}&ls={CAT['ls']}&tg={g}"

def scarica_html_con_playwright(page, url, nome_file_debug=None):
    ascolta_loghi(page)
    try:
        page.goto(sul_sito(url), wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        print(f"   ATTENZIONE: Timeout o errore durante il caricamento di {url}: {e}")
        return ""

    for _ in range(20):
        try:
            if "Just a moment" not in page.title():
                break
        except:
            pass
        time.sleep(1)
    # «lettura» della pagina: qualche scorrimento lento, poi una pausa
    try:
        for _ in range(random.randint(2, 4)):
            page.mouse.wheel(0, random.randint(250, 700))
            time.sleep(random.uniform(0.8, 2.0))
    except Exception:
        pass
    pausa(PAUSA_LETTURA)
    
    try:
        html = page.content()
    except Exception as e:
        print(f"   ATTENZIONE: non riesco a leggere la pagina {url}: {e}")
        html = ""
    if "Just a moment" in html[:5000]:
        print("   ATTENZIONE: il sito ha mostrato la pagina di controllo anti-robot («Just a moment»)")
    raccogli_loghi(html)
    raccogli_squadre(html, url)
    
    if nome_file_debug:
        # nella cartella «debug» (esclusa da Git): così i file di controllo non bloccano mai il git pull
        os.makedirs("debug", exist_ok=True)
        nome_file_debug = os.path.join("debug", nome_file_debug)
        with open(nome_file_debug, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"   (Debug: HTML salvato in {nome_file_debug}, lunghezza {len(html)})")
        
    return html


# --- LOGHI DEI CLUB (21.11.2026, richiesta del proprietario) ---
# Le pagine della federazione mostrano il logo del club come <img src="https://blob.football.ch/logos/Verein/<numero>.gif" alt="<club>">.
# Ogni pagina aperta dal giro viene guardata (raccogli_loghi); alla fine del giro del mattino (e della prova) scarica_loghi
# scarica una volta sola i loghi nuovi in icons/club/ e scrive loghi_club.json {nome del club: file}: l'app li usa per le squadre
# che non hanno un logo in LOGHI (amichevoli, squadre nuove). Da GitHub e da qui quell'indirizzo risponde 403: si prova dal NAS.
LOGHI_VISTI = {}   # indirizzo -> nome del club
# 21.11.2026: la richiesta diretta dell'immagine riceve 403 (prova del NAS); il browser invece la scarica già mostrando la pagina:
# si tiene il contenuto mentre passa (risposte del browser con «logos/» nell'indirizzo)
LOGHI_BYTES = {}   # indirizzo -> (stato, tipo, contenuto)
PAGINE_ASCOLTATE = set()

def chiave_logo(u):
    m = re.search(r'logos/[^?#]+', u or '', re.I)
    return m.group(0).lower() if m else ''

def _risposta_logo(r):
    try:
        u = chiave_logo(r.url)   # stessa chiave per l'indirizzo della pagina e per quello caricato dal browser
        if not u or u in LOGHI_BYTES and LOGHI_BYTES[u][0] == 200:
            return
        tipo = (r.headers.get('content-type') or '').lower()
        corpo = r.body() if r.status == 200 else b''
        LOGHI_BYTES[u] = (r.status, tipo, corpo)
    except Exception:
        pass

def ascolta_loghi(page):
    if id(page) not in PAGINE_ASCOLTATE:
        PAGINE_ASCOLTATE.add(id(page))
        page.on('response', _risposta_logo)
RE_LOGO = re.compile(r'<img\b[^>]*>', re.I)

# --- CODICI DELLE SQUADRE (21.11.2026, richiesta del proprietario: «scaricare tutte le amichevoli») ---
# Per leggere le amichevoli di una squadra serve la sua pagina (v = società, t = squadra). I codici si raccolgono dai link
# delle pagine che il giro apre già (testo del link = nome della squadra) e si tengono in squadre_ids.json.
SQUADRE_ID_FILE = 'squadre_ids.json'
try:
    with open(SQUADRE_ID_FILE, encoding='utf-8') as _f:
        SQUADRE_ID = json.load(_f) or {}
except Exception:
    SQUADRE_ID = {}
SQUADRE_ID_PRIMA = dict(SQUADRE_ID)
RE_LINK_SQ = re.compile(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', re.I | re.S)

LINK_VISTI = {'tutti': 0, 'con_partita': 0, 'esempi': []}

def raccogli_squadre(html, url_pagina=''):
    # 21.11.2026: anche i link che portano il codice della partita (tg=) — nelle pagine delle partite i link alle squadre
    # probabilmente lo hanno — ma non quelli che riportano alla squadra della pagina stessa (v e t uguali all'indirizzo aperto)
    up = (url_pagina or '').replace('&amp;', '&')
    pv, pt = re.search(r'[?&]v=(\d+)', up), re.search(r'[?&]t=(\d+)', up)
    try:
        for href, testo in RE_LINK_SQ.findall(html or ''):
            h = href.replace('&amp;', '&')
            v, t = re.search(r'[?&]v=(\d+)', h), re.search(r'[?&]t=(\d+)', h)
            if not v:
                continue
            if not t:
                # 21.11.2026 (dal proprietario: nella classifica «R.A. Malcantone» porta alla società FC Pura, v=634):
                # link alla sola società con il nome della squadra -> codice della società; la squadra si cerca poi nel suo menu
                if 'a=' not in h and 'tg=' not in h:
                    nome = ' '.join(re.sub(r'<[^>]+>', ' ', testo).replace('&amp;', '&').split())
                    if 2 < len(nome) <= 60:
                        pref = (CAT or {}).get('prefisso', '') if isinstance(CAT, dict) else ''
                        k = pref + '|' + re.sub(r'\s*\([^)]*\)\s*$', '', nome)
                        if k not in SQUADRE_ID:
                            SQUADRE_ID[k] = [v.group(1), '']
                        LINK_VISTI['societa'] = LINK_VISTI.get('societa', 0) + 1
                continue
            if pv and pt and v.group(1) == pv.group(1) and t.group(1) == pt.group(1):
                continue
            LINK_VISTI['tutti'] += 1
            if 'tg=' in h:
                LINK_VISTI['con_partita'] += 1
            if len(LINK_VISTI['esempi']) < 3:
                LINK_VISTI['esempi'].append(' '.join(re.sub(r'<[^>]+>', ' ', testo).split())[:25])
            nome = ' '.join(re.sub(r'<[^>]+>', ' ', testo).replace('&amp;', '&').split())
            if 2 < len(nome) <= 60 and not re.search(r'lega|youth league|allievi|junior|senior|calendario|classific|risultat', nome, re.I):
                # 21.11.2026: chiave con il prefisso della categoria che si sta scaricando (lo stesso nome, es. FC Rapid Lugano,
                # è una squadra diversa nella C e nella B); nella coppa il nome senza livello «(YL C)»
                pref = (CAT or {}).get('prefisso', '') if isinstance(CAT, dict) else ''
                k = pref + '|' + re.sub(r'\s*\([^)]*\)\s*$', '', nome)
                if not SQUADRE_ID.get(k) or not SQUADRE_ID[k][1]:
                    SQUADRE_ID[k] = [v.group(1), t.group(1)]
    except Exception:
        pass

def salva_squadre():
    # si tengono solo i nomi che sono squadre vere (classifiche e partite dei file), non le voci dei menu
    noti = set()
    for f in os.listdir('.'):
        if f.endswith('partite.csv') or f.endswith('classifica_squadre.csv') or f == 'amichevoli.csv':
            for r in leggi_csv(f):
                for k in ('Squadra', 'casa', 'ospite'):
                    if r.get(k):
                        noti.add(re.sub(r'\s*\([^)]*\)\s*$', '', r[k]).strip())
    for k in [k for k in SQUADRE_ID if k.split('|', 1)[-1] not in noti]:
        del SQUADRE_ID[k]
    if SQUADRE_ID != SQUADRE_ID_PRIMA:
        with open(SQUADRE_ID_FILE, 'w', encoding='utf-8') as f:
            json.dump(dict(sorted(SQUADRE_ID.items())), f, ensure_ascii=False, indent=1)
            f.write('\n')

def squadre_categoria(c):
    """Nomi delle squadre della categoria (dalla sua classifica) con i codici trovati, se ci sono."""
    nomi = [r.get('Squadra', '').strip() for r in leggi_csv(c['prefisso'] + 'classifica_squadre.csv') if r.get('Squadra')]
    # le squadre della C giocano anche la coppa (ct_): lì i codici sono gli stessi
    return [(n, SQUADRE_ID.get(c['prefisso'] + '|' + n) or (SQUADRE_ID.get('ct_|' + n) if c['prefisso'] == '' else None)) for n in nomi]

def raccogli_loghi(html):
    try:
        for tag in RE_LOGO.findall(html or ''):
            m = re.search(r'src="([^"]*logos/(?:Verein|Team|Club)[^"]*)"', tag, re.I)
            if not m:
                continue
            a = re.search(r'alt="([^"]*)"', tag)
            nome = (a.group(1) if a else '').replace('&amp;', '&').strip()
            url = m.group(1).replace('&amp;', '&')
            if url.startswith('//'):
                url = 'https:' + url
            if nome and url.startswith('http'):
                LOGHI_VISTI.setdefault(url, nome)
    except Exception:
        pass

def immagine(tipo, corpo):
    return len(corpo) >= 100 and ('image' in tipo or corpo[:4] in (b'GIF8', b'\x89PNG') or corpo[:3] == b'\xff\xd8\xff')

def scarica_loghi(page, massimo=40):
    """Scarica i loghi dei club visti nelle pagine del giro che non sono ancora in loghi_club.json. Ritorna un riassunto."""
    os.makedirs('debug', exist_ok=True)
    try:
        with open(os.path.join('debug', 'loghi_visti.json'), 'w', encoding='utf-8') as f:
            json.dump(LOGHI_VISTI, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    mappa = {}
    if os.path.exists('loghi_club.json'):
        try:
            with open('loghi_club.json', encoding='utf-8') as f:
                mappa = json.load(f) or {}
        except Exception:
            mappa = {}
    prima = dict(mappa)
    nuovi, falliti, fatti = [], [], 0
    for url, nome in sorted(LOGHI_VISTI.items(), key=lambda x: x[1]):
        if nome in mappa:
            continue
        if fatti >= massimo:
            break
        base = re.sub(r'[^A-Za-z0-9._-]', '_', url.split('?')[0].rsplit('/', 1)[-1])
        dest = os.path.join('icons', 'club', base)
        try:
            if not os.path.exists(dest):
                fatti += 1
                stato, tipo, corpo = LOGHI_BYTES.get(chiave_logo(url), (0, '', b''))   # preso dal browser mentre mostrava la pagina
                if stato != 200 or not immagine(tipo, corpo):
                    # ripiego: la pagina dell'immagine aperta dal browser (con la provenienza del sito)
                    time.sleep(random.uniform(1.0, 2.5))
                    r = page.goto(url, wait_until="load", timeout=30000, referer=sul_sito(URL_HOME))
                    stato = r.status if r else 0
                    tipo = ((r.headers.get('content-type') if r else '') or '').lower()
                    corpo = r.body() if r and r.ok else b''
                if stato != 200 or not immagine(tipo, corpo):
                    falliti.append(f"{nome} ({stato or 'non visto'}, {tipo or '?'}, {len(corpo)} byte)")
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, 'wb') as f:
                    f.write(corpo)
            mappa[nome] = dest.replace(os.sep, '/')
            nuovi.append(nome)
        except Exception as e:
            falliti.append(f"{nome} ({str(e)[:60]})")
    if mappa != prima:
        with open('loghi_club.json', 'w', encoding='utf-8') as f:
            json.dump(dict(sorted(mappa.items())), f, ensure_ascii=False, indent=1)
            f.write('\n')
    ok_b = sum(1 for v in LOGHI_BYTES.values() if v[0] == 200)
    r = f"loghi: {len(LOGHI_VISTI)} visti, dal browser {ok_b}/{len(LOGHI_BYTES)}, {len(nuovi)} nuovi" + (f" ({', '.join(nuovi[:6])}{'…' if len(nuovi) > 6 else ''})" if nuovi else '') + \
        (f", non scaricati {len(falliti)}: {', '.join(falliti[:3])}" if falliti else '')
    print("   " + r)
    return r

# --- 1. ESTRAZIONE CLASSIFICA ---
def estrai_classifica(html):
    soup = BeautifulSoup(html, 'html.parser')
    classifica = []
    tabelle = soup.find_all('table')
    for tabella in tabelle:
        righe = tabella.find_all('tr')
        if len(righe) > 3:
            for riga in righe:
                celle = riga.find_all(['td', 'th'])
                if len(celle) >= 10: 
                    testo_celle = [c.get_text(strip=True) for c in celle]
                    if testo_celle[0].replace('.', '').isdigit():
                        pos = testo_celle[0]
                        squadra = testo_celle[1]
                        pg = testo_celle[2]
                        v = testo_celle[3]
                        n = testo_celle[4]
                        p = testo_celle[5]
                        idx_gol = 7 if testo_celle[6].startswith('(') else 6
                        # 3.33: tra parentesi i punti di penalità ufficiali (RG art. 48, fair play)
                        pp = testo_celle[6].strip('()') if testo_celle[6].startswith('(') else ''
                        gol_totale = f"{testo_celle[idx_gol]}:{testo_celle[idx_gol+2]}"
                        dr = testo_celle[idx_gol + 3]
                        punti = testo_celle[idx_gol + 4]
                        classifica.append([pos, squadra, pg, v, n, p, gol_totale, dr, punti, pp])
            if classifica:
                break
    return classifica

# --- 1a. PARTITE RINVIATE (6.11.2026, richiesta del proprietario: Origlio–Rancate dei senior, gara 4399255) ---
# Nel calendario la federazione segna lo stato con una lettera (<span class="spielStatus">R</span>) e in fondo al riquadro
# scrive la legenda («R = rinviata», visto in debug_calendario.html del 22.10); in tedesco/francese «verschoben», «renvoyé».
RINV = re.compile(r'rinvi|verschob|renvoy|postpon', re.I)
def legenda_stati(soup):
    """Legenda sotto l'elenco: {«R»: «rinviata», …} (lettera → parola, minuscola)."""
    leg = {}
    for d in soup.select('.textSpielStatus'):
        sp = d.select_one('.spielStatus')
        if sp:
            lettera = sp.get_text(strip=True)
            parola = d.get_text(" ", strip=True).split('=', 1)[-1].strip(' \xa0').lower()
            leg[lettera] = parola
            if lettera not in LEGENDA_VISTA:
                LEGENDA_VISTA[lettera] = parola
                print(f"   (legenda del calendario: {lettera} = {parola})")
    return leg
LEGENDA_VISTA = {}
def stato_riga(el, leg):
    """Stato della partita dalla lettera della federazione («R» al posto del risultato, spiegata dalla legenda):
    «rinviata» per R (anche verschoben/renvoyé), per le altre lettere la parola della legenda (es. forfait, sospesa)."""
    for sp in el.select('.spielStatus'):
        t = sp.get_text(strip=True)
        parola = leg.get(t, '') or ('rinviata' if t == 'R' else t.lower())
        if RINV.search(parola) or RINV.search(t):
            return 'rinviata'
        if parola:
            return parola
    for cl in ('torA', 'torB', 'goals'):   # «R» scritta direttamente nella casella del risultato
        x = el.select_one('.' + cl)
        if x and x.get_text(strip=True) == 'R':
            return 'rinviata'
    return 'rinviata' if RINV.search(el.get_text(" ", strip=True)) else ''
def stato_pagina(html):
    """Pagina della partita: lettera o scritta di stato (classi con «status»/«Status») e intestazione della partita."""
    soup = BeautifulSoup(html, 'html.parser')
    leg = legenda_stati(soup)
    for el in soup.select('[class*="tatus"], .shortSpielort, h1, h2, h3'):
        if 'textSpielStatus' in el.get('class', []) or el.find_parent(class_='textSpielStatus'):
            continue   # la legenda («R = rinviata») c'è anche quando nessuna partita è rinviata
        t = el.get_text(" ", strip=True)
        if RINV.search(t) or (el.get('class') and 'spielStatus' in el.get('class') and RINV.search(leg.get(t, ''))):
            return 'rinviata'
    return ''

solo_gol = lambda t: t if re.fullmatch(r'\d+', t or '') else ''   # «R» o altre lettere al posto del risultato: gol vuoti

# --- 1b. ESTRAZIONE CALENDARIO (data, ora, squadre, risultato) ---
def estrai_calendario(html):
    soup = BeautifulSoup(html, 'html.parser')
    partite = []
    leg = legenda_stati(soup)
    for lista in soup.select('.nisListeRD'):
        data = ""
        for el in lista.find_all(recursive=False):
            if 'sppTitel' in el.get('class', []):
                m = re.search(r'(\d{2})\.(\d{2})\.(\d{4})', el.get_text())
                data = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""
                continue
            def testo(classe):
                t = el.select_one('.' + classe)
                return t.get_text(strip=True) if t else ""
            casa, ospite = testo('teamA'), testo('teamB')
            if not casa or not ospite:
                continue
            m = re.search(r'tg=(\d+)', el.get('href', ''))
            partite.append({'gara': m.group(1) if m else "", 'data': data, 'ora': testo('time'),
                            'casa': casa, 'ospite': ospite,
                            'gol_casa': solo_gol(testo('torA')), 'gol_ospite': solo_gol(testo('torB')), 'stato': stato_riga(el, leg)})
    return partite

# --- 1b2. CALENDARIO DELLA COPPA ---
# La pagina della coppa non è stata vista da qui (il sito blocca): si cercano le partite come nel calendario
# (squadre in .teamA/.teamB, gol in .torA/.torB, ora in .time), la data nella riga o nel titolo prima,
# il turno nel titolo più vicino prima della partita (es. «Ottavi di finale», «1. turno»).
TURNO = re.compile(r'turno|girone|preliminar|finale|ottav|quart|semi|sedicesim|1/\d', re.I)
def estrai_calendario_coppa(html):
    soup = BeautifulSoup(html, 'html.parser')
    partite, viste = [], set()
    leg = legenda_stati(soup)
    def data_in(testo):
        m = re.search(r'(\d{2})\.(\d{2})\.(\d{4})', testo)
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""
    for a in soup.select('.teamA'):
        riga = a.parent
        while riga is not None and not riga.select_one('.teamB'):
            riga = riga.parent
        if riga is None:
            continue
        while riga.parent is not None and len(riga.parent.select('.teamA')) == 1:   # tutta la riga della partita (ora, gol, link)
            riga = riga.parent
        if id(riga) in viste:
            continue
        viste.add(id(riga))
        def testo(classe):
            t = riga.select_one('.' + classe)
            return ' '.join(t.get_text(" ", strip=True).split()) if t else ""   # «FC Chiasso (YL C)» con lo spazio
        casa, ospite = testo('teamA'), testo('teamB')
        if not casa or not ospite:
            continue
        link = riga if riga.name == 'a' else (riga.find('a', href=re.compile(r'tg=\d+')) or riga.find_parent('a'))
        href = link.get('href', '') if link else ''
        m = re.search(r'tg=(\d+)', href)
        gara = m.group(1) if m else ""
        if gara:
            LINK_GARE[gara] = href if href.startswith('http') else SITO + ('' if href.startswith('/') else '/') + href.replace('&amp;', '&')
        data = data_in(riga.get_text(" ", strip=True))
        if not data:
            t = riga.find_previous(class_='sppTitel')
            data = data_in(t.get_text(" ", strip=True)) if t else ""
        turno = ""
        for t in riga.find_all_previous(string=TURNO, limit=40):
            frase = ' '.join(t.split()).split(' - ')[0]   # «1/16 FINALE - COPPA BANCASTATO ALLIEVI C»
            if 3 <= len(frase) <= 40 and not t.find_parent(['script', 'style', 'a', 'option']):
                turno = frase
                break
        partite.append({'gara': gara, 'data': data, 'ora': testo('time'), 'casa': casa, 'ospite': ospite,
                        'gol_casa': solo_gol(testo('torA')), 'gol_ospite': solo_gol(testo('torB')), 'turno': turno, 'stato': stato_riga(riga, leg)})
    if not partite:
        partite = estrai_calendario_coppa_elenco(soup, data_in)
    return partite


# Pagina della coppa vista il 26.10 (debug/ct_debug_calendario.html): ogni turno è un riquadro «Girone preliminare - Coppa …»
# con le date (.sppTitel) e una riga per partita, <a class="list-group-item" href="…tg=4406586">: ora, le due squadre
# («MG Denti della Vecchia (All.C L2)») in due .col-sm-5 e, se giocata, i gol in .goals. In alto c'è anche l'elenco
# delle prossime partite: le stesse partite compaiono due volte e si tengono una sola volta (stesso codice gara).
def estrai_calendario_coppa_elenco(soup, data_in):
    partite, viste = [], set()
    leg = legenda_stati(soup)
    pulito = lambda el: ' '.join(el.get_text(" ", strip=True).split()) if el else ""
    for a in soup.select('a.list-group-item[href*="tg="]'):
        m = re.search(r'tg=(\d+)', a.get('href', ''))
        if not m or m.group(1) in viste:
            continue
        gara = m.group(1)
        squadre = [pulito(x) for x in a.select('.col-sm-9 .col-sm-5')]
        if len(squadre) < 2 or not squadre[0] or not squadre[1]:
            continue
        viste.add(gara)
        href = a['href']
        LINK_GARE[gara] = href if href.startswith('http') else SITO + ('' if href.startswith('/') else '/') + href.replace('&amp;', '&')
        # risultato: il primo numero di ogni casella (anche se il sito aggiunge altro, es. «2*» o «2 (4)»); i rigori,
        # se il sito li scrive, nella colonna «rigori» (es. «4:3»): servono all'app per sapere chi passa il turno
        gol = [re.match(r'\s*(\d+)', pulito(x)) for x in a.select('.goals .col-sm-5')]
        gol = [g.group(1) for g in gol] if len(gol) == 2 and all(gol) else ['', '']
        rigori = ''
        ora = pulito(a.select_one('.col-sm-1'))
        if gol[0]:
            caselle = [pulito(x) for x in a.select('.goals .col-sm-5')]
            testo_riga = pulito(a)
            # i rigori si cercano fuori da ora e nomi delle squadre (28.10: «20:00» e lettere come «ie» di Sassariente
            # o «rig» di Origlio venivano lette come rigori); sigle solo con i punti
            resto = testo_riga
            for t in [ora] + squadre[:2]:
                if t:
                    resto = resto.replace(t, ' ')
            KW = r'(?<![A-Za-zÀ-ÿ])(?:rigori|rig\.|d\.\s?c\.\s?r\.?|n\.\s?r\.|i\.\s?E\.|penalt\w*)'
            pc = [re.search(r'\((\d+)\)\s*$', c) for c in caselle]   # «2 (4)» / «2 (3)»: rigori in ogni casella
            m_r = ((pc[0].group(1), pc[1].group(1)) if len(pc) == 2 and all(pc) else None)
            if not m_r:
                m = (re.search(r'\((\d+)\s*[:\-]\s*(\d+)\)', resto)
                     or re.search(KW + r'\D{0,12}(\d+)\s*[:\-]\s*(\d+)', resto, re.I)
                     or re.search(r'(\d+)\s*[:\-]\s*(\d+)\D{0,12}' + KW, resto, re.I))
                m_r = m.groups() if m else None
            if m_r and gol[0] == gol[1]:
                rigori = f"{m_r[0]}:{m_r[1]}"
            elif gol[0] == gol[1] or any(not re.fullmatch(r'\d+', c) for c in caselle):
                print(f"   AVVISO: {squadre[0]} – {squadre[1]}: risultato «{' / '.join(caselle)}» (riga: «{testo_riga[:120]}»)")
        t = a.find_previous(class_='sppTitel')
        data = data_in(pulito(t)) if t else ""
        testa = a.find_previous(['h4', 'h3'])
        turno = pulito(testa).split(' - ')[0].strip() if testa else ""
        partite.append({'gara': gara, 'data': data, 'ora': ora if re.fullmatch(r'\d{1,2}:\d{2}', ora) else '',
                        'casa': squadre[0], 'ospite': squadre[1], 'gol_casa': gol[0], 'gol_ospite': gol[1], 'turno': turno, 'rigori': rigori,
                        'stato': stato_riga(a, leg)})
    return partite

# --- 1c. CAMPO DELLA PARTITA ---
# In cima alla pagina della partita: «Meisterschaft - Youth League C / Herbstrunde - 05.09.2026 14:30 - Campo Seseglio, Seseglio - A»
# (l'ultima lettera è il terreno, non serve). Stringa vuota se non c'è.
def estrai_campo(html):
    el = BeautifulSoup(html, 'html.parser').select_one('.shortSpielort')
    if not el:
        return ""
    m = re.search(r'\d{2}\.\d{2}\.\d{4}(?:\s+\d{1,2}:\d{2})?\s+-\s+(.+?)(?:\s+-\s+[A-Z0-9]{1,2})?\s*$', el.get_text(" ", strip=True))
    if not m:
        return ""
    # nella B davanti al campo c'è anche il numero di gara («no. gara: 183687 - Campo Maglio, …»): si toglie
    return re.sub(r'^no\.?\s*gara:?\s*\d+\s*-\s*', '', ' '.join(m.group(1).split()), flags=re.I)

# --- 2. ESTRAZIONE DETTAGLI PARTITA ---
def estrai_dettagli_partita(html, gara_id):
    soup = BeautifulSoup(html, 'html.parser')
    
    marcatori = []
    cartellini = []
    formazioni = []
    
    # A) Estrai MARCATORI
    # Un gol è ogni evento della cronaca con il risultato aggiornato (es. «1:1») e la parola «Rete»
    # (o l'evento di tipo 1). Se manca «Marcatore» (autogol o marcatore non indicato dal sito)
    # il gol si tiene lo stesso, con giocatore «Autogol» o vuoto: così il conto torna col risultato.
    visti = set()
    for li in soup.select('li[data-eid]'):
        time_tag = li.select_one('time.timeline-time')
        if not time_tag: continue
        minuto = time_tag.get_text(strip=True)
        panel = li.select_one('.panel-body')
        testo = (panel or li).get_text(" ", strip=True)
        m_ris = re.search(r'(\d+:\d+)', testo)
        if not m_ris: continue
        if li.get('data-eid') != '1' and not re.search(r'\b(Rete|Autorete|Autogol)\b', testo, re.I): continue
        risultato = m_ris.group(1)
        if risultato in visti: continue
        visti.add(risultato)
        m_squadra = re.search(r'(?:Rete|Autorete|Autogol)\s+(\w+)', testo, re.I)
        m_marcatore = re.search(r'Marcatore\s+(.+?)(?:\s+\(Penalty\))?$', testo)
        squadra = m_squadra.group(1) if m_squadra else "?"
        if m_marcatore:
            nome = ' '.join(m_marcatore.group(1).split())
        elif re.search(r'Autorete|Autogol', testo, re.I):
            nome = "Autogol"
        else:
            nome = ""
        rigore = "Sì" if "(Penalty)" in testo else ""
        marcatori.append({'gara': gara_id, 'minuto': minuto, 'squadra': squadra, 'giocatore': nome, 'rigore': rigore, 'risultato': risultato})

    # B) Estrai CARTELLINI
    for li in soup.find_all('li'):
        time_tag = li.select_one('time.timeline-time')
        if not time_tag: continue
        minuto = time_tag.get_text(strip=True)
        testo_completo = li.get_text(" ", strip=True)
        if "Ammonizione" in testo_completo or "Espulsione" in testo_completo:
            tipo = "Giallo" if "Ammonizione" in testo_completo else "Rosso"
            m_dettaglio = re.search(r'(?:Ammonizione|Espulsione)\s+(.+?)\s+\(([^)]+)\)', testo_completo)   # la squadra può avere più parole (es. «Moesano Calcio»)
            if m_dettaglio:
                giocatore = ' '.join(m_dettaglio.group(1).split())
                squadra = m_dettaglio.group(2).strip()
            else:
                giocatore = testo_completo.split("Ammonizione")[-1].split("Espulsione")[-1].strip()
                squadra = "Sconosciuta"
            cartellini.append({'gara': gara_id, 'minuto': minuto, 'giocatore': giocatore, 'squadra': squadra, 'tipo': tipo})

    # C) Estrai FORMAZIONI (Titolari, Panchina e Staff)
    for tabella in soup.find_all('table'):
        if tabella.find('div', class_='aufTitel'):
            is_panchina = False
            is_staff = False
            for tr in tabella.find_all('tr'):
                titolo_div = tr.find('div', class_='aufTitel')
                if titolo_div:
                    testo_titolo = titolo_div.get_text(strip=True)
                    if "riserva" in testo_titolo.lower():
                        is_panchina = True
                        is_staff = False
                    elif "allenatore" in testo_titolo.lower():
                        is_staff = True
                        is_panchina = False
                    continue
                
                td_time = tr.find('td', class_='eventsTime')
                td_text = tr.find('td', class_='eventsText')
                if td_time and td_text:
                    numero = td_time.get_text(strip=True)
                    nome_div = td_text.find('div', class_='aufName')
                    ruolo_div = td_text.find('div', class_='aufPos')
                    
                    if nome_div:
                        nome = ' '.join(nome_div.get_text(strip=True).split())   # niente spazi doppi
                        ruolo = ruolo_div.get_text(strip=True) if ruolo_div else ""
                        
                        if is_staff:
                            formazioni.append({'gara': gara_id, 'numero': numero, 'nome': nome, 'ruolo': 'Allenatore', 'stato': 'Staff'})
                        else:
                            stato = "Panchina" if is_panchina else "Titolare"
                            formazioni.append({'gara': gara_id, 'numero': numero, 'nome': nome, 'ruolo': ruolo, 'stato': stato})

    return marcatori, cartellini, formazioni

# --- 3. CONTROLLO DEI DATI PRIMA DI SALVARE ---
def leggi_csv(nome):
    try:
        with open(nome, encoding='utf-8') as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []

def prendi_da_github():
    """Prima di scaricare prende da GitHub le modifiche fatte nel frattempo (per esempio i risultati
    inseriti a mano la domenica): così i dati nuovi partono da lì e il bat non trova conflitti.
    Solo avanti veloce: se non si può, avvisa e prosegue come prima."""
    if os.environ.get("GITHUB_ACTIONS") == "true" or not os.path.isdir('.git'):
        return
    if os.environ.get("GIRO_NAS") == "1":   # sul NAS lo fa già nas/giro.sh (che tiene i dati non ancora caricati)
        return
    print("Prendo da GitHub le ultime modifiche...")
    try:
        r = subprocess.run(['git', 'pull', '--ff-only', 'origin', 'main'], capture_output=True, text=True, timeout=120)
        if r.returncode == 0:
            print("   -> fatto")
        else:
            motivo = (r.stderr or r.stdout).strip().splitlines()
            print("   ATTENZIONE: non riuscito, proseguo con i dati di questo PC")
            if motivo:
                print("   Motivo: " + " / ".join(motivo[-3:]))
    except Exception as e:
        print(f"   ATTENZIONE: git non disponibile ({e}), proseguo")

def ripara_partite_del_giorno(calendario, adesso=None):
    """6.11.2026 (Senior: Gravesano–Tenero e Origlio–Rancate del 6.11 sera): nel giorno della partita il sito mostra
    la riga senza il collegamento alla partita (niente codice gara) e a volte con «0:0» prima del calcio d'inizio.
    Senza codice la partita non si riguarda la sera e i pronostici non la trovano; lo «0:0» sembrerebbe un risultato.
    Il codice si riprende dai dati salvati (stessa data e squadre) e un risultato prima della fine si toglie."""
    adesso = adesso or time.time()
    salvati = {(r.get('data'), r.get('casa'), r.get('ospite')): r for r in leggi_csv(file_cat('partite.csv')) if r.get('gara')}
    ripresi, tolti = [], []
    for r in calendario:
        if not r.get('gara'):
            v = salvati.get((r.get('data'), r.get('casa'), r.get('ospite')))
            if v:
                r['gara'] = v['gara']
                ripresi.append(f"{r['casa']} – {r['ospite']}")
        if str(r.get('gol_casa', '')).strip() != '':
            try:
                inizio = time.mktime(time.strptime(f"{r['data']} {r['ora']}", "%Y-%m-%d %H:%M"))
            except (ValueError, KeyError):
                continue
            if adesso < inizio + 80 * 60:   # una partita non può essere finita prima di 80 minuti (Senior 2×40)
                r['gol_casa'], r['gol_ospite'] = '', ''
                if 'rigori' in r:
                    r['rigori'] = ''
                tolti.append(f"{r['casa']} – {r['ospite']}")
    if ripresi:
        print(f"   -> codice della partita ripreso dai dati salvati (il sito non lo mostra oggi): {', '.join(ripresi)}")
    if tolti:
        print(f"   -> risultato tolto da partite non ancora finite (es. «0:0» prima del calcio d'inizio): {', '.join(tolti)}")

def tieni_risultati_manuali(calendario):
    """Un risultato già salvato (anche inserito a mano dalle schermate della domenica) non sparisce
    se il sito non lo mostra ancora: si tiene finché il sito non lo pubblica (allora vale quello del sito)."""
    vecchi = {r['gara']: r for r in leggi_csv(file_cat('partite.csv')) if r.get('gara') and str(r.get('gol_casa', '')).strip() != ''}
    tenuti = []
    for r in calendario:
        v = vecchi.get(r['gara'])
        if v and str(r.get('gol_casa', '')).strip() == '':
            r['gol_casa'], r['gol_ospite'] = v['gol_casa'], v['gol_ospite']
            if 'rigori' in r and not r.get('rigori'):   # coppa: anche i rigori scritti a mano
                r['rigori'] = v.get('rigori', '')
            tenuti.append(r)
    if tenuti:
        print(f"   -> risultati non ancora sul sito, tenuti quelli già salvati: {len(tenuti)}")
    return tenuti

def correggi_marcatori(calendario, tutti_marcatori):
    """3.11.2026 (richiesta del proprietario: Rapid–INSEMA C1 dell'1.11, marcatori mai pubblicati dalla federazione):
    i marcatori in correzioni_marcatori.csv (gara, giocatore, gol, squadra) prendono il posto di quelli del sito per
    quella partita finché il sito non ne ha almeno altrettanti con il nome. Senza minuto né risultato parziale."""
    corr = {}
    for r in leggi_csv('correzioni_marcatori.csv'):
        if not (r.get('gara') and r.get('giocatore')):
            continue
        # 8.11.2026 (richiesta del proprietario: Rapid–INSEMA C1, il sito dà l'8' a Stranieri e l'80' ad Alpen, erano
        # di Mariotti Paradisi e Begovic): una riga con il minuto cambia solo il marcatore di quel gol, sempre.
        if (r.get('minuto') or '').strip():
            mi = r['minuto'].strip().rstrip("'")
            trovati = [m for m in tutti_marcatori if m.get('gara') == r['gara'] and (m.get('minuto') or '').strip().rstrip("'") == mi]
            for m in trovati:
                if m.get('giocatore') != r['giocatore']:
                    print(f"   -> marcatore corretto a mano, gara {r['gara']} {mi}': {m.get('giocatore') or '?'} -> {r['giocatore']}")
                    m['giocatore'] = r['giocatore']
            if not trovati:
                print(f"   (correzione marcatore {r['gara']} {mi}': gol non trovato sul sito)")
            continue
        corr.setdefault(r['gara'], []).append(r)
    gare = {p.get('gara') for p in calendario}
    for gara, righe in corr.items():
        if gara not in gare:
            continue
        tot = sum(int(r.get('gol') or 1) for r in righe)
        dal_sito = [m for m in tutti_marcatori if m.get('gara') == gara]
        if sum(1 for m in dal_sito if (m.get('giocatore') or '').strip()) >= tot:
            print(f"   (marcatori {gara}: il sito li ha pubblicati, le righe in correzioni_marcatori.csv si possono togliere)")
            continue
        tutti_marcatori[:] = [m for m in tutti_marcatori if m.get('gara') != gara]
        for r in righe:
            for _ in range(int(r.get('gol') or 1)):
                tutti_marcatori.append({'gara': gara, 'minuto': '', 'squadra': r.get('squadra', ''), 'giocatore': r['giocatore'], 'rigore': '', 'risultato': ''})
        print(f"   -> marcatori scritti a mano per la gara {gara}: {tot} gol")


def correggi_risultati(calendario, classifica):
    """2.11.2026 (richiesta del proprietario: Rapid–INSEMA 8–0, la federazione ha scritto 8:2): i risultati in
    correzioni_risultati.csv valgono più di quelli del sito. Il calendario prende il risultato corretto e la classifica
    del sito si sistema (partite vinte/pari/perse, gol, differenza, punti). Togliere la riga quando il sito è giusto."""
    corr = {r['gara']: r for r in leggi_csv('correzioni_risultati.csv') if r.get('gara')}
    if not corr:
        return
    righe = {r[1]: r for r in (classifica or [])}
    def esito(f, c): return 3 if f > c else 4 if f == c else 5
    for p in calendario:
        c = corr.get(p.get('gara'))
        if not c:
            continue
        try:
            sc, so = int(p['gol_casa']), int(p['gol_ospite'])
        except (ValueError, KeyError, TypeError):
            sc = so = None
        nc, no = int(c['gol_casa']), int(c['gol_ospite'])
        if (sc, so) == (nc, no):
            print(f"   (correzione {p['gara']}: il sito ora dice già {nc}:{no}, la riga in correzioni_risultati.csv si può togliere)")
            continue
        p['gol_casa'], p['gol_ospite'] = str(nc), str(no)
        print(f"   -> risultato corretto a mano: {p['casa']} – {p['ospite']} {nc}:{no} (sito: {sc}:{so})")
        if sc is None:
            continue   # il sito non ha ancora il risultato: ci pensa tieni_risultati_manuali/aggiungi_alla_classifica
        for sq, (vf, vc, f, cc) in ((p['casa'], (sc, so, nc, no)), (p['ospite'], (so, sc, no, nc))):
            r = righe.get(sq)
            if not r:
                continue
            gf, gs = (int(x) for x in r[6].split(':'))
            gf, gs = gf - vf + f, gs - vc + cc
            r[6], r[7] = f"{gf}:{gs}", (f"{gf - gs:+d}" if gf != gs else '0')
            i_v, i_n = esito(vf, vc), esito(f, cc)
            if i_v != i_n:
                r[i_v] = str(int(r[i_v]) - 1); r[i_n] = str(int(r[i_n]) + 1)
                pt = {3: 3, 4: 1, 5: 0}
                r[8] = str(int(r[8]) - pt[i_v] + pt[i_n])
    if classifica:
        classifica.sort(key=lambda r: (-int(r[8]), -(int(r[6].split(':')[0]) - int(r[6].split(':')[1])), -int(r[6].split(':')[0])))
        for i, r in enumerate(classifica, 1):
            r[0] = f"{i}."

def aggiungi_alla_classifica(classifica, tenuti):
    """1.11.2026 (Rapid–INSEMA 8–0 scritto a mano, poi la classifica del sito senza quella partita lo cancellava dall'app):
    i risultati tenuti a mano si aggiungono alla classifica del sito (partite, V/N/P, gol, differenza, punti) e si riordina
    per punti, differenza reti, gol fatti. Quando il sito pubblica il risultato non serve più."""
    righe = {r[1]: r for r in classifica}
    for p in tenuti:
        try:
            gc, go = int(p['gol_casa']), int(p['gol_ospite'])
        except (ValueError, KeyError):
            continue
        for sq, f, c in ((p['casa'], gc, go), (p['ospite'], go, gc)):
            r = righe.get(sq)
            if not r:
                print(f"   (classifica: squadra {sq} non trovata, risultato a mano non aggiunto)")
                continue
            gf, gs = (int(x) for x in r[6].split(':'))
            r[2] = str(int(r[2]) + 1)
            i = 3 if f > c else 4 if f == c else 5
            r[i] = str(int(r[i]) + 1)
            gf, gs = gf + f, gs + c
            r[6], r[7] = f"{gf}:{gs}", (f"{gf - gs:+d}" if gf != gs else '0')
            r[8] = str(int(r[8]) + (3 if f > c else 1 if f == c else 0))
    classifica.sort(key=lambda r: (-int(r[8]), -(int(r[6].split(':')[0]) - int(r[6].split(':')[1])), -int(r[6].split(':')[0])))
    for i, r in enumerate(classifica, 1):
        r[0] = f"{i}."
    print(f"   -> classifica ricalcolata con {len(tenuti)} risultati scritti a mano")

def per_gara(righe):
    d = {}
    for r in righe:
        d.setdefault(r['gara'], []).append(r)
    return d

def controlla_classifica(classifica):
    """La classifica deve tornare: partite = vinte + pari + perse, punti al massimo 3 per vittoria + 1 per pari
    (meno solo con penalità), gol fatti = gol subiti in tutto. Se il sito cambia impaginazione i conti non tornano."""
    problemi = []
    gf_tot = gs_tot = 0
    for pos, squadra, pg, v, n, p, gol, dr, punti in (r[:9] for r in classifica):
        try:
            pg, v, n, p, punti = int(pg), int(v), int(n), int(p), int(punti)
            gf, gs = (int(x) for x in gol.split(':'))
        except ValueError:
            problemi.append(f"classifica: numeri non validi per {squadra}")
            continue
        gf_tot += gf; gs_tot += gs
        if pg != v + n + p:
            problemi.append(f"classifica: {squadra} ha {pg} partite ma {v}+{n}+{p} risultati")
        if punti > 3 * v + n:
            problemi.append(f"classifica: {squadra} ha {punti} punti, troppi per {v} vittorie e {n} pareggi")
    if gf_tot != gs_tot:
        problemi.append(f"classifica: gol fatti {gf_tot} diversi dai gol subiti {gs_tot}")
    return problemi

def trova_gare_senza_codice(page, calendario, partite):
    """Una partita del calendario senza collegamento alla sua pagina (es. rinviata) non ha il codice.
    I codici delle gare del girone sono di fila: si prova il codice che manca e, se la pagina ha le stesse
    due squadre, la partita lo prende (e da lì marcatori e formazioni si scaricano come le altre)."""
    oggi = time.strftime("%Y-%m-%d")
    senza = [r for r in calendario if not r['gara']]
    if not senza or not partite:
        return
    numeri = sorted(int(g) for g in partite)
    mancanti = [str(x) for x in range(numeri[0], numeri[-1] + 1) if str(x) not in partite][:3]
    for r in senza:
        nome = f"{r['casa']} - {r['ospite']} del {r['data'] or '?'}"
        if r.get('data', '') > oggi:
            continue
        for c in mancanti:
            url = url_gara(c)
            squadre = [t.get_text(strip=True) for t in BeautifulSoup(scarica_html_con_playwright(page, url), 'html.parser').select('.eventsTeamName')]
            if r['casa'] in squadre and r['ospite'] in squadre:
                r['gara'] = c
                partite.append(c)
                mancanti.remove(c)
                print(f"   -> trovata la pagina della partita {nome} (gara {c})")
                break
        else:
            print(f"   AVVISO: la partita {nome} non ha una pagina sul sito (forse rinviata): niente marcatori né formazioni")

def girone_finito_salvato():
    """Vero se il girone salvato della categoria è finito (tutte le partite con il risultato o già passate)
    e c'è una classifica salvata da tenere."""
    if len(leggi_csv(file_cat('classifica_squadre.csv'))) < 2:
        return False
    oggi = time.strftime("%Y-%m-%d")
    cal = leggi_csv(file_cat('partite.csv'))
    return bool(cal) and not any(not str(r.get('gol_casa', '')).strip() and r.get('data', '') >= oggi for r in cal)

def controlla_dati(classifica, calendario, formazioni):
    """Restituisce l'elenco dei problemi; vuoto se i dati nuovi sono completi.
    I dati nuovi non devono essere vuoti né avere meno partite di quelli già salvati
    (durante la stagione le partite giocate possono solo aumentare)."""
    problemi = []
    if CAT.get('coppa'):
        pass   # la coppa non ha classifica
    elif len(classifica) < 2:
        # 3.12.2026: a girone finito la federazione toglie la classifica dal sito (YL B dal 2.12, YL C dal 3.12):
        # se il girone salvato è finito (niente partite da giocare) e la classifica salvata c'è, si tiene quella
        if girone_finito_salvato():
            print("   -> classifica non più pubblicata dal sito (girone finito): tengo quella salvata")
        else:
            problemi.append(f"classifica vuota ({len(classifica)} squadre)")
    else:
        problemi += controlla_classifica(classifica)
    if not calendario:
        problemi.append("calendario vuoto")
    gare_nuove = {r['gara'] for r in formazioni}
    gare_vecchie = {r['gara'] for r in leggi_csv(file_cat('formazioni.csv'))}
    vecchio_cal = leggi_csv(file_cat('partite.csv'))
    # 23.11.2026: girone nuovo (primavera) = nessuna partita in comune con i file salvati: niente confronti con il girone vecchio
    if girone_cambiato(vecchio_cal, calendario):
        print("   -> girone nuovo: i dati non si confrontano con quelli del girone di prima")
        return problemi
    # senza partite giocate (coppa all'inizio, girone di primavera non ancora cominciato) non ci sono formazioni
    if not gare_nuove and any(str(r.get('gol_casa', '')).strip() for r in calendario):
        problemi.append("nessuna formazione scaricata")
    elif len(gare_nuove) < len(gare_vecchie):
        problemi.append(f"formazioni di {len(gare_nuove)} partite, prima erano {len(gare_vecchie)}")
    giocate = lambda righe: sum(1 for r in righe if str(r.get('gol_casa', '')).strip() != '')
    if calendario and giocate(calendario) < giocate(vecchio_cal):
        problemi.append(f"risultati di {giocate(calendario)} partite, prima erano {giocate(vecchio_cal)}")
    return problemi

def trova_gruppo(page):
    """Categoria senza girone (sg) e lega (ls) nel link: si apre la pagina della squadra («Risultati + classifiche»)
    e si prendono dai suoi link (es. «Calendario»), scegliendo la coppia che compare più spesso."""
    print("Cerco girone e lega nella pagina della squadra...")
    html = scarica_html_con_playwright(page, f"{url_base()}&t={CAT['t']}&a=trr", file_cat("debug_gruppo.html"))
    coppie = {}
    for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
        sg, ls = re.search(r'[?&]sg=(\d+)', a['href']), re.search(r'[?&]ls=(\d+)', a['href'])
        if sg and ls:
            k = (sg.group(1), ls.group(1))
            coppie[k] = coppie.get(k, 0) + 1
    if not coppie:
        print(f"   ATTENZIONE: nessun link con il girone nella pagina (file in debug/{file_cat('debug_gruppo.html')})")
        return False
    CAT['sg'], CAT['ls'] = max(coppie, key=coppie.get)
    print(f"   -> girone sg {CAT['sg']}, lega ls {CAT['ls']} (da scrivere in CATEGORIE)" + (f"; altre coppie: {sorted(coppie)}" if len(coppie) > 1 else ""))
    return True

def girone_cambiato(vecchio_cal, calendario):
    """Vero se il calendario nuovo non ha nessuna partita in comune con quello salvato (girone nuovo, es. la primavera)."""
    vecchie = {r.get('gara') for r in vecchio_cal if r.get('gara')}
    nuove = {r.get('gara') for r in calendario if r.get('gara')}
    if not (vecchie and nuove and not vecchie & nuove):
        return False
    # sicurezza: tutte le partite nuove dopo l'ultima di prima (una pagina sbagliata del sito non passa per un girone nuovo)
    ultima = max((r.get('data', '') for r in vecchio_cal), default='')
    return all(r.get('data', '') > ultima for r in calendario if r.get('data'))

GIRONI_NUOVI = []   # testi per la nota del giro e per il controllo dei dati (M11 Monitor)
def controlla_gironi(page, oggi=None):
    """23.11.2026 (richiesta del proprietario): ogni mattina (dal 5.12.2026; prima solo il lunedì), nel giro del mattino, per le categorie di campionato dei ragazzi
    (C, B, C1) si apre la pagina «Risultati + classifiche» della squadra e si guardano i gironi dei suoi link. Se c'è un girone
    diverso da quello in uso, con un calendario di partite tutte dopo l'ultima del girone salvato, si passa a quello:
    numeri in gironi.json, e lo scaricamento della categoria che segue prende già il calendario nuovo. Le partite del girone
    vecchio sono già nello storico (archivia_stagione, prima di questo controllo)."""
    global CAT
    oggi = oggi or time.strftime("%Y-%m-%d")
    try:
        salvati = json.load(open(GIRONI_FILE, encoding='utf-8')) if os.path.exists(GIRONI_FILE) else {}
    except Exception:
        salvati = {}
    prima_cat = CAT
    for cat in CATEGORIE:
        if cat.get('coppa') or cat.get('senior') or not cat.get('sg'):
            continue
        vecchio = leggi_csv(cat['prefisso'] + 'partite.csv')
        ultima = max((r.get('data', '') for r in vecchio), default='')
        # solo quando il girone in uso è finito (tutte giocate o la più recente già passata da una settimana)
        da_giocare = [r for r in vecchio if not str(r.get('gol_casa', '')).strip() and r.get('data', '') >= oggi]
        if not ultima or da_giocare:
            continue
        # il girone vecchio deve avere la sua voce in ARCHIVIO (finita e con le sue date): così le partite restano nello storico
        if not any(x['prefisso'] == cat['prefisso'] and x['dal'] <= ultima <= x['al'] and x['fine'] < oggi for x in ARCHIVIO):
            print(f"   {cat['nome']}: nessuna voce in ARCHIVIO per il girone che finisce il {ultima}: niente cambio automatico")
            continue
        CAT = cat
        try:
            pausa(PAUSA_LETTURA, "girone di primavera")
            html = scarica_html_con_playwright(page, f"{url_base()}&t={cat['t']}&a=trr", file_cat("debug_gironi.html"))
            coppie = {}
            for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
                sg, ls = re.search(r'[?&]sg=(\d+)', a['href']), re.search(r'[?&]ls=(\d+)', a['href'])
                if sg and ls and (sg.group(1), ls.group(1)) != (cat['sg'], cat['ls']):
                    coppie[(sg.group(1), ls.group(1))] = coppie.get((sg.group(1), ls.group(1)), 0) + 1
            migliore = None
            for (sg, ls), _ in sorted(coppie.items(), key=lambda x: -x[1])[:3]:
                pausa(PAUSA_LETTURA, "calendario del girone nuovo")
                cal = estrai_calendario(scarica_html_con_playwright(page, f"{url_base()}&t={cat['t']}&sg={sg}&ls={ls}&a=sp", file_cat(f"debug_girone_{sg}.html")))
                date = [r.get('data', '') for r in cal if r.get('data')]
                print(f"   {cat['nome']}: girone sg {sg} ls {ls}: {len(cal)} partite" + (f" dal {min(date)}" if date else ""))
                if len(cal) >= 3 and date and min(date) > ultima and (not migliore or len(cal) > migliore[2]):
                    squadre = {r['casa'] for r in cal} | {r['ospite'] for r in cal}
                    migliore = (sg, ls, len(cal), len(squadre), min(date))
            if migliore:
                sg, ls, n, nsq, dal = migliore
                prima_sg = cat['sg']
                print(f"   -> NUOVO GIRONE {cat['nome']}: sg {sg}, ls {ls} ({nsq} squadre, {n} partite dal {dal})")
                cat['sg'], cat['ls'], cat['girone_auto'] = sg, ls, True
                salvati[cat['prefisso']] = {'sg': sg, 'ls': ls, 'dal': oggi}
                with open(GIRONI_FILE, 'w', encoding='utf-8') as f:
                    json.dump(salvati, f, ensure_ascii=False, indent=1)
                d = dal.split('-')
                GIRONI_NUOVI.append({'cat': cat['nome'], 'testo': f"nuovo girone: {nsq} squadre, {n} partite, dal {d[2]}.{d[1]}.{d[0]}",
                                     'dettagli': [f"girone sg {sg}, lega ls {ls} (prima sg {prima_sg})",
                                                  "Da fare a mano: titolo «primavera» nell'app, pronostici del girone, avviso «Inizia la primavera», loghi nuovi"]})
            elif coppie:
                print(f"   {cat['nome']}: altri gironi nei link {sorted(coppie)}, nessuno con un calendario nuovo")
        except Exception as e:
            print(f"   ATTENZIONE: controllo del girone di {cat['nome']} non riuscito: {e}")
    CAT = prima_cat
    return GIRONI_NUOVI

# Storico dei tempi dei risultati (27.10.2026, richiesta del proprietario): per ogni partita, quando lo script ha trovato
# il risultato per la prima volta rispetto al calcio d'inizio, e quando era l'ultimo controllo ancora senza risultato.
# Così si vede in media quanto tarda la federazione e si possono ottimizzare gli orari dei giri. File tempi_risultati.csv
# (caricato con gli altri CSV); i controlli vuoti della sera in debug/tentativi_sera.json (solo sul PC).
TEMPI = 'tempi_risultati.csv'
TENTATIVI = os.path.join("debug", "tentativi_sera.json")
CAMPI_TEMPI = ['categoria', 'gara', 'partita', 'inizio', 'trovato', 'minuti', 'ultimo_vuoto', 'minuti_vuoto', 'controlli_vuoti', 'giro']
def _minuti(da, a):
    try:
        return str(round((time.mktime(time.strptime(a, "%Y-%m-%d %H:%M")) - time.mktime(time.strptime(da, "%Y-%m-%d %H:%M"))) / 60))
    except ValueError:
        return ''
def registra_tempi(calendario):
    try:
        import json
        prima = {r['gara'] for r in leggi_csv(file_cat('partite.csv')) if r.get('gara') and str(r.get('gol_casa', '')).strip() != ''}
        gia = {(r['categoria'], r['gara']) for r in leggi_csv(TEMPI)}
        try:
            with open(TENTATIVI, encoding='utf-8') as f:
                tent = json.load(f)
        except (OSError, ValueError):
            tent = {}
        ora = time.strftime("%Y-%m-%d %H:%M")
        cat = CAT['prefisso'] or 'c_'
        nuove = []
        for r in calendario:
            g = r.get('gara')
            if not g or not r.get('data') or not r.get('ora'):
                continue
            chiave = cat + g
            ha = str(r.get('gol_casa', '')).strip() != ''
            if not ha:
                if SOLO is not None and g in SOLO:   # controllo della sera ancora senza risultato
                    t = tent.get(chiave, [0, ''])
                    tent[chiave] = [t[0] + 1, ora]
                continue
            if g in prima or (cat, g) in gia:
                continue
            inizio = f"{r['data']} {r['ora']}"
            t = tent.pop(chiave, [0, ''])
            nuove.append({'categoria': cat, 'gara': g, 'partita': f"{r['casa']} - {r['ospite']}", 'inizio': inizio,
                          'trovato': ora, 'minuti': _minuti(inizio, ora), 'ultimo_vuoto': t[1],
                          'minuti_vuoto': _minuti(inizio, t[1]) if t[1] else '', 'controlli_vuoti': t[0],
                          'giro': 'sera' if SOLO is not None else ('mattina' if '--tutte' in sys.argv else 'altro')})
        os.makedirs("debug", exist_ok=True)
        with open(TENTATIVI, 'w', encoding='utf-8') as f:
            json.dump(tent, f)
        if nuove:
            esiste = os.path.exists(TEMPI)
            with open(TEMPI, 'a', newline='', encoding='utf-8') as f:
                w = csv.DictWriter(f, fieldnames=CAMPI_TEMPI)
                if not esiste:
                    w.writeheader()
                w.writerows(nuove)
            for n in nuove:
                print(f"   -> risultato di {n['partita']} trovato {n['minuti']} minuti dopo l'inizio ({n['giro']})")
    except Exception as e:   # lo storico non deve mai fermare lo scaricamento
        print(f"   (storico dei tempi non aggiornato: {e})")

# 31.10.2026 (richiesta del proprietario: capire quanto dopo la fine arrivano i marcatori, per regolare i giri):
# una riga in tempi_marcatori.csv per ogni partita la prima volta che i marcatori sono completi (righe = gol del risultato).
# «ultimo_incompleto» = ultimo controllo con i marcatori ancora mancanti: il momento vero sta tra quello e «trovato».
TEMPI_MARC = 'tempi_marcatori.csv'
TENTATIVI_MARC = os.path.join("debug", "tentativi_marcatori.json")
CAMPI_TEMPI_MARC = ['categoria', 'gara', 'partita', 'inizio', 'risultato_trovato', 'trovato', 'minuti', 'minuti_dal_risultato',
                    'ultimo_incompleto', 'minuti_incompleto', 'controlli_incompleti', 'giro']
def registra_tempi_marcatori(calendario, tutti_marcatori):
    try:
        import json
        cat = CAT['prefisso'] or 'c_'
        prima = {}
        for m in leggi_csv(file_cat('marcatori.csv')):
            prima[m.get('gara')] = prima.get(m.get('gara'), 0) + 1
        ora_m = {}
        for m in tutti_marcatori:
            ora_m[m.get('gara')] = ora_m.get(m.get('gara'), 0) + 1
        gia = {(r['categoria'], r['gara']) for r in leggi_csv(TEMPI_MARC)}
        ris = {(r['categoria'], r['gara']): r.get('trovato', '') for r in leggi_csv(TEMPI)}
        try:
            with open(TENTATIVI_MARC, encoding='utf-8') as f:
                tent = json.load(f)
        except (OSError, ValueError):
            tent = {}
        ora = time.strftime("%Y-%m-%d %H:%M")
        tre_giorni = time.strftime("%Y-%m-%d", time.localtime(time.time() - 3 * 86400))
        nuove = []
        for r in calendario:
            g = r.get('gara')
            try:
                gol = int(str(r.get('gol_casa', '')).strip()) + int(str(r.get('gol_ospite', '')).strip())
            except ValueError:
                continue
            if not g or gol == 0 or r.get('data', '') < tre_giorni or (cat, g) in gia or prima.get(g, 0) >= gol:
                continue
            if SOLO is not None and g not in SOLO:   # sera: conta solo le partite riguardate in questo giro
                continue
            chiave = cat + g
            if ora_m.get(g, 0) < gol:   # ancora incompleti
                t = tent.get(chiave, [0, ''])
                tent[chiave] = [t[0] + 1, ora]
                continue
            inizio = f"{r['data']} {r['ora']}"
            t = tent.pop(chiave, [0, ''])
            rt = ris.get((cat, g), '')
            nuove.append({'categoria': cat, 'gara': g, 'partita': f"{r['casa']} - {r['ospite']}", 'inizio': inizio,
                          'risultato_trovato': rt, 'trovato': ora, 'minuti': _minuti(inizio, ora),
                          'minuti_dal_risultato': _minuti(rt, ora) if rt else '', 'ultimo_incompleto': t[1],
                          'minuti_incompleto': _minuti(inizio, t[1]) if t[1] else '', 'controlli_incompleti': t[0],
                          'giro': 'sera' if SOLO is not None else ('mattina' if '--tutte' in sys.argv else 'altro')})
        os.makedirs("debug", exist_ok=True)
        with open(TENTATIVI_MARC, 'w', encoding='utf-8') as f:
            json.dump(tent, f)
        if nuove:
            esiste = os.path.exists(TEMPI_MARC)
            with open(TEMPI_MARC, 'a', newline='', encoding='utf-8') as f:
                w = csv.DictWriter(f, fieldnames=CAMPI_TEMPI_MARC)
                if not esiste:
                    w.writeheader()
                w.writerows(nuove)
            for n in nuove:
                print(f"   -> marcatori di {n['partita']} completi {n['minuti']} minuti dopo l'inizio ({n['giro']})")
    except Exception as e:   # lo storico non deve mai fermare lo scaricamento
        print(f"   (storico dei marcatori non aggiornato: {e})")

def scarica_categoria(page):
    """Scarica una categoria (CAT) e salva i suoi file; False se i dati non sono completi (non salva niente)."""
    if (CAT.get('senior') or CAT.get('gruppo_da_squadra')) and not CAT.get('sg') and not trova_gruppo(page):
        return False
    if CAT.get('coppa'):
        classifica = []
        print("Scarico le partite della coppa...")
        html_cal = scarica_html_con_playwright(page, CAT['url'], file_cat("debug_calendario.html"))
        calendario = estrai_calendario_coppa(html_cal)
        if not calendario:
            print("   ATTENZIONE: nessuna partita riconosciuta nella pagina della coppa (file in debug/ct_debug_calendario.html)")
    else:
        print("Scarico classifica squadre...")
        html_classifica = scarica_html_con_playwright(page, f"{url_base()}&t={CAT['t']}" + (f"&sg={CAT['sg']}&ls={CAT['ls']}" if CAT.get('senior') or CAT.get('gruppo_da_squadra') or CAT.get('girone_auto') else "") + "&a=trr", file_cat("debug_classifica.html"))
        classifica = estrai_classifica(html_classifica)
        # 24.11.2026 (Allievi B1, MG Denti della Vecchia): una squadra ritirata resta in classifica senza numeri; si toglie
        # (altrimenti il controllo della classifica blocca il salvataggio di tutta la categoria)
        ritirate = [r[1] for r in classifica if len(r) > 2 and not str(r[2]).strip().isdigit()]
        if ritirate:
            print(f"   AVVISO: squadre senza numeri in classifica (ritirate?), tolte: {', '.join(ritirate)}")
            classifica = [r for r in classifica if r[1] not in ritirate]
        # 24.11.2026: nome del girone come lo scrive il sito (es. «Allievi B … Gruppo 2»), per la nota della prova del NAS
        tg = re.search(r'(Allievi[^<>\n]{0,70}|Junioren[^<>\n]{0,70})', BeautifulSoup(html_classifica, 'html.parser').get_text('\n'))
        if tg:
            TITOLI_GIRONE[CAT['nome']] = re.sub(r'\s+', ' ', tg.group(1)).strip()[:70]
        print(f"   -> {len(classifica)} squadre in classifica")

        print("Scarico calendario...")
        html_cal = scarica_html_con_playwright(page, f"{url_base()}&t={CAT['t']}&sg={CAT['sg']}&ls={CAT['ls']}&a=sp", file_cat("debug_calendario.html"))
        calendario = estrai_calendario(html_cal)
    ripara_partite_del_giorno(calendario)
    tenuti = tieni_risultati_manuali(calendario)
    if tenuti and classifica:
        aggiungi_alla_classifica(classifica, tenuti)
    correggi_risultati(calendario, classifica)
    print(f"   -> {len(calendario)} partite in calendario")
    soup_cal = BeautifulSoup(html_cal, 'html.parser')
    partite = set()
    for a in soup_cal.find_all('a', href=True):
        m = re.search(r'tg=(\d+)', a['href'])
        if m: partite.add(m.group(1))
    if CAT.get('coppa'):   # nella pagina della coppa possono esserci altri link: solo le partite riconosciute
        partite = {r['gara'] for r in calendario if r['gara']}
    partite = sorted(partite)
    print(f"Trovate {len(partite)} partite")
    # partite senza pagina: si cercano solo il lunedì (o con --tutto), non ogni mattina e mai la sera
    if not CAT.get('coppa') and SOLO is None and (time.localtime().tm_wday == 0 or '--tutto' in sys.argv):
        trova_gare_senza_codice(page, calendario, partite)
    # le partite future senza risultato hanno la pagina vuota: si saltano (meno tempo e meno visite al sito)
    oggi = time.strftime("%Y-%m-%d")
    future = {r['gara'] for r in calendario if r['gara'] and str(r.get('gol_casa', '')).strip() == '' and r.get('data', '') > oggi}
    if future:
        partite = [g for g in partite if g not in future]
        print(f"   -> {len(future)} ancora da giocare saltate, ne scarico {len(partite)}")
    # del turno successivo (prossimi 7 giorni) si legge solo il campo: poche visite in più, per l'app («dove si gioca»)
    fra7 = time.strftime("%Y-%m-%d", time.localtime(time.time() + 7 * 86400))
    prossime = sorted(r['gara'] for r in calendario if r['gara'] in future and r.get('data', '') <= fra7)
    # campi già salvati la volta prima (colonna «campo» di partite.csv): restano se la pagina non si rivisita
    campi = {r['gara']: r.get('campo', '') for r in leggi_csv(file_cat('partite.csv')) if r.get('gara') and r.get('campo')}
    # «rinviata» letta nella pagina della partita: si tiene finché data e ora restano quelle di prima
    # (con la data nuova la partita torna normale); quella del calendario si rilegge a ogni giro
    stati = {r['gara']: (r.get('data', ''), r.get('ora', '')) for r in leggi_csv(file_cat('partite.csv')) if r.get('gara') and r.get('stato') == 'rinviata'}

    giocate = {r['gara'] for r in calendario if r['gara'] and str(r.get('gol_casa', '')).strip() != ''}
    vecchie = {nome: per_gara(leggi_csv(file_cat(nome + '.csv'))) for nome in ('marcatori', 'cartellini', 'formazioni')}
    tenute = []
    tutti_marcatori = []
    tutti_cartellini = []
    tutte_formazioni = []

    # A passi: una partita giocata più di 10 giorni fa, con formazioni salvate e tanti gol salvati quanti dice
    # il risultato, non cambia più: si tengono i dati già salvati e non si visita (meno visite = meno blocchi).
    # Con «python scarica_campionato.py --tutto» si riscarica tutto.
    dati_cal = {r['gara']: r for r in calendario if r['gara']}
    # giro di ogni mattina («--tutte»): le partite si rivedono solo nei 2 giorni dopo (i marcatori arrivano la mattina dopo)
    limite = time.strftime("%Y-%m-%d", time.localtime(time.time() - (2 if '--tutte' in sys.argv else 10) * 86400))
    settimana = time.strftime("%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    due_settimane = time.strftime("%Y-%m-%d", time.localtime(time.time() - 14 * 86400))
    lunedi = time.localtime().tm_wday == 0
    def completa(g):
        r = dati_cal.get(g)
        if not r or g not in giocate or g not in vecchie['formazioni'] or r.get('data', '') >= limite:
            return False
        try:
            gol = int(r['gol_casa']) + int(r['gol_ospite'])
        except ValueError:
            return False
        # 6.11.2026: i marcatori scritti a mano (senza minuto, correzioni_marcatori.csv) non bastano: la partita si
        # riapre lo stesso, così quando la federazione pubblica i marcatori arrivano anche i minuti
        if len([m for m in vecchie['marcatori'].get(g, []) if (m.get('minuto') or '').strip()]) == gol:
            return True
        # il conto dei gol non torna (la federazione non ha pubblicato tutta la cronaca): dopo 7 giorni si smette di
        # riaprirla ogni mattina e si tengono i dati salvati; un ultimo tentativo il lunedì (27.10.2026)
        # (un solo lunedì: dopo 14 giorni non si riapre più)
        return r.get('data', '') < settimana and not (lunedi and r.get('data', '') >= due_settimane)
    gia = [] if '--tutto' in sys.argv else [g for g in partite if completa(g)]
    if SOLO is not None:
        # sera: si visitano solo le partite appena finite che hanno già il risultato sul sito; le altre
        # restano con i dati salvati (anche le giocate mai visitate: le prende il giro della mattina)
        da_visitare = [g for g in partite if g in SOLO and (g in giocate or g in SOLO_FORM)]
        gia = [g for g in partite if g not in da_visitare and g in vecchie['formazioni']]
        partite = da_visitare
        prossime = []
        solo_f = [g for g in da_visitare if g not in giocate]
        print(f"   -> partite appena finite con il risultato sul sito: {len(da_visitare) - len(solo_f)}"
              + (f", partite in corso solo per le formazioni: {len(solo_f)}" if solo_f else ""))
    for g in gia:
        tutti_marcatori.extend(vecchie['marcatori'].get(g, []))
        tutti_cartellini.extend(vecchie['cartellini'].get(g, []))
        tutte_formazioni.extend(vecchie['formazioni'][g])
    if gia and SOLO is None:
        partite = [g for g in partite if g not in gia]
        print(f"   -> {len(gia)} partite già complete tenute dai dati salvati, ne scarico {len(partite)}")
    if prossime:
        print(f"   -> più {len(prossime)} del turno successivo, solo per il campo")
        partite = partite + prossime

    for i, gara in enumerate(partite, 1):
        url = url_gara(gara)
        print(f"[{i}/{len(partite)}] Scarico gara {gara}...")
        r = dati_cal.get(gara, {})
        senza_liv = lambda n: re.sub(r'\s*\((All\.|YL )[^)]*\)', '', n or '?')   # coppa: «(All.C L2)», «(YL C)» via
        DETT['partita'] = f"{senza_liv(r.get('casa'))} – {senza_liv(r.get('ospite'))} ({data_breve(r.get('data', ''))})" if r else f"gara {gara}"
        if gara in prossime:
            DETT['partita'] += " · solo il campo"
        avanza(f"partita {i} di {len(partite)}", i, len(partite))
        marcatori, cartellini, formazioni = [], [], []
        if gara in prossime:
            try:
                html_p = scarica_html_con_playwright(page, url)
                campo = estrai_campo(html_p)
                if stato_pagina(html_p):
                    stati[gara] = 'rinviata'
                    print("   -> la pagina dice: rinviata")
            except Exception as e:
                campo = ""
                print(f"   ERRORE: {e}")
            if campo:
                campi[gara] = campo
            print(f"   -> campo: {campo or 'non indicato dal sito'}")
            if i < len(partite):
                pausa(PAUSA_PARTITE, "pausa tra due partite")
            continue
        # una partita giocata che arriva vuota (es. pagina «Just a moment» del sito) si riprova una volta
        for tentativo in (1, 2):
            try:
                html = scarica_html_con_playwright(page, url)
                marcatori, cartellini, formazioni = estrai_dettagli_partita(html, gara)
                if estrai_campo(html):
                    campi[gara] = estrai_campo(html)
                if stato_pagina(html):
                    stati[gara] = 'rinviata'
            except Exception as e:
                print(f"   ERRORE: {e}")
            if formazioni or gara not in giocate or tentativo == 2:
                break
            print("   -> pagina vuota, riprovo più tardi...")
            pausa((45, 70), "pagina vuota, riprovo")
        if gara in SOLO_FORM and gara not in giocate:   # partita non ancora finita: solo le formazioni
            marcatori, cartellini = [], []
            if not formazioni and gara in vecchie['formazioni']:
                formazioni = vecchie['formazioni'][gara]
        if not formazioni and gara in giocate and gara in vecchie['formazioni']:
            # ancora vuota: per questa partita si tengono i dati della volta prima, le altre si aggiornano
            marcatori, cartellini, formazioni = vecchie['marcatori'].get(gara, []), vecchie['cartellini'].get(gara, []), vecchie['formazioni'][gara]
            tenute.append(gara)
            print("   -> ancora vuota: tengo i dati salvati la volta prima")
        tutti_marcatori.extend(marcatori)
        tutti_cartellini.extend(cartellini)
        tutte_formazioni.extend(formazioni)
        print(f"   -> {len(marcatori)} gol, {len(cartellini)} cartellini, {len(formazioni)} giocatori")
        DETT['prima'] = f"{DETT['partita']}: {len(marcatori)} gol, {len(cartellini)} cartellini, {len(formazioni)} giocatori"
        try:   # marcatori che non tornano con il risultato del calendario (solo un avviso nel monitor)
            rr = dati_cal.get(gara, {})
            tot = int(rr['gol_casa']) + int(rr['gol_ospite'])
            if len(marcatori) < tot and gara not in tenute and len(DETT['avvisi']) < 12:
                DETT['avvisi'].append(f"{DETT['partita']}: {len(marcatori)} marcatori su {tot} gol")
        except (KeyError, ValueError, TypeError):
            pass
        # il calendario non ha ancora il risultato ma la pagina della partita sì (27.10.2026, FC Locarno–INSEMA della B):
        # si prende dall'ultimo gol della cronaca («3:1»); uno 0:0 non ha gol e resta in attesa del calendario
        if gara not in giocate and gara in dati_cal and tenute[-1:] != [gara] and gara not in SOLO_FORM:
            punteggi = [m['risultato'] for m in marcatori if re.fullmatch(r'\d+:\d+', m.get('risultato', ''))]
            if punteggi:
                gc, go = max(punteggi, key=lambda x: sum(map(int, x.split(':')))).split(':')
                dati_cal[gara]['gol_casa'], dati_cal[gara]['gol_ospite'] = gc, go
                giocate.add(gara)
                print(f"   -> risultato {gc}:{go} preso dalla cronaca della partita (nel calendario non c'è ancora)")

        if i == len(partite):
            break
        # Ogni 5 partite una pausa lunga con passaggio dalla pagina iniziale, altrimenti una pausa normale
        if i % OGNI == 0:
            pausa(PAUSA_LUNGA, "pausa lunga per non dare nell'occhio")
            try:
                page.goto(URL_HOME, wait_until="domcontentloaded", timeout=60000)
                pausa(PAUSA_LETTURA)
            except Exception as e:
                print(f"   (pagina iniziale non raggiunta: {e}; proseguo)")
        else:
            pausa(PAUSA_PARTITE, "pausa tra due partite")

    # stesso ordine di sempre (per codice gara), così su GitHub si vedono solo i cambiamenti veri
    for lista in (tutti_marcatori, tutti_cartellini, tutte_formazioni):
        lista.sort(key=lambda r: r['gara'])
    if tenute:
        print(f"\nATTENZIONE: {len(tenute)} partite non scaricate, tenuti i dati di prima: {', '.join(tenute)}")

    # Controllo prima di salvare: se il sito ha bloccato lo scaricamento (dati vuoti o incompleti)
    # non si tocca nessun file, così su GitHub restano i dati della settimana prima
    # 18.12.2026 (richiesta del proprietario): girone nuovo non ancora cominciato e classifica non pubblicata dal sito:
    # classifica a zero con le squadre del calendario (prima restava quella del girone finito, con squadre e posti di prima)
    if not CAT.get('coppa') and len(classifica) < 2 and calendario and not any(str(r.get('gol_casa', '')).strip() for r in calendario):
        squadre = sorted({r['casa'] for r in calendario if r.get('casa')} | {r['ospite'] for r in calendario if r.get('ospite')}, key=str.lower)
        if len(squadre) >= 2:
            classifica = [[f"{i + 1}.", s, 0, 0, 0, 0, '0:0', '0', 0, ''] for i, s in enumerate(squadre)]
            print(f"   -> girone non ancora cominciato: classifica a zero con le {len(squadre)} squadre del calendario")
    problemi = controlla_dati(classifica, calendario, tutte_formazioni)
    if problemi:
        print("\nATTENZIONE: dati incompleti, NON salvo niente (restano quelli di prima):")
        for x in problemi:
            print("   ATTENZIONE - " + x)   # 24.11.2026: con «ATTENZIONE» il motivo arriva anche nel M11 Monitor
        PROBLEMI_CAT[CAT['nome']] = problemi
        print("Probabilmente il sito FTC ha bloccato lo scaricamento. Riprova tra qualche minuto.")
        return False

    correggi_marcatori(calendario, tutti_marcatori)
    registra_tempi(calendario)
    registra_tempi_marcatori(calendario, tutti_marcatori)

    # Salvataggio CSV
    if not CAT.get('coppa') and len(classifica) >= 2:   # 3.12.2026: classifica tolta dal sito a girone finito = resta quella salvata
        with open(file_cat('classifica_squadre.csv'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['Pos', 'Squadra', 'PG', 'V', 'N', 'P', 'Gol', 'DR', 'Punti', 'PP'])
            writer.writerows(classifica)

    with open(file_cat('partite.csv'), 'w', newline='', encoding='utf-8') as f:
        for r in calendario:
            r['campo'] = campi.get(r['gara'], '')
            st = stati.get(r['gara'])
            if not r.get('stato') and (st == 'rinviata' or st == (r.get('data', ''), r.get('ora', ''))) and not r.get('gol_casa'):
                r['stato'] = 'rinviata'
            if r.get('gol_casa') and r.get('stato') == 'rinviata':
                r['stato'] = ''   # giocata: non è più rinviata
            r['stato'] = r.get('stato', '')
        for st in sorted({r['stato'] for r in calendario if r.get('stato')}):
            print(f"   -> {st}: " + ', '.join(f"{r['casa']} – {r['ospite']} ({r['gara']})" for r in calendario if r.get('stato') == st))
        writer = csv.DictWriter(f, fieldnames=['gara', 'data', 'ora', 'casa', 'ospite', 'gol_casa', 'gol_ospite', 'campo'] + (['turno', 'rigori'] if CAT.get('coppa') else []) + ['stato'], extrasaction='ignore')
        writer.writeheader(); writer.writerows(calendario)

    with open(file_cat('marcatori.csv'), 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['gara', 'minuto', 'squadra', 'giocatore', 'rigore', 'risultato'])
        writer.writeheader(); writer.writerows(tutti_marcatori)

    with open(file_cat('cartellini.csv'), 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['gara', 'minuto', 'giocatore', 'squadra', 'tipo'])
        writer.writeheader(); writer.writerows(tutti_cartellini)

    with open(file_cat('formazioni.csv'), 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['gara', 'numero', 'nome', 'ruolo', 'stato'])
        writer.writeheader(); writer.writerows(tutte_formazioni)

    print(f"\nFatto! Salvati {len(classifica)} squadre, {len(calendario)} partite, {len(tutti_marcatori)} gol, {len(tutti_cartellini)} cartellini, {len(tutte_formazioni)} giocatori.")
    return True

# --- 4. GIRO DELLA SERA: solo le partite appena finite ---
# Ogni 10 minuti (attività «MyEleven - Risultati», pianifica_tutto.bat). Una partita è «appena finita» da 1 ora e 45 minuti
# dopo il calcio d'inizio (90 minuti più l'intervallo) fino a 4 ore dopo (supplementari e rigori della coppa, risultati
# inseriti tardi); scelta del proprietario: primo controllo al massimo 30 minuti dopo la fine. Se non ce n'è nessuna
# senza risultato, lo script si chiude subito senza aprire il sito. I marcatori mancanti li prende il giro della mattina.
FINESTRA = (105, 240)   # minuti dopo il calcio d'inizio
FINESTRA_TARDI = 12 * 60   # minuti: risultati in ritardo cercati ogni mezz'ora fino a qui
def appena_finite(cat, adesso=None):
    adesso = adesso or time.time()
    mezzora = time.localtime(adesso).tm_min % 30 < 10
    gare = set()
    for r in leggi_csv(cat['prefisso'] + 'partite.csv'):
        if not r.get('gara') or str(r.get('gol_casa', '')).strip() != '':
            continue
        try:
            inizio = time.mktime(time.strptime(f"{r['data']} {r['ora']}", "%Y-%m-%d %H:%M"))
        except (ValueError, KeyError):
            continue
        dopo = (adesso - inizio) / 60
        # 1.11.2026 (richiesta del proprietario, Rapid–INSEMA ancora senza risultato 3 ore dopo): oltre le 4 ore si continua
        # a cercare il risultato ogni mezz'ora (minuti 00–09 e 30–39) fino a 12 ore dopo l'inizio, invece di aspettare il mattino
        if FINESTRA[0] <= dopo <= FINESTRA[1] or (FINESTRA[1] < dopo <= FINESTRA_TARDI and mezzora):
            gare.add(r['gara'])
    return gare

# 31.10.2026 (richiesta del proprietario, Malcantone–Chiasso 13–2: risultato alle 16:17, marcatori pubblicati dopo):
# la sera si riguardano anche le partite con il risultato ma con meno marcatori dei gol, fino a 12 ore dopo il calcio
# d'inizio: a ogni giro (ogni 10 minuti) nelle prime 4 ore dopo la fine, poi ogni mezz'ora (minuti 00–09 e 30–39);
# prima aspettavano il giro del mattino dopo. Le partite che non avranno mai tutti i marcatori pesano poco sul sito.
FINESTRA_MARCATORI = 12 * 60
SUBITO_MARCATORI = FINESTRA[0] + 4 * 60   # minuti dall'inizio: fino a qui ogni 10 minuti
MARCATORI_LUNGA = 48 * 60   # minuti dall'inizio: marcatori ancora mancanti cercati una volta all'ora fino a qui
def marcatori_mancanti(cat, adesso=None):
    adesso = adesso or time.time()
    lt = time.localtime(adesso)
    mezzora = lt.tm_min % 30 < 10
    # 2.11.2026 (dall'analisi di tempi_marcatori.csv): a volte i marcatori arrivano il giorno dopo o due giorni dopo
    # (Bellinzona–Mendrisio del 31.10: lunedì mattina): da 12 a 48 ore dopo l'inizio si riguarda una volta all'ora, dalle 8 alle 22
    oraria = lt.tm_min < 10 and 8 <= lt.tm_hour < 22
    conta = {}
    for m in leggi_csv(cat['prefisso'] + 'marcatori.csv'):
        conta[m.get('gara')] = conta.get(m.get('gara'), 0) + 1
    gare = set()
    for r in leggi_csv(cat['prefisso'] + 'partite.csv'):
        try:
            gol = int(str(r.get('gol_casa', '')).strip()) + int(str(r.get('gol_ospite', '')).strip())
            inizio = time.mktime(time.strptime(f"{r['data']} {r['ora']}", "%Y-%m-%d %H:%M"))
        except (ValueError, KeyError):
            continue
        dopo = (adesso - inizio) / 60
        if not r.get('gara') or conta.get(r['gara'], 0) >= gol or not FINESTRA[0] <= dopo <= MARCATORI_LUNGA:
            continue
        if dopo <= SUBITO_MARCATORI or (dopo <= FINESTRA_MARCATORI and mezzora) or oraria:
            gare.add(r['gara'])
    return gare
# 11.11.2026 (richiesta del proprietario, Rapid–Bellinzona di coppa: sul sito le formazioni ci sono prima del risultato):
# da un'ora prima del calcio d'inizio fino alla fine (FINESTRA[0]) si apre la pagina della partita a ogni giro della sera
# per prendere solo le formazioni, finché non ci sono almeno 14 titolari (due squadre). Gol e cartellini di una partita
# in corso non si salvano (si prendono a partita finita): niente risultati parziali scambiati per il risultato finale.
FINESTRA_FORMAZIONI = (-60, FINESTRA[0])
SOLO_FORM = set()    # partite della sera visitate solo per le formazioni
def formazioni_attese(cat, adesso=None):
    adesso = adesso or time.time()
    tit = {}
    for f in leggi_csv(cat['prefisso'] + 'formazioni.csv'):
        if f.get('stato') == 'Titolare':
            tit[f.get('gara')] = tit.get(f.get('gara'), 0) + 1
    gare = set()
    for r in leggi_csv(cat['prefisso'] + 'partite.csv'):
        if not r.get('gara') or str(r.get('gol_casa', '')).strip() != '' or (r.get('stato') or '').strip() or tit.get(r['gara'], 0) >= 14:
            continue
        try:
            inizio = time.mktime(time.strptime(f"{r['data']} {r['ora']}", "%Y-%m-%d %H:%M"))
        except (ValueError, KeyError):
            continue
        if FINESTRA_FORMAZIONI[0] <= (adesso - inizio) / 60 < FINESTRA_FORMAZIONI[1]:
            gare.add(r['gara'])
    return gare
def da_guardare_sera(cat):
    f = formazioni_attese(cat)
    SOLO_FORM.update(f)
    return appena_finite(cat) | marcatori_mancanti(cat) | f

# Lucchetto: due scaricamenti insieme (es. mattina e sera, o il bat del lunedì) non devono pestarsi i piedi
LUCCHETTO = os.path.join("debug", "scaricamento_in_corso.txt")
def prendi_lucchetto(aspetta):
    os.makedirs("debug", exist_ok=True)
    fine = time.time() + (45 * 60 if aspetta else 0)
    while True:
        try:
            fd = os.open(LUCCHETTO, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, time.strftime("%Y-%m-%d %H:%M").encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LUCCHETTO) > 3 * 3600:   # rimasto da un giro interrotto
                    os.remove(LUCCHETTO)
                    continue
            except OSError:
                continue
            if time.time() >= fine:
                return False
            print("   (un altro scaricamento è in corso: aspetto un minuto)")
            time.sleep(60)
def lascia_lucchetto():
    try:
        os.remove(LUCCHETTO)
    except OSError:
        pass

# Errori del giro della sera (nascosto): si annotano in debug/errori_sera.txt; il giro del mattino li mostra
# in una finestra di avviso sullo schermo e sposta il file in errori_sera_visti.txt (27.10.2026)
ERRORI_SERA = os.path.join("debug", "errori_sera.txt")
def annota_errore_sera(motivo):
    try:
        os.makedirs("debug", exist_ok=True)
        with open(ERRORI_SERA, "a", encoding="utf-8") as f:
            f.write(time.strftime("%d.%m %H:%M") + " - " + motivo + "\n")
    except OSError:
        pass
def avvisa_errori_sera():
    try:
        with open(ERRORI_SERA, encoding="utf-8") as f:
            righe = [r.strip() for r in f if r.strip()]
    except OSError:
        return
    if not righe:
        return
    testo = f"Il giro dei risultati della sera ha avuto {len(righe)} errori. Ultimo:\n{righe[-1]}\n\nTutti in debug\\errori_sera_visti.txt"
    print("\nATTENZIONE: " + testo.replace("\n", " "))
    try:
        with open(os.path.join("debug", "errori_sera_visti.txt"), "a", encoding="utf-8") as f:
            f.write("\n".join(righe) + "\n")
        os.remove(ERRORI_SERA)
    except OSError:
        pass
    if os.name == "nt":   # finestra di avviso che resta sullo schermo finché non si preme OK (non blocca il giro)
        try:
            codice = "import ctypes,sys;ctypes.windll.user32.MessageBoxW(0,sys.argv[1],'MyEleven - giro della sera',0x30|0x40000)"
            subprocess.Popen([sys.executable.replace("python.exe", "pythonw.exe"), "-c", codice, testo], creationflags=0x00000008)
        except Exception as e:
            print(f"   (finestra di avviso non aperta: {e})")

NIENTE_DA_FARE = 3   # codice d'uscita del giro della sera quando non c'è niente da scaricare (il bat non carica nulla)

# Ogni giro si registra nel database (tabella monitor_giri, funzione monitor_registra_giro) per la pagina
# M11 Monitor: ora, tipo, categorie ed esito. Anche i giri «niente da fare» (ogni 10 minuti): dicono che il PC è acceso.
# Se la rete o Supabase non rispondono si va avanti lo stesso (27.10.2026).
SB_URL = "https://jizxieuzbwynnjmojrvj.supabase.co"
SB_KEY = "sb_publishable_9soSxs8feUXE2U8Q4CSEtw_28a2px7z"   # chiave pubblica, la stessa dell'app
GIRO = {'categorie': [], 'fallite': [], 'nota': ''}
# Avanzamento del giro in corso (8.11.2026, richiesta del proprietario): a ogni passo una riga nel database
# (monitor_giro_avanza), che il M11 Monitor mostra mentre il giro lavora («C1: partita 12 di 60»). Se la rete non risponde si va avanti.
AVANZA = {'iniziato': None, 'fase': '', 'fatto': 0, 'totale': 0}
def avanza(fase, fatto=0, totale=0, finito=False):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return
    if fase is None:   # solo i dettagli cambiano (pausa): resta la fase di prima
        fase, fatto, totale = AVANZA['fase'], AVANZA['fatto'], AVANZA['totale']
    else:
        AVANZA['fase'], AVANZA['fatto'], AVANZA['totale'] = fase, fatto, totale
    if not AVANZA['iniziato']:
        AVANZA['iniziato'] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sera = '--sera' in sys.argv
    tipo = 'risultati' if sera else 'mattino' if '--tutte' in sys.argv else 'altro'
    try:
        import json, urllib.request
        dati = {'pc': os.environ.get("COMPUTERNAME", "")[:60], 'tipo': tipo, 'categoria': CAT.get('nome', ''), 'fase': fase[:200],
                'fatto': fatto, 'totale': totale, 'iniziato': AVANZA['iniziato'], 'finito': finito}
        DETT['registro'] = list(_RIGHE)
        dati['dettagli'] = DETT
        try:   # copia per nas/avanza.py (fasi dopo lo script: classifica marcatori, caricamento su GitHub)
            os.makedirs('debug', exist_ok=True)
            with open(os.path.join('debug', 'giro_corrente.json'), 'w', encoding='utf-8') as f:
                json.dump(dati, f, ensure_ascii=False)
        except Exception:
            pass
        req = urllib.request.Request(SB_URL + "/rest/v1/rpc/monitor_giro_avanza", method="POST",
                                     data=json.dumps({'p': dati}).encode(),
                                     headers={'apikey': SB_KEY, 'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=5).close()
    except Exception:
        pass

# Controllo dei dati (10.11.2026, richiesta del proprietario): dopo il giro del mattino si controllano i CSV salvati e
# l'esito va nel M11 Monitor (monitor_registra_controllo → tabella controlli_dati). Problemi «gravi»: classifica che non
# torna, partite sparite rispetto a GitHub, più marcatori dei gol. «Avvisi»: marcatori mancanti in partite di almeno 1 giorno (17.11.2026, prima 2)
# prima (spesso è la federazione che non li ha pubblicati). Un errore qui non ferma mai il giro.
CONTROLLO_FILE = [('', 'YL C', True), ('b_', 'YL B', True), ('c1_', 'C1', True), ('b1_', 'B1', True), ('b2_', 'B2', True), ('b2g2_', 'B2 G2', True), ('ct_', 'Coppa', False),
                  ('s_', 'Senior G2', True), ('s1_', 'Senior G1', True)]
def controllo_dati(invia=True):
    import json, subprocess, datetime as _dt
    problemi, controllate = [], []
    oggi = _dt.date.today().isoformat()
    ieri = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()   # 17.11.2026: dal giorno dopo (prima 2 giorni)
    def nome(p): return f"{p.get('casa','')} – {p.get('ospite','')} ({p.get('data','')})"
    def link(pref, g):   # pagina della partita sul sito della federazione (come url_gara), per il monitor
        c = next((c for c in CATEGORIE if c.get('prefisso') == pref), None)
        if not g or not c:
            return ''
        if c.get('coppa') or not c.get('sg'):
            return f"{SITO}/default.aspx?oid=12&lng=3&tg={g}"
        base = URL_BASE.replace('v=584', 'v=' + c['v']) if c.get('v') else URL_BASE
        return f"{base}&t={c['t']}&sg={c['sg']}&ls={c['ls']}&tg={g}"
    for pref, cat, con_classifica in CONTROLLO_FILE:
        partite = leggi_csv(pref + 'partite.csv')
        if not partite:
            continue
        controllate.append(cat)
        giocate = [p for p in partite if (p.get('gol_casa') or '') != '' and (p.get('gol_ospite') or '') != '']
        righe = {}
        for m in leggi_csv(pref + 'marcatori.csv'):
            righe[m.get('gara')] = righe.get(m.get('gara'), 0) + 1
        mancano, troppi = [], []
        g_mancano, g_troppi = [], []   # codici gara, per i link del monitor alla pagina della federazione
        for p in giocate:
            try:
                gol = int(p['gol_casa']) + int(p['gol_ospite'])
            except ValueError:
                continue
            n = righe.get(p.get('gara'), 0)
            if n > gol:
                troppi.append(f"{nome(p)}: {n} marcatori su {gol} gol")
                g_troppi.append(p.get('gara') or '')
            elif n < gol and (p.get('data') or oggi) <= ieri:
                mancano.append(f"{nome(p)}: {n} su {gol}")
                g_mancano.append(p.get('gara') or '')
        if troppi:
            problemi.append({'cat': cat, 'grave': True, 'tipo': 'marcatori', 'testo': f"{len(troppi)} partite con più marcatori dei gol", 'dettagli': troppi[:6], 'link': [link(pref, g) for g in g_troppi[:6]]})
        if mancano:
            problemi.append({'cat': cat, 'grave': False, 'tipo': 'marcatori', 'testo': f"{len(mancano)} partite con marcatori mancanti", 'dettagli': mancano[:6], 'link': [link(pref, g) for g in g_mancano[:6]]})
        if con_classifica:
            cl = leggi_csv(pref + 'classifica_squadre.csv')
            giocate_per = {}
            for p in giocate:
                for sq in (p.get('casa'), p.get('ospite')):
                    giocate_per[sq] = giocate_per.get(sq, 0) + 1
            sbagli, fatti, subiti, differenze = [], 0, 0, []
            for r in cl:
                try:
                    pg, v, n_, pe, pt = (int(r[k]) for k in ('PG', 'V', 'N', 'P', 'Punti'))
                    f, s_ = (int(x) for x in r['Gol'].split(':'))
                except (KeyError, ValueError):
                    sbagli.append(f"{r.get('Squadra','?')}: riga illeggibile")
                    continue
                fatti += f; subiti += s_
                if pg != v + n_ + pe:
                    sbagli.append(f"{r['Squadra']}: partite {pg} ≠ {v}+{n_}+{pe}")
                if pt > 3 * v + n_:
                    sbagli.append(f"{r['Squadra']}: {pt} punti, più di 3×{v}+{n_}")
                if r['Squadra'] in giocate_per and giocate_per[r['Squadra']] != pg:
                    differenze.append(pg - giocate_per[r['Squadra']])
                    sbagli.append(f"{r['Squadra']}: {pg} partite in classifica, {giocate_per[r['Squadra']]} nel calendario")
            if cl and fatti != subiti:
                sbagli.append(f"gol fatti {fatti} ≠ gol subiti {subiti}")
            # Squadra ritirata (tolta dalla classifica, partite sparite dal calendario): tutte le squadre hanno
            # le stesse partite in più in classifica e nient'altro non torna -> solo un avviso, non un problema grave.
            if sbagli and len(differenze) == len(sbagli) == len(cl) and len(set(differenze)) == 1 and differenze[0] > 0:
                problemi.append({'cat': cat, 'grave': False, 'tipo': 'classifica', 'testo': f"squadra ritirata: in classifica {differenze[0]} partit{'a' if differenze[0] == 1 else 'e'} in più per tutte (le partite con la ritirata non sono nel calendario)", 'dettagli': []})
            elif sbagli:
                problemi.append({'cat': cat, 'grave': True, 'tipo': 'classifica', 'testo': 'classifica che non torna', 'dettagli': sbagli[:6]})
        try:
            prima = subprocess.run(['git', 'show', 'origin/main:' + pref + 'partite.csv'], capture_output=True, text=True, timeout=20)
            if prima.returncode == 0 and prima.stdout.strip():
                import csv as _csv, io
                vecchie = {r.get('gara'): r for r in _csv.DictReader(io.StringIO(prima.stdout)) if r.get('gara')}
                ora_ = {p.get('gara') for p in partite}
                sp_g = [g for g in vecchie if g not in ora_]
                if vecchie and not set(vecchie) & ora_:   # girone nuovo: le partite di prima sono nello storico
                    sp_g = []
                sparite = [nome(vecchie[g]) for g in sp_g]
                if sparite:
                    problemi.append({'cat': cat, 'grave': True, 'tipo': 'sparite', 'testo': f"{len(sparite)} partite sparite dal calendario", 'dettagli': sparite[:6], 'link': [link(pref, g) for g in sp_g[:6]]})
        except Exception:
            pass
    for g in GIRONI_NUOVI:   # 23.11.2026: girone nuovo trovato dal giro (avviso, non errore)
        problemi.append({'cat': g['cat'], 'grave': False, 'tipo': 'girone', 'testo': g['testo'], 'dettagli': g['dettagli']})
    print(f"   controllo dei dati: {len(problemi)} segnalazioni" + ''.join(f"\n     - {p['cat']}: {p['testo']}" for p in problemi))
    if invia:
        try:
            import urllib.request
            req = urllib.request.Request(SB_URL + "/rest/v1/rpc/monitor_registra_controllo", method="POST",
                                         data=json.dumps({'p_problemi': problemi, 'p_controllate': controllate}).encode(),
                                         headers={'apikey': SB_KEY, 'Content-Type': 'application/json'})
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:
            print(f"   (controllo dei dati non registrato nel monitor: {e})")
    return problemi

def registra_giro(inizio, codice, errore=None):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return
    sera = '--sera' in sys.argv
    tipo = 'risultati' if sera else 'mattino' if '--tutte' in sys.argv else 'altro'
    esito = 'ok' if codice in (0, None) else 'niente' if codice == NIENTE_DA_FARE else 'errore'
    nota = GIRO['nota']
    if errore:
        nota = f"errore dello script: {errore}"
    elif esito == 'errore' and not nota:
        nota = "non aggiornate: " + ", ".join(GIRO['fallite']) if GIRO['fallite'] else f"uscita con codice {codice}"
    if AVANZA['iniziato']:
        avanza(f"finito: {esito}" + (f" · {nota[:120]}" if nota else ""), finito=True)
    giro = {'tipo': tipo, 'esito': esito, 'codice': codice if isinstance(codice, int) else 1,
            'inizio': time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(inizio)), 'durata_s': int(time.time() - inizio),
            'categorie': GIRO['categorie'], 'fallite': GIRO['fallite'], 'nota': nota[:500],
            'pc': os.environ.get("COMPUTERNAME", "")[:60]}
    try:
        import json, urllib.request
        req = urllib.request.Request(SB_URL + "/rest/v1/rpc/monitor_registra_giro", method="POST",
                                     data=json.dumps({'p_giro': giro}).encode(),
                                     headers={'apikey': SB_KEY, 'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as e:
        print(f"   (giro non registrato nel monitor: {e})")

# Recupero (30.10.2026, richiesta del proprietario): le categorie che il giro del mattino non è riuscito ad aggiornare
# (sito della federazione rotto) si annotano in debug/da_recuperare.json; i giri della sera (ogni 10 minuti) le riprovano
# per intero appena il sito torna, senza aspettare il mattino dopo.
# 19.12.2026 (sito che blocca il NAS: prima si riprovava ogni 10 minuti e il blocco durava di più): attesa che cresce,
# 30 minuti dopo il giro del mattino, poi dopo ogni recupero fallito 30 min, 1 h, 2 h (non oltre). Se almeno una
# categoria riesce il sito è tornato: l'attesa si azzera. Nel file anche «tentativi» e «prossimo» (ora, secondi).
ATTESE_RECUPERO = [30, 60, 120]   # minuti
RECUPERO = os.path.join("debug", "da_recuperare.json")
def leggi_recupero():
    try:
        import json
        if not os.path.exists(RECUPERO):
            # 30.10.2026: il giro del mattino è fallito prima che esistesse questo file (C, B e senior non aggiornati)
            return [c['nome'] for c in CATEGORIE if not c.get('coppa')] if time.strftime('%Y-%m-%d') == '2026-10-30' else []
        with open(RECUPERO, encoding='utf-8') as f:
            d = json.load(f)
        return d.get('categorie', []) if d.get('giorno') == time.strftime('%Y-%m-%d') else []
    except Exception:
        return []
def stato_recupero():
    try:
        import json
        with open(RECUPERO, encoding='utf-8') as f:
            d = json.load(f)
        return int(d.get('tentativi', 0)), float(d.get('prossimo', 0))
    except Exception:
        return 0, 0.0
# --- STAGIONI PASSATE DEI SENIORI (7.11.2026, richiesta del proprietario: «precedenti» anche dei gironi passati, prima i senior) ---
# Una volta sola, nel giro del mattino: per ogni categoria senior (s_, s1_) e ogni stagione passata (parametro «s» del sito:
# 2026 = stagione 2025/26) si apre la pagina della società con la stagione, si cerca la squadra dei seniori, dalla sua pagina
# «Risultati + classifiche» i gironi (sg/ls) e se ne scaricano i calendari (solo risultati: niente formazioni né marcatori).
# File <prefisso>storico.csv (stagione, girone, gara, data, ora, casa, ospite, gol_casa, gol_ospite, stato), che poi non cambia più.
# Se non trova niente non scrive il file e riprova le mattine dopo (al massimo 3 volte, debug/storico_tentativi.json).
STAGIONI_STORICO = ['2026', '2025']
CAMPI_STORICO = ['stagione', 'girone', 'gara', 'data', 'ora', 'casa', 'ospite', 'gol_casa', 'gol_ospite', 'stato']
def storico_senior(page, prova=False):
    import json
    global CAT
    tent_file = os.path.join("debug", "storico_tentativi.json")
    try:
        tent = json.load(open(tent_file, encoding='utf-8'))
    except Exception:
        tent = {}
    fatto_qualcosa = False
    riassunto = []
    for cat in [c for c in CATEGORIE if c.get('senior')]:
        CAT = cat
        uscita = file_cat('storico.csv')
        if os.path.exists(uscita) or tent.get(cat['prefisso'], 0) >= 3:
            continue
        if fatto_qualcosa:
            pausa(PAUSA_CATEGORIE_SERA, "pausa prima delle stagioni passate della categoria successiva")
        fatto_qualcosa = True
        print(f"\n===== {cat['nome']}: stagioni passate =====")
        righe, viste = [], set()
        for st in STAGIONI_STORICO:
            etichetta = f"{int(st) - 1}/{st[2:]}"
            # 1) la squadra dei seniori della società in quella stagione (il numero «t» può cambiare da una stagione all'altra)
            html = scarica_html_con_playwright(page, f"{url_base()}&s={st}", file_cat(f"debug_storico_{st}_societa.html"))
            squadre = []
            for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
                m = re.search(r'[?&]t=(\d+)', a['href'])
                if m and re.search(r'senior|40\+', a.get_text(" ", strip=True), re.I) and m.group(1) not in squadre:
                    squadre.append(m.group(1))
            if cat['t'] not in squadre:
                squadre.append(cat['t'])
            print(f"   {etichetta}: squadre dei seniori trovate {squadre}")
            # 2) i gironi (sg, ls) dalla pagina «Risultati + classifiche» della squadra
            coppie = {}
            for t in squadre[:3]:
                html = scarica_html_con_playwright(page, f"{url_base()}&t={t}&s={st}&a=trr", file_cat(f"debug_storico_{st}_{t}.html"))
                for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
                    sg, ls = re.search(r'[?&]sg=(\d+)', a['href']), re.search(r'[?&]ls=(\d+)', a['href'])
                    if sg and ls and (sg.group(1), ls.group(1)) != (cat['sg'], cat['ls']):
                        coppie.setdefault((sg.group(1), ls.group(1)), t)
                pausa(PAUSA_PARTITE)
            print(f"   {etichetta}: gironi trovati {sorted(coppie)}")
            if not coppie:
                riassunto.append(f"{cat['prefisso']}{etichetta}: nessun girone (squadre {','.join(squadre)})")
            # 3) il calendario di ogni girone (solo partite giocate)
            for (sg, ls), t in sorted(coppie.items()):
                html = scarica_html_con_playwright(page, f"{url_base()}&t={t}&sg={sg}&ls={ls}&s={st}&a=sp", file_cat(f"debug_storico_{st}_{sg}.html"))
                n = 0
                for r in estrai_calendario(html):
                    chiave = r.get('gara') or (r['data'], r['casa'], r['ospite'])
                    if chiave in viste or not (r.get('gol_casa') and r.get('gol_ospite')):
                        continue
                    if r.get('data', '') >= f"{int(st)}-07-01":   # partite della stagione attuale: non sono «passate»
                        continue
                    viste.add(chiave); n += 1
                    righe.append({'stagione': etichetta, 'girone': sg, **{k: r.get(k, '') for k in CAMPI_STORICO if k not in ('stagione', 'girone')}})
                print(f"   {etichetta}, girone {sg}: {n} partite giocate")
                riassunto.append(f"{cat['prefisso']}{etichetta} g{sg}: {n}")
                pausa(PAUSA_PARTITE)
        if righe:
            righe.sort(key=lambda r: (r['data'], r['ora']))
            with open(uscita, 'w', newline='', encoding='utf-8') as f:
                w = csv.DictWriter(f, fieldnames=CAMPI_STORICO); w.writeheader(); w.writerows(righe)
            print(f"   -> {uscita}: {len(righe)} partite delle stagioni passate")
        elif not prova:
            tent[cat['prefisso']] = tent.get(cat['prefisso'], 0) + 1
            print(f"   ATTENZIONE: nessuna partita delle stagioni passate trovata (tentativo {tent[cat['prefisso']]} di 3; file in debug/)")
    if tent:
        os.makedirs("debug", exist_ok=True)
        json.dump(tent, open(tent_file, 'w', encoding='utf-8'))
    return "; ".join(riassunto)

# --- ARCHIVIO DI FINE STAGIONE (8.11.2026, richiesta del proprietario) ---
# Le stagioni passate non si trovano sul sito della federazione (la pagina della società ignora «s=», nessun archivio nei menu):
# lo storico lo costruiamo noi. Dopo la fine della stagione le partite giocate di <prefisso>partite.csv si copiano in
# <prefisso>storico.csv con la stagione (stesse colonne di CAMPI_STORICO), senza cancellare le stagioni già presenti.
# Solo le partite tra «dal» e «al» (così il calendario della stagione dopo non finisce nella stagione vecchia); ogni mattina
# dopo la fine si ripete, ma le partite già copiate (stessa stagione e gara, o stessa data e squadre) non si aggiungono.
# Per C e B (girone d'autunno sostituito dai file della primavera) basterà aggiungere qui una voce con il loro prefisso e le date.
ARCHIVIO = [
    # Youth League C e B (8.11.2026, richiesta del proprietario): il girone d'autunno finisce il 15.11.2026; dal 16.11 le sue partite
    # vanno nello storico prima che i file della primavera prendano il posto di quelli d'autunno (date fino al 31.12: le partite
    # di recupero di dicembre entrano anche loro). La C usa i file senza prefisso: storico.csv.
    {'prefisso': '', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-15'},
    {'prefisso': 'b_', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-15'},
    # Allievi C1 (10.11.2026): ultima giornata d'autunno il 21.11
    {'prefisso': 'c1_', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-21'},
    # B1 e B2 (24.11.2026): girone d'autunno già finito quando sono state aggiunte; partite fino al 31.12 per i recuperi
    {'prefisso': 'b1_', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-23'},
    {'prefisso': 'b2_', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-23'},
    {'prefisso': 'b2g2_', 'stagione': 'Autunno 2026', 'dal': '2026-07-01', 'al': '2026-12-31', 'fine': '2026-11-23'},
    {'prefisso': 's_', 'stagione': '2026/27', 'dal': '2026-07-01', 'al': '2027-06-30', 'fine': '2027-05-28'},
    {'prefisso': 's1_', 'stagione': '2026/27', 'dal': '2026-07-01', 'al': '2027-06-30', 'fine': '2027-05-28'},
]
def squadre_dei_giocatori(pref):
    """Squadra di ogni giocatore dalle formazioni: in ogni gara il primo blocco è la squadra di casa, il secondo l'ospite
    (ogni blocco finisce con le righe «Staff»). Vale la squadra con più presenze."""
    import collections, re as _re
    perGara = {r.get('gara'): r for r in leggi_csv(pref + 'partite.csv')}
    conta = collections.defaultdict(collections.Counter)
    blocco, gara_prima, staff_prima = 0, None, False
    for r in leggi_csv(pref + 'formazioni.csv'):
        g = r.get('gara')
        if g != gara_prima:
            blocco, gara_prima, staff_prima = 0, g, False
        elif staff_prima and r.get('stato') != 'Staff':
            blocco += 1
        staff_prima = r.get('stato') == 'Staff'
        p = perGara.get(g)
        if not p or blocco > 1 or r.get('stato') == 'Staff':
            continue
        nome = _re.sub(r'\s*\(C\)\s*$', '', r.get('nome', '')).strip()
        conta[nome][p['ospite'] if blocco else p['casa']] += 1
    return {n: c.most_common(1)[0][0] for n, c in conta.items() if c}

def archivia_classifiche(a, oggi):
    """10.11.2026 (richiesta del proprietario: archivio con classifica e capocannonieri): dopo la fine del girone, finché i file sono
    ancora quelli di quella stagione (nessuna partita dopo «al»), copia la classifica ufficiale e la classifica dei marcatori (con la
    squadra) in <prefisso>storico_classifica.csv e <prefisso>storico_marcatori.csv, sostituendo le righe di quella stagione."""
    pref, st = a['prefisso'], a['stagione']
    if any(r.get('data', '') > a['al'] for r in leggi_csv(pref + 'partite.csv')):
        return
    cl = leggi_csv(pref + 'classifica_squadre.csv')
    if cl:
        uscita = pref + 'storico_classifica.csv'
        vecchie = [r for r in (leggi_csv(uscita) if os.path.exists(uscita) else []) if r.get('stagione') != st]
        campi = ['stagione'] + list(cl[0].keys())
        with open(uscita, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=campi, extrasaction='ignore'); w.writeheader(); w.writerows(vecchie + [{'stagione': st, **r} for r in cl])
    mc = leggi_csv(pref + 'classifica_marcatori.csv')
    if mc:
        sq = squadre_dei_giocatori(pref)
        uscita = pref + 'storico_marcatori.csv'
        vecchie = [r for r in (leggi_csv(uscita) if os.path.exists(uscita) else []) if r.get('stagione') != st]
        campi = ['stagione', 'Posizione', 'Giocatore', 'Squadra', 'Gol', 'Rigori']
        with open(uscita, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=campi, extrasaction='ignore'); w.writeheader()
            w.writerows(vecchie + [{'stagione': st, **r, 'Squadra': sq.get(r.get('Giocatore', ''), '')} for r in mc])
    # 23.11.2026 (richiesta del proprietario: carriera del giocatore nell'app): presenze, da titolare e gol di ogni giocatore
    # della stagione in <prefisso>storico_giocatori.csv (presenze contate come nell'app: ogni riga della formazione tranne lo staff)
    gare = {r.get('gara') for r in leggi_csv(pref + 'partite.csv') if r.get('gol_casa') and r.get('gol_ospite')}
    sq = squadre_dei_giocatori(pref)
    per = {}
    for r in leggi_csv(pref + 'formazioni.csv'):
        if r.get('gara') not in gare or r.get('stato') == 'Staff':
            continue
        n = re.sub(r'\s*\(C\)\s*$', '', r.get('nome', '')).strip()
        if not n:
            continue
        o = per.setdefault(n, {'presenze': 0, 'titolare': 0, 'gol': 0})
        o['presenze'] += 1
        o['titolare'] += r.get('stato') == 'Titolare'
    for m in leggi_csv(pref + 'marcatori.csv'):
        n = (m.get('giocatore') or '').strip()
        if m.get('gara') in gare and n and n != 'Autogol':
            per.setdefault(n, {'presenze': 0, 'titolare': 0, 'gol': 0})['gol'] += 1
    if per:
        uscita = pref + 'storico_giocatori.csv'
        vecchie = [r for r in (leggi_csv(uscita) if os.path.exists(uscita) else []) if r.get('stagione') != st]
        campi = ['stagione', 'giocatore', 'squadra', 'presenze', 'titolare', 'gol']
        with open(uscita, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=campi); w.writeheader()
            w.writerows(vecchie + [{'stagione': st, 'giocatore': n, 'squadra': sq.get(n, ''), **o} for n, o in sorted(per.items())])
    print(f"   -> archivio: classifica, marcatori e giocatori {st} salvati ({pref or 'C'})")

def archivia_stagione(oggi=None):
    oggi = oggi or time.strftime("%Y-%m-%d")
    for a in ARCHIVIO:
        if oggi <= a['fine']:
            continue
        try:
            archivia_classifiche(a, oggi)
        except Exception as e:
            print(f"   (archivio classifiche {a['prefisso'] or 'C'}: {e})")
        cat = next((c for c in CATEGORIE if c['prefisso'] == a['prefisso']), {})
        uscita = a['prefisso'] + 'storico.csv'
        vecchie = leggi_csv(uscita) if os.path.exists(uscita) else []
        gia = {(r.get('stagione'), r.get('gara')) for r in vecchie if r.get('gara')} | \
              {(r.get('stagione'), r.get('data'), r.get('casa'), r.get('ospite')) for r in vecchie}
        nuove = []
        for r in leggi_csv(a['prefisso'] + 'partite.csv'):
            if not (a['dal'] <= r.get('data', '') <= a['al']) or not (r.get('gol_casa') and r.get('gol_ospite')):
                continue
            if (a['stagione'], r.get('gara')) in gia and r.get('gara'):
                continue
            if (a['stagione'], r.get('data'), r.get('casa'), r.get('ospite')) in gia:
                continue
            nuove.append({'stagione': a['stagione'], 'girone': cat.get('sg', ''), 'gara': r.get('gara', ''), 'data': r.get('data', ''),
                          'ora': r.get('ora', ''), 'casa': r.get('casa', ''), 'ospite': r.get('ospite', ''),
                          'gol_casa': r.get('gol_casa', ''), 'gol_ospite': r.get('gol_ospite', ''), 'stato': r.get('stato', '')})
        if not nuove:
            continue
        tutte = vecchie + nuove
        tutte.sort(key=lambda r: (r.get('data', ''), r.get('ora', '')))
        with open(uscita, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=CAMPI_STORICO, extrasaction='ignore'); w.writeheader(); w.writerows(tutte)
        print(f"   -> archivio: {len(nuove)} partite della stagione {a['stagione']} copiate in {uscita}")

PROVA_SUBITO = []   # 24.11.2026: B2 gruppo 2 scaricata; vuoto = la prova torna a fare solo la coppa
PROBLEMI_CAT = {}   # categoria -> motivi per cui i dati non sono stati salvati (nota della prova del NAS)
TITOLI_GIRONE = {}  # categoria -> nome del girone letto nella pagina della classifica
def carica_file_prova(file):
    """Prova del NAS (21.11.2026): carica su GitHub solo questi file, se cambiati (poi giro.sh rimette il NAS come GitHub)."""
    try:
        esistenti = [f for f in file if os.path.exists(f)]
        if not esistenti:
            return "niente da caricare"
        subprocess.run(['git', 'add', '--'] + esistenti, check=True)
        if subprocess.run(['git', 'diff', '--cached', '--quiet']).returncode == 0:
            return "amichevoli già aggiornate"
        subprocess.run(['git', 'commit', '-q', '-m', 'Amichevoli e loghi (prova del NAS)'], check=True)
        for _ in range(3):
            subprocess.run(['git', 'pull', '-q', '--rebase', '--autostash', 'origin', 'main'])
            if subprocess.run(['git', 'push', '-q', 'origin', 'HEAD:main']).returncode == 0:
                return "caricate su GitHub"
            time.sleep(20)
        return "caricamento non riuscito"
    except Exception as e:
        return f"caricamento: errore {e}"[:60]

def carica_subito(scelte, falliti):
    """Dopo la prova del NAS con PROVA_SUBITO: classifica dei marcatori e caricamento su GitHub dei soli file di quelle categorie
    (la prova poi rimette il NAS com'era: i file sono già su GitHub e il giro dopo li riprende)."""
    fatte = [c for c in scelte if c['nome'] not in falliti]
    perche = "".join(f" · {n} non salvata: " + "; ".join(PROBLEMI_CAT[n])[:120] for n in falliti if n in PROBLEMI_CAT) + \
             "".join(f" · {n} = «{t}»" for n, t in TITOLI_GIRONE.items())
    if not fatte:
        return "prova subito: niente scaricato (" + ", ".join(falliti) + ")" + perche
    try:
        subprocess.run([sys.executable, 'classifica_marcatori.py'], timeout=900)
    except Exception as e:
        print(f"   (classifica marcatori non rifatta: {e})")
    file = [f for c in fatte for f in os.listdir('.') if f.startswith(c['prefisso']) and f.endswith('.csv')]
    try:
        subprocess.run(['git', 'add', '--'] + file, check=True)
        if subprocess.run(['git', 'diff', '--cached', '--quiet']).returncode == 0:
            return "prova subito: " + ", ".join(c['nome'] for c in fatte) + " già aggiornate"
        subprocess.run(['git', 'commit', '-q', '-m', 'Dati: ' + ', '.join(c['nome'] for c in fatte)], check=True)
        for _ in range(3):
            subprocess.run(['git', 'pull', '-q', '--rebase', '--autostash', 'origin', 'main'])
            if subprocess.run(['git', 'push', '-q', 'origin', 'HEAD:main']).returncode == 0:
                return "prova subito: caricate " + ", ".join(c['nome'] for c in fatte) + f" ({len(file)} file)" + \
                       "".join(f"; {c['nome']}: sg {c.get('sg')}, ls {c.get('ls')}" for c in fatte if c.get('sg')) + perche
            time.sleep(20)
        return "prova subito: caricamento su GitHub non riuscito"
    except Exception as e:
        return f"prova subito: errore {e}"

def scrivi_recupero(nomi, tentativi=0, attesa_min=0):
    try:
        import json
        os.makedirs("debug", exist_ok=True)
        with open(RECUPERO, 'w', encoding='utf-8') as f:   # anche vuoto: «oggi non c'è niente da recuperare»
            json.dump({'giorno': time.strftime('%Y-%m-%d'), 'categorie': nomi, 'tentativi': tentativi,
                       'prossimo': time.time() + attesa_min * 60 if nomi else 0}, f, ensure_ascii=False)
        if nomi and attesa_min:
            print(f"   Prossimo recupero non prima delle {time.strftime('%H:%M', time.localtime(time.time() + attesa_min * 60))}")
    except Exception as e:
        print(f"   (recupero non annotato: {e})")
def recupero_ora():
    nomi = leggi_recupero()
    if not nomi:
        return []
    return nomi if time.time() >= stato_recupero()[1] else []

def main():
    inizio, codice, errore = time.time(), 0, None
    try:
        main_giro()
    except SystemExit as e:
        codice = e.code
        raise
    except Exception as e:
        codice, errore = 1, e
        raise
    finally:
        registra_giro(inizio, codice, errore)

# --- AMICHEVOLI (18.11.2026, richiesta del proprietario, passo A) ---
# Nel «calendario squadra» del sito (a=pt) ci sono anche le «partite di preparazione», che il calendario del girone (a=sp)
# non ha. Nel giro del mattino si apre quella pagina per la squadra di ogni categoria (C, B, C1: il «t» della voce in CATEGORIE)
# e le amichevoli vanno in amichevoli.csv (categoria, squadra, gara, data, ora, casa, ospite, gol, testo della riga).
# La pagina non si è mai vista da qui: il lettore cerca le righe della sezione con «preparazione»/«amichevol»
# e tiene anche il testo della riga (colonna «testo»), così dal file si capisce cosa c'era se qualcosa non viene riconosciuto.
AMICHEVOLI_CAT = ['Youth League C', 'Youth League B', 'Allievi C1']
# squadra di cui leggere il calendario quando non è quella della voce in CATEGORIE: (società v, squadra t)
# C1: FC Rapid Lugano 2 (link dato dal proprietario il 18.11.2026)
AMICHEVOLI_SQUADRA = {'Allievi C1': ('584', '32632')}
SEZ_AMICHEVOLI = re.compile(r'preparaz|amichevol|vorbereitung|freundschaft|amical', re.I)

def estrai_amichevoli(html):
    soup = BeautifulSoup(html, 'html.parser')
    pulito = lambda el: ' '.join(el.get_text(" ", strip=True).split()) if el else ""
    righe, viste = [], set()
    for it in soup.select('.list-group-item'):
        testo = pulito(it)
        if not testo:
            continue
        # sezione: il titolo più vicino prima della riga (h3/h4/h5 o le intestazioni grigie dell'elenco)
        tit = it.find_previous(lambda t: t.name in ('h3', 'h4', 'h5') or (t is not it and t.get('class') and
                               any(c in ('list-group-item-heading', 'sppTitel', 'card-header', 'panel-heading') or 'titel' in c.lower() or 'title' in c.lower() for c in t.get('class'))))
        sezione = pulito(tit)
        if not SEZ_AMICHEVOLI.search(sezione) and not SEZ_AMICHEVOLI.search(testo):
            continue
        m = re.search(r'tg=(\d+)', it.get('href', '') or '') or re.search(r'(?:no\.?\s*gara|Spiel-?Nr\.?|N[°o]\.?)\s*(\d{4,})', testo, re.I)
        gara = m.group(1) if m else ''
        # 19.11.2026: il titolo «partite di preparazione» è anch'esso un elemento dell'elenco: niente codice né data = non è una partita
        if not gara and not re.search(r'\d{2}\.\d{2}\.\d{4}', testo):
            continue
        chiave = gara or testo
        if chiave in viste:
            continue
        viste.add(chiave)
        d = re.search(r'(\d{2})\.(\d{2})\.(\d{4})', testo) or re.search(r'(\d{2})\.(\d{2})\.(\d{4})', sezione)
        data = f"{d.group(3)}-{d.group(2)}-{d.group(1)}" if d else ''
        o = re.search(r'(?<![\d.:])(\d{1,2}:\d{2})(?![\d:])', testo)
        squadre = [pulito(x) for x in it.select('.col-sm-9 .col-sm-5')] or [pulito(x) for x in it.select('.teamA, .teamB')]
        gol = [re.match(r'\s*(\d+)', pulito(x)) for x in it.select('.goals .col-sm-5, .torA, .torB')]
        gol = [g.group(1) for g in gol] if len(gol) == 2 and all(gol) else ['', '']
        # 3.75: risultato anche se il sito lo scrive nel testo della riga («Squadra A 3 Squadra B 1» o «… 3:1 no. gara»)
        if not gol[0] and len(squadre) >= 2:
            m1 = re.search(re.escape(squadre[0]) + r'\s+(\d{1,2})\s+(?:-\s+)?' + re.escape(squadre[1]) + r'\s+(\d{1,2})\b', testo) \
                or re.search(r'(?<![\d.:])(\d{1,2})\s*:\s*(\d{1,2})(?![\d:])\s*(?:no\.?\s*gara|$)', testo.replace(o.group(1) if o else '¤', ' '))
            if m1:
                gol = [m1.group(1), m1.group(2)]
        righe.append({'gara': gara, 'data': data, 'ora': o.group(1) if o else '',
                      'casa': squadre[0] if len(squadre) >= 2 else '', 'ospite': squadre[1] if len(squadre) >= 2 else '',
                      'gol_casa': gol[0], 'gol_ospite': gol[1], 'testo': testo[:200]})
    return righe

# etichetta della squadra nel menu della società, per categoria (come nel menu del Rapid: «Youth League C», «Allievi C livello 1 2»)
ETICHETTA_CAT = {'Youth League C': r'youth\s*league\s*c\b', 'Youth League B': r'youth\s*league\s*b\b',
                 'Allievi C1': r'allievi\s*c\b.*(livello\s*1|1\s*°?\s*livello|\bl\s*1\b)|\bc\s*1\b'}
MENU_VISTI = []   # etichette dei menu delle società dove non si è trovata la squadra (per capire com'è il sito)
senza_livello = lambda n: re.sub(r'\s*\([^)]*\)\s*$', '', n or '').strip()

def squadre_della_societa(page, v, cat_nome):
    """Codici t delle squadre della società v con l'etichetta della categoria (dal menu della pagina della società)."""
    pausa(PAUSA_LETTURA, "pagina della società")
    html = scarica_html_con_playwright(page, f"{SITO}/default.aspx?oid=12&lng=3&v={v}")
    eti = re.compile(ETICHETTA_CAT.get(cat_nome, '^$'), re.I)
    out, etichette = [], []
    for href, testo in RE_LINK_SQ.findall(html or ''):
        h = href.replace('&amp;', '&')
        t = re.search(r'[?&]t=(\d+)', h)
        nome = ' '.join(re.sub(r'<[^>]+>', ' ', testo).split())
        if t and re.search(r'[?&]v=' + v + r'(?!\d)', h):
            etichette.append(nome)
            if eti.search(nome) and t.group(1) not in out:
                out.append(t.group(1))
    if not out:
        MENU_VISTI.append(f"v{v}: " + (', '.join(etichette[:6]) or 'nessun link a squadre'))
        print(f"   (società v={v}: nessuna squadra «{cat_nome}» nel menu; voci: {', '.join(etichette[:15]) or 'nessuna'})")
    return out

def scarica_amichevoli(page, tutte_squadre=None):
    """Amichevoli di tutte le squadre di C, B e C1 (21.11.2026): pagina «Calendario squadra» (a=pt) di ogni squadra.
    Il codice della squadra (t) si trova nei link delle pagine; se c'è solo quello della società (v, dai nomi della classifica),
    si apre la pagina della società e si prendono le squadre della categoria dal suo menu (i codici trovati restano in squadre_ids.json).
    Delle pagine di altre squadre si tengono solo le amichevoli in cui gioca quella squadra. Una partita vista due volte si tiene una volta.
    Se la pagina di una squadra non riesce, si tengono le sue amichevoli salvate."""
    global CAT
    file = 'amichevoli.csv'
    vecchie = []
    if os.path.exists(file):
        with open(file, encoding='utf-8') as f:
            vecchie = list(csv.DictReader(f))
    tutte, prima, conteggio = [], CAT, []
    # 21.11.2026 (scelta del proprietario): le altre squadre solo il lunedì e il giovedì (e nella prova del NAS); negli altri giorni
    # la squadra fissa (il Rapid) e le amichevoli delle altre squadre restano quelle salvate
    giorno = time.localtime().tm_wday
    altre = tutte_squadre if tutte_squadre is not None else giorno in (0, 3)
    for c in CATEGORIE:
        if c['nome'] not in AMICHEVOLI_CAT or not c.get('t'):
            continue
        CAT = c
        sigla = {'': 'C', 'b_': 'B', 'c1_': 'C1'}.get(c['prefisso'], c['prefisso'])
        fissa = list(AMICHEVOLI_SQUADRA.get(c['nome'], (c.get('v', '584'), c['t'])))
        viste, lette, senza = set(), 0, []

        def leggi(nome, v, t, solo_sua):
            nonlocal lette
            pausa(PAUSA_LETTURA, "calendario della squadra")
            url = re.sub(r'v=\d+', 'v=' + v, URL_BASE)
            html = scarica_html_con_playwright(page, f"{url}&t={t}&a=pt", file_cat("debug_squadra.html") if not solo_sua else None)
            lette += 1
            trovate = 0
            for r in estrai_amichevoli(html):
                if solo_sua and nome not in (senza_livello(r.get('casa')), senza_livello(r.get('ospite'))):
                    continue
                trovate += 1
                k = r.get('gara') or r.get('testo')
                if k not in viste:
                    viste.add(k)
                    tutte.append({'categoria': sigla, **r})
            return trovate

        def tieni_vecchie(nome):
            for r in vecchie:
                k = r.get('gara') or r.get('testo')
                if r.get('categoria') == sigla and k not in viste and (nome is None or nome in (senza_livello(r.get('casa')), senza_livello(r.get('ospite')))):
                    viste.add(k)
                    tutte.append(r)

        try:
            leggi(None, fissa[0], fissa[1], False)
        except Exception as e:
            print(f"   ATTENZIONE: amichevoli della squadra fissa ({c['nome']}) non scaricate: {e}")
            tieni_vecchie(None)
        if not altre:   # oggi solo la squadra fissa: le altre amichevoli salvate restano
            for r in vecchie:
                k = r.get('gara') or r.get('testo')
                if r.get('categoria') == sigla and k not in viste:
                    viste.add(k)
                    tutte.append(r)
        for nome, ids in (squadre_categoria(c) if altre else []):
            if ids and (list(ids) == fissa or (ids[0] == fissa[0] and not ids[1])):   # la squadra fissa (es. il Rapid) è già letta
                continue
            if not ids:
                senza.append(nome)
                continue
            v, t = ids[0], ids[1]
            try:
                if t:
                    leggi(nome, v, t, True)
                    continue
                cand = squadre_della_societa(page, v, c['nome'])
                if not cand:
                    senza.append(nome + ' (nessuna squadra nel menu)')
                    continue
                for tc in cand:
                    if leggi(nome, v, tc, True) and len(cand) > 1:
                        SQUADRE_ID[c['prefisso'] + '|' + nome] = [v, tc]   # quella giusta: la prossima volta direttamente
                        break
                if len(cand) == 1:
                    SQUADRE_ID[c['prefisso'] + '|' + nome] = [v, cand[0]]
            except Exception as e:   # pagina non riuscita: si tengono le amichevoli salvate di quella squadra
                print(f"   ATTENZIONE: amichevoli di {nome} ({c['nome']}) non scaricate: {e}")
                tieni_vecchie(nome)
        n = len([r for r in tutte if r['categoria'] == sigla])
        conteggio.append(f"{sigla} {n} da {lette} pagine")
        print(f"   -> {c['nome']}: {n} amichevoli da {lette} pagine" + (f" (senza codice: {', '.join(senza)})" if senza else ""))
    CAT = prima
    # 21.11.2026: risultato scritto a mano (il proprietario era al campo) che il sito non ha ancora: si tiene finché il sito non lo scrive
    gia = {(r.get('categoria'), r.get('gara')): r for r in vecchie if r.get('gara') and r.get('gol_casa', '') != '' and r.get('gol_ospite', '') != ''}
    for r in tutte:
        v = gia.get((r.get('categoria'), r.get('gara')))
        if v and (r.get('gol_casa', '') == '' or r.get('gol_ospite', '') == ''):
            r['gol_casa'], r['gol_ospite'] = v['gol_casa'], v['gol_ospite']
    # 29.11.2026 (richiesta del proprietario: Cremonese–Locarno della B, sul sito «FC Locarno – FC Locarno» senza risultato):
    # correzioni_amichevoli.csv (categoria, gara, casa, ospite, gol_casa, gol_ospite, marcatori, nota) vale più del sito; i campi vuoti restano quelli del sito
    # marcatori: «Cognome N.|minuto|c» separati da «;» (c = casa, o = ospite), scritti a mano: la federazione non li pubblica
    for c in leggi_csv('correzioni_amichevoli.csv'):
        for r in tutte:
            if r.get('categoria') == c.get('categoria') and r.get('gara') == c.get('gara'):
                for k in ('casa', 'ospite', 'gol_casa', 'gol_ospite', 'marcatori'):
                    if c.get(k, '') != '':
                        r[k] = c[k]
    campi = ['categoria', 'gara', 'data', 'ora', 'casa', 'ospite', 'gol_casa', 'gol_ospite', 'testo', 'marcatori']
    tutte.sort(key=lambda r: (r['categoria'], r.get('data', ''), r.get('ora', ''), r.get('gara', '')))
    if tutte or vecchie:
        with open(file, 'w', encoding='utf-8', newline='') as f:
            w = csv.DictWriter(f, fieldnames=campi, extrasaction='ignore')
            w.writeheader()
            w.writerows(tutte)
    GIRO['amichevoli'] = "amichevoli: " + ", ".join(conteggio) + (f" (menu senza squadra: {' | '.join(MENU_VISTI[:2])})" if MENU_VISTI else "")
    return GIRO['amichevoli']

def main_giro():
    global CAT, SOLO
    sera = '--sera' in sys.argv
    if sera:
        if not any(da_guardare_sera(c) for c in CATEGORIE) and not recupero_ora():
            print(time.strftime("%d.%m %H:%M") + " nessuna partita appena finita senza risultato")
            sys.exit(NIENTE_DA_FARE)
        if not prendi_lucchetto(aspetta=False):
            print("Un altro scaricamento è in corso: riprovo al prossimo giro.")
            GIRO['nota'] = "un altro scaricamento era in corso"
            sys.exit(NIENTE_DA_FARE)
    elif not prendi_lucchetto(aspetta=True):
        print("ATTENZIONE: un altro scaricamento è in corso da più di 45 minuti: mi fermo.")
        GIRO['nota'] = "un altro scaricamento era in corso da più di 45 minuti"
        sys.exit(1)
    if '--tutte' in sys.argv:
        avvisa_errori_sera()
    try:
        esegui(sera)
    except SystemExit as e:
        if sera and e.code not in (0, None, NIENTE_DA_FARE):
            annota_errore_sera("scaricamento non riuscito (vedi debug\\risultati.log)")
        raise
    except Exception as e:
        if sera:
            annota_errore_sera(f"errore dello script: {e}")
        raise
    finally:
        lascia_lucchetto()

# 19.12.2026 — blocco del sito della federazione: Chrome del NAS deve sembrare il Chrome
# italiano su Windows del PC di casa (stesso IP, stessa lingua, stesso fuso, stesso viewport).
def avvia_chrome(p):
    """Apre Chromium con fingerprint coerente con un Chrome italiano su Windows.
    Ritorna (browser, context, page)."""
    browser = p.chromium.launch(
        headless=False,
        args=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
            "--disable-features=IsolateOrigins,site-per-process",
            "--lang=it-IT,it",
        ],
    )
    context = browser.new_context(
        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"),
        locale="it-IT",
        timezone_id="Europe/Zurich",
        viewport={"width": 1920, "height": 1080},
        screen={"width": 1920, "height": 1080},
        device_scale_factor=1,
        extra_http_headers={
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-User": "?1",
            "Sec-Fetch-Dest": "document",
        },
    )
    page = context.new_page()
    page.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        Object.defineProperty(navigator, 'languages', {get: () => ['it-IT','it','en']});
        Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
        window.chrome = window.chrome || { runtime: {} };
    """)
    Stealth().apply_stealth_sync(page)
    return browser, context, page


def esegui(sera):
    global CAT, SOLO
    prendi_da_github()
    if sera:   # dopo aver preso i dati da GitHub (un risultato può essere già arrivato a mano)
        da_fare = {c['nome']: da_guardare_sera(c) for c in CATEGORIE}
        senza_marc = sorted(c['nome'] for c in CATEGORIE if marcatori_mancanti(c))
        if senza_marc:
            print("Partite con i marcatori ancora incompleti: " + ", ".join(senza_marc))
        recupero = recupero_ora()
        if recupero:
            print("Recupero delle categorie non aggiornate stamattina: " + ", ".join(recupero))
            GIRO['nota'] = "recupero: " + ", ".join(recupero)
        elif senza_marc:
            GIRO['nota'] = "marcatori mancanti: " + ", ".join(senza_marc)
        con_form = sorted(c['nome'] for c in CATEGORIE if formazioni_attese(c))
        if con_form:
            print("Formazioni attese (partite in corso o vicine): " + ", ".join(con_form))
            GIRO['nota'] = ((GIRO.get('nota') or '') + " · " if GIRO.get('nota') else '') + "formazioni: " + ", ".join(con_form)
        if not any(da_fare.values()) and not recupero:
            print("Risultati già salvati: niente da fare.")
            GIRO['nota'] = "risultati già salvati"
            sys.exit(NIENTE_DA_FARE)
    with sync_playwright() as p:
        is_github = os.environ.get("GITHUB_ACTIONS") == "true"
        browser, context, page = avvia_chrome(p)
        falliti = []
        # Coppa e campionato separati (scelta del proprietario): senza niente C e B (bat del lunedì),
        # con «--coppa» solo la coppa (aggiorna_coppa.bat, in settimana con l'Utilità di pianificazione),
        # con «--senior» solo i Seniori 40+, Gruppo 2 e Gruppo 1 (aggiorna_senior.bat)
        # Giro unico di ogni mattina per tutte le categorie: «--tutte» (aggiorna_mattina.bat, scelta del proprietario 27.10);
        # giro della sera: «--sera», solo le categorie con una partita appena finita
        gruppo = 'coppa' if '--coppa' in sys.argv else 'senior' if '--senior' in sys.argv else ''
        # 8.11.2026 (richiesta del proprietario: «vorrei scaricare subito» la C1): la prova del NAS («fai-prova», giro.sh prova =
        # --coppa senza caricare) scarica invece le categorie in PROVA_SUBITO e le carica da sola su GitHub (carica_subito).
        # Togliere i nomi da PROVA_SUBITO quando non serve più: la prova torna a fare solo la coppa.
        if '--coppa' in sys.argv and os.environ.get('GIRO_NAS') == '1' and PROVA_SUBITO:
            gruppo = None
        di = lambda c: 'coppa' if c.get('coppa') else 'senior' if c.get('senior') else ''
        if sera:
            scelte = [c for c in CATEGORIE if da_fare[c['nome']] or c['nome'] in recupero]
        elif '--tutte' in sys.argv:
            scelte = CATEGORIE
        elif gruppo is None:
            scelte = [c for c in CATEGORIE if c['nome'] in PROVA_SUBITO]
        else:
            scelte = [c for c in CATEGORIE if di(c) == gruppo]
        # 5.12.2026 (richiesta del proprietario, girone di primavera uscito di sabato): ogni mattina, non più solo il lunedì
        if '--tutte' in sys.argv:
            try:
                archivia_stagione()   # prima di cambiare girone le partite del girone vecchio vanno nello storico
                controlla_gironi(page)
            except Exception as e:
                print(f"   ATTENZIONE: controllo dei gironi non riuscito: {e}")
        GIRO['categorie'] = [c['nome'] for c in scelte]
        GIRO['fallite'] = falliti
        DETT['categorie'] = [{'nome': c['nome'], 'stato': 'da fare'} for c in scelte]
        for n, cat in enumerate(scelte):
            CAT = cat
            DETT['partita'] = DETT['prima'] = ''
            SOLO = None if (not sera or cat['nome'] in recupero) else da_fare[cat['nome']]   # recupero = giro completo
            print(f"\n===== {cat['nome']} =====")
            DETT['categorie'][n]['stato'] = 'in corso'
            avanza(f"categoria {n + 1} di {len(scelte)}: classifica e calendario", 0, 0)
            if n:   # pausa tra una categoria e l'altra
                corta = not DETT['categorie'][n - 1].get('partite')   # la categoria prima non ha aperto partite
                pausa(PAUSA_CATEGORIE_SERA if sera else (PAUSA_CATEGORIE_CORTA if corta else PAUSA_CATEGORIE),
                      "pausa prima della categoria successiva" + (" (corta: nessuna partita aperta prima)" if corta and not sera else ""))
            DETT['cat_inizio'] = _ora_iso()
            t0 = time.time()
            ok = scarica_categoria(page)
            if not ok:
                falliti.append(cat['nome'])
            DETT['categorie'][n].update({'stato': 'fatta' if ok else 'fallita', 'secondi': int(time.time() - t0),
                                         'partite': AVANZA['totale'] if AVANZA['fase'].startswith('partita') else 0})
            DETT['partita'] = DETT['prima'] = ''
            avanza(f"categoria {n + 1} di {len(scelte)}: {'fatta' if ok else 'non riuscita'}", 0, 0)
        # prova sul NAS («fai-prova»: giro.sh prova = --coppa senza caricare niente): anche le stagioni passate dei seniori,
        # per vedere subito se il sito le dà; il riassunto va nella nota del giro (M11 Monitor). I file si buttano con la prova.
        if gruppo is None:
            GIRO['nota'] = carica_subito(scelte, falliti)[:300]
        if '--tutte' in sys.argv:
            try:
                archivia_stagione()   # dopo la fine della stagione: partite giocate copiate nello storico
            except Exception as e:
                print(f"   ATTENZIONE: archivio di fine stagione non riuscito: {e}")
            try:
                scarica_amichevoli(page)   # 18.11.2026: partite di preparazione dal calendario della squadra
            except Exception as e:
                print(f"   ATTENZIONE: amichevoli non scaricate: {e}")
            try:
                storico_senior(page)   # al massimo 3 tentativi (il sito non ha le stagioni passate), poi più niente
            except Exception as e:
                print(f"   ATTENZIONE: stagioni passate dei seniori non scaricate: {e}")
        # 21.11.2026: loghi dei club visti nelle pagine del giro (mattino e prova del NAS; la prova scrive il riassunto nel monitor)
        # 21.11.2026: prova del NAS anche per le amichevoli di tutte le squadre: classifiche di C, B e C1 (lì i nomi delle
        # squadre portano alle società), poi le amichevoli; nella nota quante ne ha trovate (la prova non carica niente)
        am_prova = ''
        if '--coppa' in sys.argv and os.environ.get('GIRO_NAS') == '1':
            try:
                for c in CATEGORIE:
                    if c['nome'] in AMICHEVOLI_CAT:
                        CAT = c
                        pausa(PAUSA_LETTURA, "classifica")
                        scarica_html_con_playwright(page, f"{url_base()}&t={c['t']}" + (f"&sg={c['sg']}&ls={c['ls']}" if c.get('gruppo_da_squadra') or c.get('girone_auto') else "") + "&a=trr")
                am_prova = scarica_amichevoli(page, True)
            except Exception as e:
                am_prova = f"amichevoli: errore {e}"[:80]
        if '--tutte' in sys.argv or ('--coppa' in sys.argv and os.environ.get('GIRO_NAS') == '1'):
            try:
                rl = scarica_loghi(page)
                salva_squadre()
                # quante squadre di C, B e C1 hanno già il codice per le amichevoli
                cod = []
                for c in CATEGORIE:
                    if c['nome'] in AMICHEVOLI_CAT:
                        l = squadre_categoria(c)
                        cod.append(f"{c['nome'].replace('Youth League ', 'YL ')} {sum(1 for _, i in l if i)}/{len(l)}")
                rl = "codici squadre: " + ", ".join(cod) + f" (link a società {LINK_VISTI.get('societa', 0)}, ad altre squadre {LINK_VISTI['tutti']}" \
                      + (f", es. {' / '.join(LINK_VISTI['esempi'])}" if LINK_VISTI['esempi'] else '') + ")" + " · " + rl
                if '--coppa' in sys.argv:
                    # 21.11.2026 (richiesta del proprietario): la prova carica su GitHub amichevoli, codici delle squadre e loghi
                    car = carica_file_prova(['amichevoli.csv', 'squadre_ids.json', 'loghi_club.json', 'icons/club'])
                    GIRO['nota'] = ((GIRO.get('nota') or '') + ' · ' + (am_prova + ' · ' if am_prova else '') + car + ' · ' + rl).strip(' ·')[:300]
            except Exception as e:
                print(f"   ATTENZIONE: loghi dei club non scaricati: {e}")
        browser.close()
        if GIRONI_NUOVI:
            GIRO['nota'] = ("NUOVO GIRONE " + "; ".join(f"{g['cat']}: {g['testo']}" for g in GIRONI_NUOVI) + (' · ' + GIRO['nota'] if GIRO.get('nota') else ''))[:300]
        if '--tutte' in sys.argv:
            scrivi_recupero(falliti, 0, ATTESE_RECUPERO[0])
            try:
                controllo_dati()   # 10.11.2026: esito nel M11 Monitor
            except Exception as e:
                print(f"   ATTENZIONE: controllo dei dati non riuscito: {e}")
        elif sera and recupero:
            restano = [n for n in recupero if n in falliti]
            if len(restano) < len(recupero):   # almeno una è riuscita: il sito risponde di nuovo
                scrivi_recupero(restano)
            else:
                t = stato_recupero()[0] + 1
                scrivi_recupero(restano, t, ATTESE_RECUPERO[min(t, len(ATTESE_RECUPERO)) - 1])
        if falliti:
            print("\nNON aggiornate: " + ", ".join(falliti))
            sys.exit(1)

if __name__ == '__main__':
    main()