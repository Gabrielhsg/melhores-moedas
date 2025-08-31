from flask import Flask, render_template_string
import pyodbc
from collections import OrderedDict

# =================== CONFIG SQL SERVER ===================
SERVER = r"DESKTOP-EFJ2LJS"
TARGET_DB = "MarketData"
WINDOWS_LOGIN = r"DESKTOP-EFJ2LJS\henri"
ODBC_DRIVER = "ODBC Driver 17 for SQL Server"
TABLE_NAME = "InvestingForexTechSummary"

TIMEFRAMES = ("5 min", "15 min", "30 min", "1 hora")
VALID_SIGNALS = ("Compra Forte", "Compra", "Venda Forte", "Venda")

# =================== DB CONNECTION ===================
def connect_db():
    conn_str = f"DRIVER={{{ODBC_DRIVER}}};SERVER={SERVER};DATABASE={TARGET_DB};Trusted_Connection=yes;"
    return pyodbc.connect(conn_str)

# =================== QUERY 1: PIVOT PARA GRADE ===================
def get_signals_pivot():
    """
    Retorna um OrderedDict:
    {
      "EURUSD": {"5 min": "...", "15 min": "...", "30 min": "...", "1 hora": "...", "last": datetime},
      ...
    }
    Usa somente o registro MAIS RECENTE por (par, timeframe), filtrando por TIMEFRAMES + VALID_SIGNALS.
    """
    query = f"""
        WITH latest AS (
            SELECT
                par,
                timeframe,
                sinal_texto,
                scraped_at_utc,
                ROW_NUMBER() OVER (PARTITION BY par, timeframe ORDER BY scraped_at_utc DESC) AS rn
            FROM {TABLE_NAME}
            WHERE timeframe IN ('5 min','15 min','30 min','1 hora')
              AND sinal_texto IN ('Compra Forte','Compra','Venda Forte','Venda')
        )
        SELECT par, timeframe, sinal_texto, scraped_at_utc
        FROM latest
        WHERE rn = 1
        ORDER BY par ASC
    """
    conn = connect_db()
    cur = conn.cursor()
    cur.execute(query)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    data = OrderedDict()
    for par, timeframe, sinal, ts in rows:
        if par not in data:
            data[par] = {"last": ts}
        data[par][timeframe] = sinal
        if ts and (data[par].get("last") is None or ts > data[par]["last"]):
            data[par]["last"] = ts

    for par in data:
        for tf in TIMEFRAMES:
            data[par].setdefault(tf, "-")

    return data

# =================== QUERY 2: MUDANÇAS (ÚLTIMO x PENÚLTIMO) ===================
def get_changes():
    """
    Retorna lista de dicts com mudanças onde o último sinal difere do penúltimo:
    [
      {"par": "AUDUSD", "timeframe": "5 min", "before": "Venda Forte", "now": "Venda",
       "now_ts": datetime, "before_ts": datetime},
      ...
    ]
    Apenas para timeframes definidos e sinais válidos.
    """
    query = f"""
        WITH ranked AS (
            SELECT
                par,
                timeframe,
                sinal_texto,
                scraped_at_utc,
                ROW_NUMBER() OVER (PARTITION BY par, timeframe ORDER BY scraped_at_utc DESC) AS rn
            FROM {TABLE_NAME}
            WHERE timeframe IN ('5 min','15 min','30 min','1 hora')
              AND sinal_texto IN ('Compra Forte','Compra','Venda Forte','Venda')
        )
        SELECT
            r1.par,
            r1.timeframe,
            r2.sinal_texto AS before_signal,
            r1.sinal_texto AS now_signal,
            r1.scraped_at_utc AS now_ts,
            r2.scraped_at_utc AS before_ts
        FROM ranked r1
        JOIN ranked r2
          ON r1.par = r2.par
         AND r1.timeframe = r2.timeframe
         AND r1.rn = 1
         AND r2.rn = 2
        WHERE r1.sinal_texto <> r2.sinal_texto
        ORDER BY r1.scraped_at_utc DESC
    """
    conn = connect_db()
    cur = conn.cursor()
    cur.execute(query)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    changes = []
    for par, timeframe, before_signal, now_signal, now_ts, before_ts in rows:
        changes.append({
            "par": par,
            "timeframe": timeframe,
            "before": before_signal,
            "now": now_signal,
            "now_ts": now_ts,
            "before_ts": before_ts,
        })
    return changes

