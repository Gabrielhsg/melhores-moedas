# Investing.com — Resumo Técnico (coleta direta a partir de URLs "-technical" listadas num TXT)
# Abre todas as URLs em abas no Edge logado (porta 9222) via Selenium.
# Mantém todas as abas abertas.
# A cada 30s, percorre todas as abas, dá refresh (máx. 1s) e salva os sinais.
# Insere em tabela única no SQL Server.

import os
import re
import time
import urllib.parse
from datetime import datetime, timezone

from bs4 import BeautifulSoup
import pyodbc

# ================ Selenium/Edge ================
from selenium import webdriver
from selenium.webdriver.edge.service import Service
from selenium.webdriver.edge.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException

# ========================== CONFIG ==========================
URLS_TXT_PATH = r"./pares_technical_urls.txt"

# SQL Server
SERVER = r"DESKTOP-EFJ2LJS"
TARGET_DB = "MarketData"
WINDOWS_LOGIN = r"DESKTOP-EFJ2LJS\henri"
ODBC_DRIVER = "ODBC Driver 17 for SQL Server"
TABLE_NAME = "InvestingForexTechSummary"

# Edge/Selenium
EDGE_DRIVER_PATH = r"C:\Users\henri\Downloads\edgedriver_win64\msedgedriver.exe"
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
USER_DATA_DIR = r"C:\selenium_edge_profile"
DEBUG_PORT = 9222
PAGELOAD_TIMEOUT = 25  # segundos

# Timeframes
TIMEFRAME_LABELS = ["1 min", "5 min", "15 min", "30 min", "1 hora", "5 horas", "Diário"]
LABEL_NORMALIZERS = {
    "1 min":   {"1 min", "1m"},
    "5 min":   {"5 min", "5m", "5 Min"},
    "15 min":  {"15 min", "15m", "15 minutos", "15 Min"},
    "30 min":  {"30 min", "30m", "30 Min"},
    "1 hora":  {"1 hora", "hora", "Hora", "1h"},
    "5 horas": {"5 horas", "5h"},
    "Diário":  {"Diário", "Diario", "Daily"},
}
SIGNAL_PATTERNS = re.compile(r"(Compra Forte|Compra|Neutro|Venda Forte|Venda)", re.I)
PRIMARY_CONTAINER_SELECTOR = (
    "#__next > div.md\\:relative.md\\:bg-white > div.relative.flex > "
    "div.md\\:grid-cols-\\[1fr_72px\\].md2\\:grid-cols-\\[1fr_420px\\].grid.flex-1.grid-cols-1.px-4.pt-5.font-sans-v2.text-\\[\\#232526\\].antialiased.transition-all.xl\\:container.sm\\:px-6.md\\:gap-6.md\\:px-7.md\\:pt-10.md2\\:gap-8.md2\\:px-8.xl\\:mx-auto.xl\\:gap-10.xl\\:px-10 > "
    "div.min-w-0 > div:nth-child(4) > div:nth-child(1) > div.mb-8.md\\:mb-16 > div"
)

# ========================== SQL Server ==========================
def connect_db(server: str, database: str | None, driver: str):
    db_part = f"DATABASE={database};" if database else ""
    conn_str = f"DRIVER={{{driver}}};SERVER={server};{db_part}Trusted_Connection=yes;"
    return pyodbc.connect(conn_str, autocommit=True)

def ensure_database_and_user(server: str, driver: str, database: str, windows_login: str):
    with connect_db(server, "master", driver) as conn:
        cur = conn.cursor()
        cur.execute(f"IF DB_ID(N'{database}') IS NULL EXEC('CREATE DATABASE [{database}]');")
        cur.execute(f"""
            IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'{windows_login}')
            BEGIN
                EXEC(N'CREATE LOGIN [{windows_login}] FROM WINDOWS');
            END
        """)
    with connect_db(server, database, driver) as conn:
        cur = conn.cursor()
        cur.execute(f"""
            DECLARE @login sysname = N'{windows_login}';
            DECLARE @sid varbinary(85) = SUSER_SID(@login);
            DECLARE @user_by_sid sysname = (SELECT TOP 1 name FROM sys.database_principals WHERE sid = @sid AND type IN ('S','U','G'));
            DECLARE @user_same_name sysname = (SELECT TOP 1 name FROM sys.database_principals WHERE name = @login AND type IN ('S','U','G'));
            IF @user_by_sid = N'dbo' RETURN;
            IF @user_by_sid IS NULL
            BEGIN
                IF @user_same_name IS NULL
                    EXEC(N'CREATE USER [' + @login + N'] FOR LOGIN [' + @login + N']');
                ELSE
                BEGIN
                    BEGIN TRY EXEC(N'ALTER USER [' + @user_same_name + N'] WITH LOGIN = [' + @login + N']'); END TRY
                    BEGIN CATCH END CATCH
                END
            END
            ELSE IF @user_by_sid <> @login
            BEGIN
                BEGIN TRY EXEC(N'ALTER USER [' + @user_by_sid + N'] WITH LOGIN = [' + @login + N']'); END TRY
                BEGIN CATCH END CATCH
            END
        """)

