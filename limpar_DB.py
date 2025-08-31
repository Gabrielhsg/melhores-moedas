import pyodbc
import time

# =================== CONFIG SQL SERVER ===================
SERVER = r"DESKTOP-EFJ2LJS"
TARGET_DB = "MarketData"
ODBC_DRIVER = "ODBC Driver 17 for SQL Server"
TABLE_NAME = "InvestingForexTechSummary"

# =================== DB CONNECTION ===================
def connect_db():
    conn_str = f"DRIVER={{{ODBC_DRIVER}}};SERVER={SERVER};DATABASE={TARGET_DB};Trusted_Connection=yes;"
    return pyodbc.connect(conn_str)

# =================== CLEANUP SCRIPT ===================
def cleanup_db():
    query = f"""
    WITH cte AS (
        SELECT 
            id,
            ROW_NUMBER() OVER (
                PARTITION BY par, timeframe 
                ORDER BY scraped_at_utc DESC
            ) AS rn
        FROM {TABLE_NAME}
    )
    DELETE FROM cte WHERE rn > 5;
    """
    conn = connect_db()
    cur = conn.cursor()
    cur.execute(query)
    conn.commit()
    cur.close()
    conn.close()
    print("✅ Tabela enxugada: apenas os 5 registros mais recentes de cada par/timeframe foram mantidos.")

# =================== LOOP CADA 10 MIN ===================
if __name__ == "__main__":
    while True:
        cleanup_db()
        print("⏳ Aguardando 10 minutos para próxima limpeza...\n")
        time.sleep(600)  # 600 segundos = 10 minutos