# =================== FLASK APP ===================
app = Flask(__name__)

TEMPLATE = """
<!DOCTYPE html>
<html lang="pt-br">
<head>
  <meta charset="UTF-8" />
  <title>Melhores Moedas para Operar</title>
  <style>
    body { font-family: Arial, sans-serif; background: #f5f7fb; color: #333; margin: 0; padding: 24px; }
    h1 { color: #222; margin: 0 0 6px; text-align:center; }
    .subtitle { text-align:center; color:#666; margin-bottom: 18px; font-size: 13px; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; max-width: 1400px; margin: 0 auto; }
    .card { background: #fff; border-radius: 10px; box-shadow: 0 6px 18px rgba(0,0,0,.06); padding: 14px; }
    .title { font-weight: 700; font-size: 18px; margin: 4px 0 14px; text-align:center; }

    table { width: 100%; border-collapse: collapse; }
    th, td { padding: 10px 12px; border: 1px solid #eaeaea; text-align: center; }
    th { background: #3f3f3f; color: #fff; font-weight: 600; }
    tr:nth-child(even) { background: #fafafa; }

    .compra { color: #1a7f37; font-weight: 700; }
    .venda  { color: #c62828; font-weight: 700; }
    .badge  { display:inline-block; padding: 2px 8px; border-radius: 12px; font-size: 12px; }
    .b-compra { background:#e8f5e9; }
    .b-venda  { background:#ffebee; }
    .last   { font-variant-numeric: tabular-nums; color: #555; }
    .muted  { color:#777; font-size: 12px; }

    .change-before { color:#555; }
    .change-now.compra { color:#1a7f37; }
    .change-now.venda  { color:#c62828; }

    .btn { margin-bottom:10px; padding:6px 12px; border:none; background:#3f3f3f; color:#fff; border-radius:6px; cursor:pointer; }
    .btn:active { transform: translateY(1px); }
  </style>
  <script>
    // Atualiza a página a cada 5 segundos
    setInterval(function(){ window.location.reload(); }, 5000);

    function copiarAtivos() {
      // Seleciona a primeira tabela (Sinais Recentes por Par) por id
      const table = document.getElementById("tabela-sinais");
      if (!table) { alert("Tabela de sinais não encontrada."); return; }

      // Pega os <strong> da primeira coluna (Par)
      const nodes = table.querySelectorAll("tbody tr td:first-child strong");
      if (!nodes.length) { alert("Nenhum ativo encontrado."); return; }

      // Monta exatamente no formato: "PAR"; "PAR"; ... (com ; no fim também)
      const lista = Array.from(nodes)
        .map(n => n.textContent.trim())
        .filter(Boolean)
        .map(n => `"${n}";`)
        .join(" ");

      // Copia (Clipboard API, com fallback)
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(lista)
          .then(() => alert("Ativos copiados:\\n" + lista))
          .catch(() => fallbackCopy(lista));
      } else {
        fallbackCopy(lista);
      }
    }

    function fallbackCopy(texto) {
      const ta = document.createElement("textarea");
      ta.value = texto;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        alert("Ativos copiados:\\n" + texto);
      } catch (e) {
        alert("Não foi possível copiar automaticamente. Texto gerado:\\n" + texto);
      } finally {
        document.body.removeChild(ta);
      }
    }
  </script>
</head>
<body>
  <h1>Melhores Moedas para Operar</h1>
  <div class="subtitle">Atualiza a cada 5s • Verde = Compra / Vermelho = Venda • Timeframes: 5m, 15m, 30m, 1h</div>

  <div class="grid">
    <!-- Tabela 1: Grade por par -->
    <div class="card">
      <div class="title">Sinais Recentes por Par</div>

      <!-- Botão para copiar os pares -->
      <button class="btn" onclick="copiarAtivos()">Copiar ativos</button>

      <table id="tabela-sinais">
        <thead>
          <tr>
            <th>Par</th>
            <th>5 min</th>
            <th>15 min</th>
            <th>30 min</th>
            <th>1 hora</th>
            <th>Última atualização</th>
          </tr>
        </thead>
        <tbody>
        {% for par, vals in data.items() %}
          <tr>
            <td><strong>{{ par }}</strong></td>

            {% set s5 = vals.get('5 min','-') %}
            <td class="{{ 'compra' if ('Compra' in s5) else ('venda' if ('Venda' in s5) else '') }}">
              {% if s5 != '-' %}
                <span class="badge {{ 'b-compra' if ('Compra' in s5) else 'b-venda' }}">{{ s5 }}</span>
              {% else %}-{% endif %}
            </td>

            {% set s15 = vals.get('15 min','-') %}
            <td class="{{ 'compra' if ('Compra' in s15) else ('venda' if ('Venda' in s15) else '') }}">
              {% if s15 != '-' %}
                <span class="badge {{ 'b-compra' if ('Compra' in s15) else 'b-venda' }}">{{ s15 }}</span>
              {% else %}-{% endif %}
            </td>

            {% set s30 = vals.get('30 min','-') %}
            <td class="{{ 'compra' if ('Compra' in s30) else ('venda' if ('Venda' in s30) else '') }}">
              {% if s30 != '-' %}
                <span class="badge {{ 'b-compra' if ('Compra' in s30) else 'b-venda' }}">{{ s30 }}</span>
              {% else %}-{% endif %}
            </td>

            {% set s1h = vals.get('1 hora','-') %}
            <td class="{{ 'compra' if ('Compra' in s1h) else ('venda' if ('Venda' in s1h) else '') }}">
              {% if s1h != '-' %}
                <span class="badge {{ 'b-compra' if ('Compra' in s1h) else 'b-venda' }}">{{ s1h }}</span>
              {% else %}-{% endif %}
            </td>

            <td class="last">{{ vals.get('last','') }}</td>
          </tr>
        {% endfor %}
        </tbody>
      </table>
    </div>

    <!-- Tabela 2: Mudanças (último x penúltimo) -->
    <div class="card">
      <div class="title">Mudanças Recentes (Último x Penúltimo)</div>
      <table>
        <thead>
          <tr>
            <th>Par</th>
            <th>Timeframe</th>
            <th>Antes</th>
            <th>Agora</th>
            <th>Horário (agora)</th>
          </tr>
        </thead>
        <tbody>
        {% if changes %}
          {% for c in changes %}
            {% set now_cls = 'compra' if ('Compra' in c.now) else ('venda' if ('Venda' in c.now) else '') %}
            <tr>
              <td><strong>{{ c.par }}</strong></td>
              <td>{{ c.timeframe }}</td>
              <td class="change-before">{{ c.before }}</td>
              <td class="change-now {{ now_cls }}">{{ c.now }}</td>
              <td class="last">{{ c.now_ts }}</td>
            </tr>
          {% endfor %}
        {% else %}
            <tr><td colspan="5" class="muted">Sem mudanças desde a última leitura.</td></tr>
        {% endif %}
        </tbody>
      </table>
      <div class="muted" style="margin-top:8px;">
        Mostra apenas pares/timeframes em que o sinal mudou (ex.: "Venda Forte" → "Venda").
      </div>
    </div>
  </div>
</body>
</html>
"""

@app.route("/")
def index():
    data = get_signals_pivot()

    # Mantém apenas pares onde TODOS os timeframes têm sinal válido (nada de "-" ou "Neutro")
    data = OrderedDict(
        (par, vals)
        for par, vals in data.items()
        if all(vals.get(tf) not in (None, "-", "Neutro") for tf in TIMEFRAMES)
    )

    changes = get_changes()
    return render_template_string(TEMPLATE, data=data, changes=changes)

if __name__ == "__main__":
    app.run(debug=True, port=5000)