def ensure_table(conn, table_name: str):
    cur = conn.cursor()
    cur.execute(f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[{table_name}]') AND type = 'U'
        )
        BEGIN
            CREATE TABLE [dbo].[{table_name}](
                [id] INT IDENTITY(1,1) PRIMARY KEY,
                [par] NVARCHAR(64) NOT NULL,
                [technical_url] NVARCHAR(512) NOT NULL,
                [timeframe] NVARCHAR(16) NOT NULL,
                [sinal_texto] NVARCHAR(64) NULL,
                [scraped_at_utc] DATETIME2(3) NOT NULL
            );
            CREATE INDEX IX_{table_name}_when ON [dbo].[{table_name}]([scraped_at_utc]);
            CREATE INDEX IX_{table_name}_par_tf ON [dbo].[{table_name}]([par], [timeframe]);
        END
    """)

def bulk_insert(conn, table_name: str, rows: list[dict]):
    if not rows:
        return
    cur = conn.cursor()
    cur.fast_executemany = True
    cur.executemany(f"""
        INSERT INTO dbo.{table_name} (par, technical_url, timeframe, sinal_texto, scraped_at_utc)
        VALUES (?, ?, ?, ?, ?)
    """, [
        (r["par"], r["technical_url"], r["timeframe"], r["sinal_texto"], r["scraped_at_utc"])
        for r in rows
    ])

# ========================== Helpers ==========================
def read_urls_from_txt(path: str) -> list[str]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"Arquivo não encontrado: {path}")
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            u = line.strip()
            if not u:
                continue
            if not u.lower().startswith("http"):
                continue
            urls.append(u)
    return urls

def slug_to_symbol_from_href(href: str) -> str | None:
    try:
        path = urllib.parse.urlparse(href).path
        slug = path.strip("/").split("/")[-1]
        slug = slug.replace("-technical", "")
        parts = [p for p in slug.split("-") if p]
        if len(parts) >= 2:
            return (parts[0] + parts[1]).upper()
        return None
    except Exception:
        return None

def find_signal_near_timeframe(container, canonical_label: str) -> str | None:
    variants = LABEL_NORMALIZERS.get(canonical_label, {canonical_label})
    candidates = []
    for v in variants:
        candidates.extend(container.find_all(string=lambda s: s and s.strip() == v))
    for cand in candidates:
        elem = getattr(cand, "parent", None)
        if not elem:
            continue
        for s in elem.next_siblings:
            if getattr(s, "get_text", None):
                txt = s.get_text(" ", strip=True)
                m = SIGNAL_PATTERNS.search(txt or "")
                if m:
                    return m.group(1)
        parent = elem.parent
        if parent:
            for s in parent.next_siblings:
                if getattr(s, "get_text", None):
                    txt = s.get_text(" ", strip=True)
                    m = SIGNAL_PATTERNS.search(txt or "")
                    if m:
                        return m.group(1)
            for sp in parent.find_all("span"):
                txt = sp.get_text(" ", strip=True)
                m = SIGNAL_PATTERNS.search(txt or "")
                if m:
                    return m.group(1)
    return None

def parse_signals_from_container(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one(PRIMARY_CONTAINER_SELECTOR)
    if container is None:
        candidates = []
        for div in soup.find_all(["div", "section"]):
            text = div.get_text(" ", strip=True)
            score = 0
            for canonical in TIMEFRAME_LABELS:
                variants = LABEL_NORMALIZERS.get(canonical, {canonical})
                if any(v in text for v in variants):
                    score += 1
            if score >= 3:
                candidates.append((score, div))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            container = candidates[0][1]
        else:
            container = soup
    results = {}
    for canonical in TIMEFRAME_LABELS:
        sig = find_signal_near_timeframe(container, canonical)
        results[canonical] = sig
    return results

# ========================== Selenium ==========================
def start_edge_with_debug():
    cmd = [
        EDGE_EXE,
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={USER_DATA_DIR}"
    ]
    try:
        os.makedirs(USER_DATA_DIR, exist_ok=True)
        import subprocess
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"[*] Edge iniciado na porta {DEBUG_PORT} com perfil {USER_DATA_DIR}")
    except Exception as e:
        print(f"[x] Falha ao iniciar Edge: {e}")
    time.sleep(3)

def connect_selenium():
    # >>> CONECTA no Edge já aberto (sem headless) <<<
    opts = Options()
    opts.add_experimental_option("debuggerAddress", f"127.0.0.1:{DEBUG_PORT}")  # Anexa ao Edge existente
    service = Service(EDGE_DRIVER_PATH)
    driver = webdriver.Edge(service=service, options=opts)
    driver.set_page_load_timeout(PAGELOAD_TIMEOUT)
    return driver

# ========================== MAIN LOOP ==========================
def main():
    print("[*] Lendo URLs técnicas do arquivo:", URLS_TXT_PATH)
    tech_urls = read_urls_from_txt(URLS_TXT_PATH)
    print(f" -> {len(tech_urls)} URL(s) '-technical'.")

    print("[*] Garantindo DB/usuário…")
    ensure_database_and_user(SERVER, ODBC_DRIVER, TARGET_DB, WINDOWS_LOGIN)

    start_edge_with_debug()
    driver = connect_selenium()
    print("[+] Edge conectado com sucesso!")

    # Abrir todas as abas, garantindo HANDLE ÚNICO por URL
    handles_map = {}            # par -> handle
    known_handles = set()       # para garantir unicidade

    # Primeira aba
    try:
        driver.set_page_load_timeout(60)
        driver.get(tech_urls[0])
    except TimeoutException:
        print(f"[!] Timeout ao carregar {tech_urls[0]}, seguindo mesmo assim.")
    finally:
        h = driver.current_window_handle
        known_handles.add(h)
        par0 = slug_to_symbol_from_href(tech_urls[0]) or tech_urls[0]
        handles_map[par0] = h

    # Demais abas
    for url in tech_urls[1:]:
        try:
            before = set(driver.window_handles)
            driver.execute_script(f"window.open('{url}', '_blank');")
            # aguarda surgir um novo handle
            WebDriverWait(driver, 5).until(lambda d: len(set(d.window_handles) - before) == 1)
            new_handle = (set(driver.window_handles) - before).pop()

            # muda para a nova aba
            driver.switch_to.window(new_handle)
            known_handles.add(new_handle)

        except Exception as e_js:
            # Fallback: tenta criar via Selenium se o JS não gerou handle novo
            print(f"[!] window.open falhou/sem novo handle para {url}. Tentando new_window('tab'). Erro: {e_js}")
            try:
                driver.switch_to.new_window("tab")
                new_handle = driver.current_window_handle
                known_handles.add(new_handle)
                driver.get(url)
            except Exception as e2:
                print(f"[x] Erro ao abrir {url}: {e2}")
                continue

        par = slug_to_symbol_from_href(url) or url
        handles_map[par] = new_handle
        time.sleep(0.2)

    print(f"[*] {len(handles_map)} abas abertas (handles únicos: {len(known_handles)}).")

    # Loop infinito — agora salvando **por ativo** imediatamente
    with connect_db(SERVER, TARGET_DB, ODBC_DRIVER) as conn:
        ensure_table(conn, TABLE_NAME)
        while True:
            start_time = time.time()
            total_inseridos = 0

            for par, handle in handles_map.items():
                try:
                    if handle not in driver.window_handles:
                        print(f"[!] Handle perdido para {par}. Pulando.")
                        continue

                    driver.switch_to.window(handle)
                    driver.refresh()

                    # espere um pouquinho pelo container (sem travar a rodada)
                    try:
                        WebDriverWait(driver, 2).until(
                            EC.presence_of_element_located((By.CSS_SELECTOR, PRIMARY_CONTAINER_SELECTOR))
                        )
                    except Exception:
                        pass

                    html = driver.page_source
                    summary = parse_signals_from_container(html)

                    # monta linhas apenas deste par e insere imediatamente
                    now_utc = datetime.now(timezone.utc)
                    rows_do_par = []
                    for tf in TIMEFRAME_LABELS:
                        rows_do_par.append({
                            "par": par,
                            "technical_url": driver.current_url,
                            "timeframe": tf,
                            "sinal_texto": summary.get(tf),
                            "scraped_at_utc": now_utc,
                        })

                    # grava no banco AGORA (por ativo)
                    if rows_do_par:
                        bulk_insert(conn, TABLE_NAME, rows_do_par)
                        total_inseridos += len(rows_do_par)
                        print(f"[+] {par} atualizado e gravado ({len(rows_do_par)} registros).")

                except Exception as e:
                    print(f"[x] Falha ao atualizar/gravar {par} (handle {handle}): {e}")

                # pequeno respiro entre abas
                time.sleep(1)

            elapsed = time.time() - start_time
            print(f"[*] Rodada concluiu com {total_inseridos} registros inseridos em {elapsed:.2f}s. Aguardando 30s...\n")
            time.sleep(30)

if __name__ == "__main__":
    main()
