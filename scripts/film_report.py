#!/usr/bin/env python3
"""Report PDF per un singolo film: metriche, grafici e pagina LaTeX.

Uso:

    python scripts/film_report.py --film "Estranea" --compare "Film A" "Film B" --out out/
    python scripts/film_report.py --film "Estranea" --csv weekly.csv --out out/   # senza database

I dati settimanali vengono letti dalla vista v_weekly_enriched (fonte comingsoon, territorio IT);
la scheda del film (budget, generi, durata, ...) dalla tabella movies, tramite il movie_id delle righe lette.
Stile: linee guida grafiche di SpacchiCinema (A4, sfondo #EBEBEB, testo #1A1A1A, corallo per gli accenti, grafici in
box con bordo nero, piede "n / N"). La pagina si compila con xelatex (MiKTeX); il testo corrente usa Century Gothic se
installato (Windows), altrimenti DejaVu Sans, che e' sempre quello di etichette, tabelle e grafici.

Il filtro e' sul titolo normalizzato (lower(btrim(...)), come la colonna title_key), NON sul movie_id:
un abbinamento errato non deve far entrare righe di altri film (es. il concerto BTS).

Con --csv il database non si usa: il CSV ha le colonne della vista (external_movie_title, week_start,
rank, weekly_gross, total_gross, screen_count, weeks_in_release, gross_per_screen, distributor), ma
senza movie_id non c'e' scheda film: budget e metadati risultano non disponibili e il grafico del budget
viene saltato.

Dal 17 dicembre 2026 ComingSoon non pubblica piu' l'incasso del weekend in euro ma gli spettatori
(weekend_admissions/total_admissions): il report usa l'unita' disponibile per il film. Un film con righe
nei due formati (alcune settimane con incasso, altre con spettatori) non ha una serie continua: il
report si ferma con un messaggio chiaro. Il totale in euro (total_gross) c'e' sempre.

ATTENZIONE: weekly_gross (quando c'e') e' l'incasso del WEEKEND (giovedi-domenica), come lo pubblica
ComingSoon ("Inc. weekend"); total_gross e' il cumulato. Per questo la somma dei
weekly_gross e' piu' bassa del totale.
"""
import argparse
import os
import subprocess  # nosec B404 - solo latexmk, con argomenti fissi e senza shell
import sys
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import font_manager
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.console import ensure_utf8_output
from app.db import get_connection

SOURCE_NAME = "comingsoon"
TERRITORY = "IT"

# Linee guida grafiche SpacchiCinema: pagina grigio chiaro, testo nero carbone, corallo per gli accenti
# (mai come colore del testo corrente), grafici come "box grafici" su carta scheda con bordo nero.
INK, CORAL, CORAL_DARK = "#1A1A1A", "#FF7A5F", "#C23E22"   # il grigio di pagina #EBEBEB sta nel template LaTeX
CARD, INK2, LINE, DASH, WHITE = "#F6F6F4", "#5D5D5D", "#CFCFCF", "#9A9A9A", "#FFFFFF"
GRID, AXIS = LINE, INK                    # griglia leggera, assi neri
COMPARE_STYLES = [(INK, "-"), (INK2, (0, (5, 3)))]   # film di confronto: nero pieno e grigio tratteggiato

# Caratteri: etichette, tabelle e grafici in DejaVu Sans; testo corrente e titoli in un Gothic leggibile
# (Century Gothic, presente in Windows), con DejaVu Sans come ripiego se manca.
MPL_TTF = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
WIN_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
GOTHIC_FILES = ("GOTHIC.TTF", "GOTHICB.TTF", "GOTHICI.TTF", "GOTHICBI.TTF")
HAS_GOTHIC = all((WIN_FONTS / n).exists() for n in GOTHIC_FILES)
TITLE_FONT = "DejaVu Sans"
if HAS_GOTHIC:
    font_manager.fontManager.addfont(str(WIN_FONTS / "GOTHICB.TTF"))
    TITLE_FONT = "Century Gothic"
MESI = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]
EXPECTED_COLS = [
    "external_movie_title", "week_start", "rank", "weekly_gross", "total_gross",
    "screen_count", "weeks_in_release", "gross_per_screen", "distributor",
]
OPTIONAL_COLS = ["weekend_admissions", "total_admissions"]   # assenti nei CSV vecchi
NUMERIC_COLS = ["weekly_gross", "total_gross", "gross_per_screen"] + OPTIONAL_COLS
# Unita' del weekend: incasso in euro (fino a novembre 2026) o spettatori (da dicembre 2026)
UNITS = {
    "gross": {"col": "weekly_gross", "tot": "total_gross", "label": "€", "name": "incasso",
              "ylabel": "migliaia di €", "per_screen": "€ per schermo (weekend)", "tex": "~€",
              "table_w": "Weekend (€)", "table_ps": "€/schermo",
              "ps_phrase": "l'incasso per schermo varia del"},
    "admissions": {"col": "weekend_admissions", "tot": "total_admissions", "label": "spettatori", "name": "spettatori",
                   "ylabel": "migliaia di spettatori", "per_screen": "spettatori per schermo (weekend)",
                   "tex": " spettatori", "table_w": "Weekend (spett.)", "table_ps": "Spett./schermo",
                   "ps_phrase": "gli spettatori per schermo variano del"},
}


# ---------------------------------------------------------------- formattazione
def it_int(x):
    return f"{x:,.0f}".replace(",", ".")


def it_dec(x, nd=1, signed=False):
    s = f"{x:+,.{nd}f}" if signed else f"{x:,.{nd}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def day_label(ts):
    return f"{ts.day} {MESI[ts.month - 1]}"


def tex_escape(s):
    for a, b in [("\\", r"\textbackslash{}"), ("&", r"\&"), ("%", r"\%"), ("$", r"\$"),
                 ("#", r"\#"), ("_", r"\_"), ("{", r"\{"), ("}", r"\}"),
                 ("~", r"\textasciitilde{}"), ("^", r"\textasciicircum{}")]:
        s = s.replace(a, b)
    return s


def short_title(title, limit=28):
    """Titolo abbreviato per etichette e frasi: toglie il sottotitolo italiano (" - ...") e, se resta troppo lungo,
    tronca con i puntini. L'intestazione e le note del report usano sempre il titolo completo."""
    t = title.split(" - ")[0].strip() if " - " in title else title
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


def or_nd(value, fmt=str):
    return "n/d" if value is None or value != value else fmt(value)


# ---------------------------------------------------------------- dati
def _title_key(title):
    return title.strip().lower()   # stessa normalizzazione di title_key nel DB


def _finish(df):
    df["week_start"] = pd.to_datetime(df["week_start"])
    for c in NUMERIC_COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)   # Decimal/None -> float/NaN
    df["title_key"] = df["external_movie_title"].map(_title_key)
    return df.sort_values(["title_key", "week_start"])


def load_weekly_csv(csv_path):
    df = pd.read_csv(csv_path)
    missing = set(EXPECTED_COLS) - set(df.columns)
    if missing:
        sys.exit(f"Colonne mancanti nel CSV: {sorted(missing)}")
    for c in ["movie_id"] + OPTIONAL_COLS:
        if c not in df.columns:
            df[c] = None
    return _finish(df)


def load_weekly_db(conn, titles):
    """Righe settimanali dei titoli indicati, filtrate sul titolo normalizzato (non sul movie_id)."""
    keys = sorted({_title_key(t) for t in titles})
    cols = EXPECTED_COLS + OPTIONAL_COLS + ["movie_id", "match_status"]
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT {", ".join(cols)}
            FROM v_weekly_enriched
            WHERE source_name = %s AND territory = %s
              AND lower(btrim(external_movie_title)) = ANY(%s)
            ORDER BY week_start
            """,  # nosec B608 - cols sono costanti del modulo; i valori sono parametri %s
            (SOURCE_NAME, TERRITORY, keys),
        )
        rows = cur.fetchall()
    return _finish(pd.DataFrame(rows, columns=cols))


def film_rows(df, title, warn=True):
    key = _title_key(title)  # filtro per titolo, NON per movie_id (vedi abbinamenti errati)
    f = df[df["title_key"] == key].reset_index(drop=True)
    if f.empty:
        sys.exit(f"Nessuna riga per il titolo '{title}'")
    f, preview = split_preview(f)
    gaps = f["week_start"].diff().dropna().dt.days
    if warn and (gaps != 7).any():
        print(f"ATTENZIONE: '{title}' ha settimane non consecutive: {gaps.tolist()}", file=sys.stderr)
    f.attrs["renumbered_from"] = None
    first = int(f["weeks_in_release"].iloc[0])
    if len(f) > 1 and not (gaps != 7).any() and list(f["weeks_in_release"]) != list(range(first, first + len(f))):
        # Date consecutive ma numerazione di ComingSoon con salti (es. 1, 2, 4, 5): si rinumera in ordine,
        # partendo dal primo valore pubblicato. Con settimane mancanti non si tocca nulla: non si sa quale e' giusta.
        f.attrs["renumbered_from"] = [int(x) for x in f["weeks_in_release"]]
        f["weeks_in_release"] = list(range(first, first + len(f)))
    if warn and list(f["weeks_in_release"]) != list(range(1, len(f) + 1)):
        print(f"ATTENZIONE: '{title}' ha weeks_in_release non 1..n: {list(f['weeks_in_release'])}",
              file=sys.stderr)
    f.attrs["preview"] = preview
    return f


def split_preview(f):
    """Separa l'eventuale anteprima: se la prima settimana (weeks_in_release == 1) compare piu' volte, le righe
    prima dell'ultima sono anteprime (es. proiezioni del giovedi' precedente l'uscita), non il debutto.

    Escluderle evita un debutto e un "secondo weekend" falsati; il totale cumulato le comprende comunque.
    """
    firsts = f.index[f["weeks_in_release"] == 1]
    if len(firsts) < 2:
        return f, f.iloc[0:0]
    cut = firsts[-1]
    return f.iloc[cut:].reset_index(drop=True), f.iloc[:cut].reset_index(drop=True)


def film_unit(f, title, strict=True):
    """Unita' della serie del weekend del film: 'gross' o 'admissions'; None se non c'e' una serie continua."""
    if f["weekly_gross"].notna().all():
        return "gross"
    if f["weekend_admissions"].notna().all():
        return "admissions"
    if strict:
        sys.exit(
            f"'{title}': le settimane hanno unita' miste (incasso weekend fino a novembre 2026, spettatori da "
            "dicembre 2026) o dati mancanti: non c'e' una serie continua, report non generato."
        )
    return None


def single_movie_id(f, title):
    """movie_id del film: deve essere uno solo su tutte le righe, altrimenti ci si ferma.

    Intercetta anche i film con abbinamento in needs_review (o unmatched/no_match): movie_id vuoto.
    """
    ids = f["movie_id"]
    if ids.isna().any() or ids.nunique() != 1:
        stati = sorted({str(s) for s in f["match_status"].dropna()}) if "match_status" in f else []
        valori = sorted({int(i) for i in ids.dropna()})
        sys.exit(
            f"'{title}': movie_id non univoco ({len(valori)} valori {valori}, "
            f"{int(ids.isna().sum())} righe senza movie_id su {len(f)}); stato abbinamento: {stati or 'n/d'}. "
            "Risolvi l'abbinamento (scripts/resolve_matches.py --review) prima di generare il report."
        )
    return int(ids.iloc[0])


def load_movie(conn, movie_id):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT title, release_date, genres, runtime, vote_average, budget, revenue "
            "FROM movies WHERE id = %s",
            (movie_id,),
        )
        row = cur.fetchone()
    if row is None:
        sys.exit(f"movie_id {movie_id} assente nella tabella movies")
    title, release, genres, runtime, vote, budget, revenue = row
    return {"tmdb_title": title, "release_date": release, "genres": genres, "runtime": runtime,
            "vote_average": vote, "budget": float(budget or 0), "revenue": float(revenue or 0)}


EMPTY_MOVIE = {"tmdb_title": None, "release_date": None, "genres": None, "runtime": None,
               "vote_average": None, "budget": 0.0, "revenue": 0.0}


def compute(f, meta, unit):
    m = {"unit": unit, "u": UNITS[unit]}
    n = len(f)
    w, t = f[m["u"]["col"]].astype(float), f[m["u"]["tot"]].astype(float)
    if t.isna().any():   # spettatori totali assenti: i giorni lun-mer non si possono ricavare
        t = t.fillna(w.cumsum())
    m["per_screen"] = (w / f["screen_count"].astype(float)).tolist()
    m["n"] = n
    m["opening"], m["opening_rank"] = w.iloc[0], int(f["rank"].iloc[0])
    m["opening_screens"], m["opening_per_screen"] = int(f["screen_count"].iloc[0]), float(m["per_screen"][0])
    best = int(w.idxmax())
    m["best_idx"], m["best_gross"], m["best_rank"] = best, w.iloc[best], int(f["rank"].iloc[best])
    m["top5"], m["top10"] = int((f["rank"] <= 5).sum()), int((f["rank"] <= 10).sum())
    m["total"] = t.iloc[-1]                                        # nell'unita' del weekend
    m["total_eur"] = float(f["total_gross"].iloc[-1])             # totale in euro: c'e' in entrambi i formati
    m["wow"] = (w.pct_change() * 100).tolist()                      # variazione % weekend su weekend
    # giorni lun-mer che precedono ogni weekend: differenza tra totali meno il weekend (ricavato)
    pv = f.attrs.get("preview")
    prev_total = 0.0
    if pv is not None and len(pv):    # il cumulato del primo weekend comprende l'anteprima
        last = pv[m["u"]["tot"]].iloc[-1]
        prev_total = float(last) if last == last else float(pv[m["u"]["col"]].sum())
    prev = t.shift(1).fillna(prev_total)
    m["extra"] = (t - prev - w).clip(lower=0).tolist()
    m["budget"] = float(meta["budget"])
    m["usd_per_eur"] = float(meta["usd_per_eur"])
    m["recovered"] = m["total_eur"] * m["usd_per_eur"] / m["budget"] * 100 if m["budget"] > 0 else None
    # quanti weekend consecutivi in fondo hanno un calo > 50%
    drops = [x for x in m["wow"][1:] if x == x]
    k = 0
    for x in reversed(drops):
        if x < -50:
            k += 1
        else:
            break
    m["steep_from"] = n - k + 1 if k >= 2 else None               # weekend da cui il calo supera il 50%
    return m


def compare_index(df, titles, focus=None):
    """Incasso weekend, indice 100 = secondo weekend (weeks_in_release == 2)."""
    out = {}
    for ttl in titles:
        g = film_rows(df, ttl, warn=ttl != focus)   # il film in esame e' gia' stato segnalato in main()
        unit = film_unit(g, ttl, strict=False)
        if unit is None:
            print(f"ATTENZIONE: '{ttl}' escluso dal confronto (unita' miste o dati mancanti)", file=sys.stderr)
            continue
        col = UNITS[unit]["col"]    # l'indice e' adimensionale: un film in euro e uno in spettatori si confrontano
        base = g.loc[g["weeks_in_release"] == 2, col]
        if base.empty or base.iloc[0] <= 0:
            continue
        g = g[g["weeks_in_release"] >= 2]
        out[ttl] = (g["weeks_in_release"].tolist(), (g[col] / base.iloc[0] * 100).tolist())
    return out


# ---------------------------------------------------------------- grafici
def style(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(AXIS)
        ax.spines[s].set_linewidth(1.1)
    ax.tick_params(colors=INK, labelsize=9.5, length=3)
    ax.yaxis.grid(True, color=GRID, linewidth=0.9)
    ax.set_axisbelow(True)


def wrap_to_width(fig, text, fontsize, left=0.02, right=0.03):
    """Va a capo solo dove serve, misurando il testo reale (il Gothic ha una larghezza diversa da DejaVu)."""
    renderer = fig.canvas.get_renderer()
    max_px = fig.get_figwidth() * fig.dpi * (1 - left - right)
    lines, cur = [], ""
    for word in text.split():
        cand = f"{cur} {word}".strip()
        probe = fig.text(0, 0, cand, fontsize=fontsize, fontweight="bold", family=TITLE_FONT)
        too_wide = probe.get_window_extent(renderer).width > max_px
        probe.remove()
        if too_wide and cur:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    return lines + [cur] if cur else [text]


def heading(fig, title, subtitle=None):
    """Titolo e sottotitolo in alto; un titolo troppo lungo per la larghezza della figura va a capo."""
    lines = wrap_to_width(fig, title, fontsize=12)
    fig.text(0.02, 0.965, "\n".join(lines), ha="left", va="top", fontsize=12, fontweight="bold", color=INK,
             linespacing=1.2, family=TITLE_FONT)
    if subtitle:
        fig.text(0.02, 0.895 - 0.075 * (len(lines) - 1), subtitle, ha="left", va="top", fontsize=9, color=INK2)


def xlabels(f):
    return [f"{int(n)}°\n{day_label(d)}" for n, d in zip(f["weeks_in_release"], f["week_start"])]


def save(fig, out, name):
    # box grafico: bordo nero da 1 px attorno al grafico (rettangolo appena dentro la figura, per non farlo tagliare)
    fig.add_artist(Rectangle((0.003, 0.003), 0.994, 0.994, transform=fig.transFigure, fill=False,
                             edgecolor=INK, linewidth=1.3))
    fig.savefig(out / f"{name}.pdf")
    fig.savefig(out / f"{name}.png", dpi=200)
    plt.close(fig)


def fig_incasso(f, m, out):
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    fig.subplots_adjust(top=0.77, bottom=0.17, left=0.10, right=0.97)
    x = range(m["n"])
    u = m["u"]
    w = f[u["col"]].astype(float)
    ax.bar(x, w, width=0.58, color=CORAL, edgecolor=INK, linewidth=1.3, label="Weekend (gio–dom)")
    ax.bar(x, m["extra"], width=0.58, bottom=w, color=WHITE, edgecolor=INK, linewidth=1.3, hatch="///",
           label="Lun–mer prima del weekend (ricavato)")
    top = (w + pd.Series(m["extra"])).max()
    for i, r in enumerate(f["rank"]):
        ax.text(i, w.iloc[i] + m["extra"][i] + top * 0.012, f"#{int(r)}", ha="center", va="bottom",
                fontsize=9, color=INK, fontweight="bold")
    ax.set_xticks(list(x))
    ax.set_xticklabels(xlabels(f))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: it_int(v / 1000)))
    ax.set_ylabel(u["ylabel"], color=INK2, fontsize=9)
    ax.set_ylim(0, top * 1.15)
    style(ax)
    ax.legend(frameon=False, fontsize=8.5, loc="upper right", labelcolor=INK)
    b = m["best_idx"]
    first_up = m["wow"][1] if m["n"] > 1 else None
    if b > 0 and first_up is not None:
        title = f"Il weekend migliore è il {b + 1}°: {it_int(m['best_gross'])} {u['label']} ({it_dec(first_up, 1, True)}% sul debutto)"
    else:
        title = f"Il weekend migliore è il debutto: {it_int(m['best_gross'])} {u['label']}"
    heading(fig, title, f"{u['name'].capitalize()} in Italia per settimana di programmazione; sopra le barre la posizione in classifica")
    save(fig, out, "fig1_incasso")


def fig_budget(f, m, out):
    fig, ax = plt.subplots(figsize=(7.2, 3.3))
    fig.subplots_adjust(top=0.76, bottom=0.17, left=0.10, right=0.86)
    x = list(range(m["n"]))
    t = f["total_gross"].astype(float) * m["usd_per_eur"]
    ax.plot(x, t, color=CORAL_DARK, linewidth=2.6, marker="o", markersize=7, markerfacecolor=CORAL,
            markeredgecolor=INK, markeredgewidth=1.3)
    ax.axhline(m["budget"], color=INK, linewidth=1.2, linestyle=(0, (4, 3)))
    ax.text(-0.35, m["budget"] + 0.08e6, f"Budget {it_dec(m['budget'] / 1e6, 1)} M\\$", va="bottom", ha="left",
            fontsize=9.5, color=INK)
    ax.text(m["n"] - 0.5, t.iloc[-1], f"{it_dec(t.iloc[-1] / 1e6, 2)} M", va="center", ha="left",
            fontsize=9, color=INK, fontweight="bold")
    ax.set_xlim(-0.4, m["n"] + 0.1)
    ax.set_xticks(x)
    ax.set_xticklabels(xlabels(f))
    ax.set_ylim(0, max(m["budget"], t.max()) * 1.12)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: it_dec(v / 1e6, 1)))
    ax.set_ylabel("milioni", color=INK2, fontsize=9)
    style(ax)
    heading(fig, f"Dopo {m['n']} weekend ha recuperato il {it_dec(m['recovered'], 1)}% del budget",
            f"Incasso Italia cumulato (€) contro budget (US\\$); cambio applicato: 1 € = {it_dec(m['usd_per_eur'], 2)} \\$")
    save(fig, out, "fig2_budget")


def fig_trend(f, m, out):
    fig, axes = plt.subplots(1, 3, figsize=(7.2, 2.8))
    fig.subplots_adjust(top=0.70, bottom=0.20, left=0.07, right=0.98, wspace=0.38)
    x = list(range(m["n"]))
    panels = [("Posizione in classifica", f["rank"], True, lambda v, _: f"{int(v)}"),
              ("Schermi", f["screen_count"], False, lambda v, _: it_int(v)),
              (m["u"]["per_screen"], pd.Series(m["per_screen"]), False, lambda v, _: it_int(v))]
    for ax, (ttl, s, inv, fmt) in zip(axes, panels):
        ax.plot(x, s, color=CORAL_DARK, linewidth=2.4, marker="o", markersize=6, markerfacecolor=CORAL,
                markeredgecolor=INK, markeredgewidth=1.2, clip_on=False)   # i marcatori sul bordo (es. 1° posto) non vengono tagliati
        ax.set_title(ttl, loc="left", fontsize=9, color=INK)
        ax.set_xticks(x)
        ax.set_xticklabels([f"{int(n)}°" for n in f["weeks_in_release"]])
        ax.yaxis.set_major_formatter(FuncFormatter(fmt))
        if inv:
            ax.set_ylim(max(f["rank"]) + 2, 0.4)
        else:
            ax.set_ylim(0, max(s) * 1.15)
        style(ax)
    peak = int(f["screen_count"].max())
    heading(fig, f"Gli schermi toccano il massimo ({it_int(peak)}) al {int(f['screen_count'].idxmax()) + 1}° weekend",
            f"Posizione, schermi e {m['u']['name']} per schermo: tre scale diverse, quindi tre grafici separati")
    save(fig, out, "fig3_andamento")


def fig_variazione(f, m, out):
    fig, ax = plt.subplots(figsize=(7.2, 3.1))
    fig.subplots_adjust(top=0.76, bottom=0.17, left=0.10, right=0.98)
    wow = m["wow"][1:]
    x = list(range(1, m["n"]))
    ax.bar(x, wow, width=0.55, color=CORAL, edgecolor=INK, linewidth=1.3)
    ax.axhline(0, color=INK, linewidth=1.1)
    for xi, v in zip(x, wow):
        ax.text(xi, v + (4 if v >= 0 else -4), f"{it_dec(v, 1, True)}%", ha="center",
                va="bottom" if v >= 0 else "top", fontsize=9, color=INK)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{int(n)}° su {int(n) - 1}°" for n in f["weeks_in_release"].iloc[1:]])
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(v)}%"))
    ax.set_ylim(min(wow + [0]) * 1.25, max(wow + [0]) * 1.5 + 12)
    style(ax)
    if m["steep_from"]:
        title = f"Dal {m['steep_from']}° weekend il calo supera il 50% ogni settimana"
    else:
        title = ("Variazione dell'incasso weekend su weekend" if m["unit"] == "gross"
                 else "Variazione degli spettatori weekend su weekend")
    heading(fig, title, "Variazione percentuale " + ("dell'incasso" if m["unit"] == "gross" else "degli spettatori")
            + " del weekend rispetto al weekend precedente")
    save(fig, out, "fig4_variazione")


def has_compare(idx, meta):
    """Il confronto ha senso solo con il film in esame e almeno un altro film con il secondo weekend."""
    return meta["title"] in idx and len(idx) > 1


def fig_confronto(f, m, idx, meta, out):
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    fig.subplots_adjust(top=0.76, bottom=0.17, left=0.08, right=0.80)
    focus = meta["title"]
    looks = {focus: (CORAL_DARK, "-")}
    for ttl, look in zip([t for t in meta["compare"] if t != focus], COMPARE_STYLES):
        looks[ttl] = look
    end_labels = []
    for ttl, (wk, vals) in idx.items():
        color, dash = looks.get(ttl, (INK2, "-"))
        lw = 3.0 if ttl == focus else 2.0
        ax.plot(wk, vals, color=color, linestyle=dash, linewidth=lw, marker="o", markersize=6.5,
                markerfacecolor=CORAL if ttl == focus else color, markeredgecolor=INK, markeredgewidth=1.2,
                zorder=3 if ttl == focus else 2)
        end_labels.append((vals[-1], wk[-1], f"{short_title(ttl)} {it_dec(vals[-1], 0)}"))
    # etichette a destra dell'ultimo punto; se due finiscono vicine (stessa zona in x e y) si distanziano in altezza
    min_gap, placed = 7.0, []
    for y, xend, txt in sorted(end_labels):
        ly = y
        for px, py in placed:
            if abs(px - xend) < 2.5 and ly < py + min_gap:
                ly = py + min_gap
        ax.text(xend + 0.12, ly, txt, va="center", ha="left", fontsize=9.5, color=INK)
        placed.append((xend, ly))
    ax.axhline(100, color=DASH, linewidth=1.1)
    # limiti dai dati: nessuna serie viene tagliata, qualunque sia la durata in sala o il picco dell'indice
    last_wk = max(max(wk) for wk, _ in idx.values())
    top_idx = max(max(v) for _, v in idx.values())
    ax.set_xlim(1.8, last_wk + 1.1)     # spazio a destra per le etichette finali
    ax.set_xticks(range(2, last_wk + 1))
    ax.set_xticklabels([f"{i}°" for i in range(2, last_wk + 1)])
    ax.set_ylim(0, max(115, top_idx * 1.1))
    ax.set_ylabel("indice (2° weekend = 100)", color=INK2, fontsize=9)
    style(ax)
    t3 = {k: dict(zip(*v)).get(3) for k, v in idx.items()}
    others = [k for k in idx if k != focus and t3.get(k) is not None]
    if focus in t3 and t3[focus] is not None and others:
        lo, hi = min(others, key=lambda k: t3[k]), max(others, key=lambda k: t3[k])
        mine = t3[focus]
        focus_s, lo_s, hi_s = short_title(focus), short_title(lo), short_title(hi)
        if mine > t3[hi]:        # meglio di tutti gli altri
            title = f"Al 3° weekend {focus_s} tiene ({it_dec(mine, 0)}) più di {hi_s} ({it_dec(t3[hi], 0)})"
        elif mine < t3[lo]:      # peggio di tutti gli altri
            title = f"Al 3° weekend {focus_s} cala più di {lo_s}: indice {it_dec(mine, 0)} contro {it_dec(t3[lo], 0)}"
        else:                    # in mezzo
            title = (f"Al 3° weekend {focus_s} è a {it_dec(mine, 0)}, tra {lo_s} ({it_dec(t3[lo], 0)}) "
                     f"e {hi_s} ({it_dec(t3[hi], 0)})")
    else:
        title = f"Tenuta di {short_title(focus)} rispetto ai film usciti nelle stesse settimane"
    heading(fig, title, "Incasso del weekend, indice 100 = secondo weekend di programmazione")
    save(fig, out, "fig5_confronto")


# ---------------------------------------------------------------- testo del report
def takeaways(f, m, idx, meta):
    t = []
    tex_u = m["u"]["tex"]
    t.append(f"Debutto al {m['opening_rank']}° posto con {it_int(m['opening'])}{tex_u} su "
             f"{it_int(m['opening_screens'])} schermi ({it_int(m['opening_per_screen'])}{tex_u} per schermo).")
    if m["n"] > 1:
        up = m["wow"][1]
        d_screens = int(f["screen_count"].iloc[1] - f["screen_count"].iloc[0])
        d_ps = (m["per_screen"][1] / m["per_screen"][0] - 1) * 100
        verbo = "in crescita" if up > 0 else "in calo"
        frase = (f"Secondo weekend {verbo} ({it_dec(up, 1, True)}\\%) con {d_screens:+d} schermi; "
                 f"{m['u']['ps_phrase']} {it_dec(d_ps, 1, True)}\\%")
        if up > 0 and d_screens > 0 and d_ps < 0:
            frase += ", quindi la crescita dipende in parte dagli schermi aggiunti."
        else:
            frase += "."
        t.append(frase)
    t.append(f"Resta nei primi 5 per {m['top5']} weekend e nei primi 10 per {m['top10']}.")
    if m["steep_from"]:
        t.append(f"Dal {m['steep_from']}° weekend perde più della metà dell'incasso ogni settimana.")
    if m["recovered"] is not None:
        senza_cambio = " (senza conversione di valuta)" if m["usd_per_eur"] == 1.0 else ""
        t.append(f"Incasso totale in Italia: {it_int(m['total_eur'])}~€, pari al "
                 f"{it_dec(m['recovered'], 1)}\\% del budget{senza_cambio}.")
    else:
        t.append(f"Incasso totale in Italia: {it_int(m['total_eur'])}~€ (budget non disponibile).")
    focus = meta["title"]
    at3 = {k: dict(zip(*v)).get(3) for k, v in idx.items()}
    if at3.get(focus) is not None and len(at3) > 1:
        parti = [f"{tex_escape(short_title(k))} {it_dec(v, 0)}" for k, v in at3.items() if v is not None]
        t.append("Al 3° weekend, con indice 100 al secondo: " + ", ".join(parti) + ".")
    return t


def week_table(f, m):
    rows = []
    for i, r in f.iterrows():
        var = "--" if i == 0 else it_dec(m["wow"][i], 1, True) + r"\%"
        rows.append(" & ".join([
            f"{int(r['weeks_in_release'])}° ({day_label(r['week_start'])})", f"{int(r['rank'])}",
            it_int(r[m["u"]["col"]]), it_int(r["screen_count"]), it_int(m["per_screen"][i]),
            it_int(r["total_gross"]), var]) + r" \\")
    return "\n".join(rows)


TEX = r"""\documentclass[10pt,a4paper]{article}
\usepackage{fontspec}
\IfFileExists{italian.ldf}{\usepackage[italian]{babel}}{}% sillabazione italiana se installata
\usepackage{booktabs,graphicx,array,enumitem,xcolor,fancyhdr,lastpage}
% A4 verticale, margini delle linee guida SpacchiCinema
\usepackage[top=16mm,bottom=18mm,left=22mm,right=20mm,footskip=8mm]{geometry}
@@FONTS@@
\definecolor{pagebg}{HTML}{EBEBEB}
\definecolor{ink}{HTML}{1A1A1A}
\definecolor{ink2}{HTML}{5D5D5D}
\definecolor{coral}{HTML}{FF7A5F}
\definecolor{coraldark}{HTML}{C23E22}
\definecolor{card}{HTML}{F6F6F4}
\definecolor{line}{HTML}{CFCFCF}
\pagecolor{pagebg}\color{ink}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0pt}
\setlength{\fboxsep}{7pt}\setlength{\fboxrule}{1pt}
\raggedright\emergencystretch=2em
\setlist[itemize]{leftmargin=1.5em,itemsep=3pt,topsep=2pt,label={\upshape\sffamily\color{coraldark}▸}}
\newcolumntype{L}[1]{>{\raggedright\arraybackslash}p{#1}}
\setlength{\headheight}{12pt}
\pagestyle{fancy}\fancyhf{}\renewcommand{\headrulewidth}{0pt}
\fancyfoot[L]{\sffamily\fontsize{7.5}{9}\selectfont\color{ink2}SpacchiCinema · @@TITLE@@ · report film}
\fancyfoot[R]{\sffamily\fontsize{7.5}{9}\selectfont\color{ink2}\thepage{} / \pageref{LastPage}}
% Intestazione di sezione: DejaVu Sans 9 pt, maiuscolo spaziato, filetto nero
\newcommand{\sectionhead}[1]{\par\vspace{10pt}{\sffamily\fontsize{9}{11}\selectfont\addfontfeature{LetterSpace=15}\MakeUppercase{#1}}\par\vspace{2pt}\noindent{\color{ink}\rule{\linewidth}{1.5pt}}\par\vspace{6pt}}
% Chip: DejaVu Sans 8 pt corsivo, fondo bianco, bordo grigio
\newcommand{\chip}[1]{{\setlength{\fboxsep}{3.5pt}\setlength{\fboxrule}{0.8pt}\fcolorbox{line}{white}{\sffamily\itshape\fontsize{8}{10}\selectfont #1}}}
\newsavebox{\tbx}
% Box grafico (scheda, tabella): fondo carta, bordo nero 1 px, DejaVu Sans
\newenvironment{cardbox}{\par\noindent\begin{lrbox}{\tbx}\begin{minipage}{\dimexpr\linewidth-2\fboxsep-2\fboxrule\relax}\sffamily\fontsize{8.5}{11.5}\selectfont}{\end{minipage}\end{lrbox}\fcolorbox{ink}{card}{\usebox{\tbx}}\par}
% Nota: fondo carta, bordo sinistro corallo 4 px, corsivo
\newenvironment{tonebox}{\par\noindent\begin{lrbox}{\tbx}\begin{minipage}{\dimexpr\linewidth-3pt-2\fboxsep\relax}\itshape\fontsize{9}{12.5}\selectfont}{\end{minipage}\end{lrbox}\noindent\hbox{{\color{coral}\vrule width 3pt height \dimexpr\ht\tbx+\fboxsep\relax depth \dimexpr\dp\tbx+\fboxsep\relax}\colorbox{card}{\usebox{\tbx}}}\par}
\begin{document}
% Copertina: marchio, sopra-titolo, titolo con evidenziatore corallo, chip
{\sffamily\bfseries\fontsize{9}{11}\selectfont\addfontfeature{LetterSpace=15}{\color{coral}\rule{9pt}{9pt}}\hspace{6pt}SPACCHICINEMA}\par\vspace{16pt}
{\sffamily\fontsize{8.5}{11}\selectfont\color{ink2}\addfontfeature{LetterSpace=15}\MakeUppercase{Report film · Italia}}\par\vspace{5pt}
{\fontsize{26}{32}\selectfont\bfseries\colorbox{coral}{\strut @@TITLE_SHORT@@}}\par
@@TITLE_FULL@@
\vspace{9pt}
\chip{dati ComingSoon.it e TMDb}\hspace{4pt}\chip{@@N_WEEKENDS@@}\hspace{4pt}\chip{generato il @@DATE@@}
\vspace{10pt}

\begin{cardbox}
\setlength{\tabcolsep}{3pt}
\begin{tabular}{@{}L{28mm}L{42mm}@{\hspace{4mm}}L{32mm}L{40mm}@{}}
\textbf{Titolo intern.} & @@TMDB_TITLE@@ & \textbf{Uscita} & @@RELEASE@@ \\[3pt]
\textbf{Generi} & @@GENRES@@ & \textbf{Durata} & @@RUNTIME@@ \\[3pt]
\textbf{Voto TMDb} & @@VOTE@@ & \textbf{Distributore} & @@DISTRIBUTOR@@ \\[3pt]
\textbf{Budget} & @@BUDGET@@ & \textbf{Incasso mondiale} & @@WORLD@@ \\
\end{tabular}
\end{cardbox}

\sectionhead{Spunti per il creator}
\begin{itemize}
@@TAKEAWAYS@@
\end{itemize}

\sectionhead{Grafici}
\noindent\includegraphics[width=\linewidth]{fig1_incasso.pdf}\par\vspace{8pt}
\noindent\includegraphics[width=\linewidth]{fig4_variazione.pdf}\par\vspace{8pt}
\noindent\includegraphics[width=\linewidth]{fig3_andamento.pdf}\par\vspace{8pt}
@@FIG_COMPARE@@
@@FIG_BUDGET@@

\begin{minipage}{\linewidth}
\sectionhead{Dati per weekend}
\begin{cardbox}
\begin{tabular*}{\linewidth}{@{}l@{\extracolsep{\fill}}rrrrrr@{}}
\toprule
\textbf{Settimana} & \textbf{Pos.} & \textbf{@@TABLE_W@@} & \textbf{Schermi} & \textbf{@@TABLE_PS@@} & \textbf{Totale (€)} & \textbf{Var.} \\
\midrule
@@ROWS@@
\bottomrule
\end{tabular*}
\end{cardbox}
\end{minipage}

\begin{minipage}{\linewidth}
\sectionhead{Note sui dati}
\begin{tonebox}
\begin{itemize}[leftmargin=1.3em,itemsep=2pt]
@@UNIT_NOTE@@
\item Le barre a righe del primo grafico (giorni lunedì--mercoledì) sono ricavate dalla differenza tra due totali successivi meno il weekend: sono una stima.
@@BUDGET_NOTE@@
@@PREVIEW_NOTE@@
@@RENUMBER_NOTE@@
@@WORLD_NOTE@@
@@COMPARE_NOTE@@
\end{itemize}
\end{tonebox}
\end{minipage}
\end{document}
"""


def fonts_tex():
    """Caratteri del report per fontspec: DejaVu Sans (da matplotlib) per etichette e tabelle, Century Gothic per il
    testo corrente se c'e' (altrimenti DejaVu Sans). Si caricano da file, cosi' non dipendono dalle impostazioni di MiKTeX."""
    sans = (r"\setsansfont{DejaVuSans.ttf}[Path=" + MPL_TTF.as_posix() + "/"
            r",BoldFont=DejaVuSans-Bold.ttf,ItalicFont=DejaVuSans-Oblique.ttf,BoldItalicFont=DejaVuSans-BoldOblique.ttf]")
    if HAS_GOTHIC:
        main = (r"\setmainfont{GOTHIC.TTF}[Path=" + WIN_FONTS.as_posix() + "/"
                r",BoldFont=GOTHICB.TTF,ItalicFont=GOTHICI.TTF,BoldItalicFont=GOTHICBI.TTF]")
    else:
        main = sans.replace(r"\setsansfont", r"\setmainfont")
    return main + "\n" + sans


def renumber_note(f):
    orig = f.attrs.get("renumbered_from")
    if not orig:
        return ""
    return (r"\item Numerazione dei weekend corretta: ComingSoon pubblica " + ", ".join(f"{n}°" for n in orig)
            + r" ma le date sono consecutive; i weekend sono rinumerati in ordine (1°, 2°, 3°\dots).")


def preview_note(f, m):
    pv = f.attrs.get("preview")
    if pv is None or not len(pv):
        return ""
    parti = ", ".join(f"{day_label(r['week_start'])} ({int(r['rank'])}° posto, {it_int(r[m['u']['col']])}{m['u']['tex']})"
                      for _, r in pv.iterrows())
    return (r"\item Escluso come anteprima: " + parti + ". Il film compare due volte come prima settimana; "
            "debutto, variazioni e grafici partono dal weekend successivo, il totale cumulato include l'anteprima.")


def build_report(f, m, idx, meta, out, distributor):
    has_budget = m["budget"] > 0
    has_world = meta["revenue"] > 0
    fx_note = ", cioè nessuna conversione" if m["usd_per_eur"] == 1.0 else ""
    rep = {
        "TITLE": tex_escape(meta["title"]),
        "TITLE_SHORT": tex_escape(short_title(meta["title"], 24)),
        "TITLE_FULL": (r"\vspace{4pt}{\itshape\small " + tex_escape(meta["title"]) + r"}\par"
                       if short_title(meta["title"], 24) != meta["title"] else ""),
        "N_WEEKENDS": f"{m['n']} weekend",
        "FONTS": fonts_tex(),
        "DATE": date.today().strftime("%d/%m/%Y"),
        "TMDB_TITLE": tex_escape(or_nd(meta["tmdb_title"])),
        "RELEASE": or_nd(meta["release_date"], lambda d: pd.Timestamp(d).strftime("%d/%m/%Y")),
        "GENRES": tex_escape(or_nd(meta["genres"])),
        "RUNTIME": or_nd(meta["runtime"], lambda v: f"{int(v)} min"),
        "VOTE": or_nd(meta["vote_average"], lambda v: f"{it_dec(v, 1)}/10"),
        "DISTRIBUTOR": tex_escape(or_nd(distributor)),
        "BUDGET": it_int(meta["budget"]) + r" \$" if has_budget else "non disponibile",
        "WORLD": it_int(meta["revenue"]) + r" \$" if has_world else "non disponibile",
        "TAKEAWAYS": "\n".join(r"\item " + s for s in takeaways(f, m, idx, meta)),
        "ROWS": week_table(f, m),
        "TABLE_W": m["u"]["table_w"],
        "TABLE_PS": m["u"]["table_ps"],
        "UNIT_NOTE": (
            r"\item L'incasso settimanale in classifica è quello del \emph{weekend} (giovedì--domenica), il totale è il "
            r"cumulato: per questo la somma dei weekend è più bassa del totale." if m["unit"] == "gross" else
            r"\item Dal 17 dicembre 2026 ComingSoon pubblica gli \emph{spettatori} del weekend (giovedì--domenica) al "
            r"posto dell'incasso in euro: le colonne del weekend e i grafici sono in spettatori, il totale in tabella "
            r"resta l'incasso cumulato in euro."),
        "FIG_BUDGET": (r"\noindent\includegraphics[width=\linewidth]{fig2_budget.pdf}\par\vspace{8pt}"
                       if has_budget else ""),
        "BUDGET_NOTE": (r"\item Budget in dollari, incasso in euro: il rapporto usa il cambio indicato nel grafico "
                        rf"del budget (1 € = {it_dec(m['usd_per_eur'], 2)} \${fx_note}). "
                        "È un confronto indicativo: l'incasso è lordo al botteghino, non il ricavo del produttore."
                        if has_budget else r"\item Budget TMDb non disponibile: grafico e rapporto sul budget omessi."),
        "PREVIEW_NOTE": preview_note(f, m),
        "RENUMBER_NOTE": renumber_note(f),
        "WORLD_NOTE": "" if has_world else
        r"\item L'incasso mondiale TMDb vale 0: rapporto sul mondiale e quota Italia non sono calcolabili.",
        "FIG_COMPARE": (r"\noindent\includegraphics[width=\linewidth]{fig5_confronto.pdf}\par\vspace{8pt}"
                        if has_compare(idx, meta) else ""),
        "COMPARE_NOTE": (
            r"\item " + tex_escape(f"Confronto con {', '.join(meta['compare'])}: stesso indice sul secondo weekend "
                                   "di ciascun film.") if has_compare(idx, meta) else
            r"\item " + tex_escape("Nessun film di confronto con dati utilizzabili (serve il secondo weekend): "
                                   "grafico di confronto omesso.") if meta["compare"] else ""),
    }
    tex = TEX
    for k, v in rep.items():
        tex = tex.replace(f"@@{k}@@", v)
    (out / "report.tex").write_text(tex, encoding="utf-8")
    r = subprocess.run(["latexmk", "-xelatex", "-interaction=nonstopmode", "-halt-on-error", "report.tex"],  # nosec B603 B607 - latexmk con argomenti fissi, nessuna shell, nessun input esterno
                       cwd=out, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-2500:], file=sys.stderr)
        sys.exit("Compilazione LaTeX fallita")


def main():
    ensure_utf8_output()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--film", required=True)
    ap.add_argument("--compare", nargs="*", default=[])
    ap.add_argument("--usd-per-eur", type=float, default=1.0)
    ap.add_argument("--csv")   # opzionale: per provare senza database
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    if a.csv:
        df = load_weekly_csv(a.csv)
        f = film_rows(df, a.film)
        movie = dict(EMPTY_MOVIE)
    else:
        with get_connection(role="ro") as conn:
            df = load_weekly_db(conn, [a.film] + a.compare)
            f = film_rows(df, a.film)
            movie = load_movie(conn, single_movie_id(f, a.film))

    meta = {"title": f["external_movie_title"].iloc[0], "compare": a.compare,
            "usd_per_eur": a.usd_per_eur, **movie}
    m = compute(f, meta, film_unit(f, a.film))
    idx = compare_index(df, [meta["title"]] + a.compare, focus=meta["title"])

    plt.rcParams.update({"font.family": "DejaVu Sans", "figure.facecolor": CARD, "axes.facecolor": CARD,
                         "savefig.facecolor": CARD, "text.color": INK, "axes.labelcolor": INK2,
                         "axes.edgecolor": INK, "hatch.linewidth": 0.9})
    fig_incasso(f, m, out)
    if m["budget"] > 0:
        fig_budget(f, m, out)
    fig_trend(f, m, out)
    fig_variazione(f, m, out)
    if has_compare(idx, meta):
        fig_confronto(f, m, idx, meta, out)
    else:   # niente confronto: toglie i file di un'esecuzione precedente, per non lasciare un grafico che il PDF non usa
        for ext in ("pdf", "png"):
            (out / f"fig5_confronto.{ext}").unlink(missing_ok=True)
    build_report(f, m, idx, meta, out, f["distributor"].iloc[0])

    recovered = it_dec(m["recovered"], 1) + "%" if m["recovered"] is not None else "n/d"
    print(f"Unita' del weekend: {m['u']['label']} | Totale Italia: {it_int(m['total_eur'])} € | budget recuperato: {recovered}")
    print("Var. % weekend:", [round(x, 1) for x in m["wow"][1:]])
    print("Lun-mer ricavati:", [round(x) for x in m["extra"]])
    print("Indici:", {k: [round(v, 1) for v in vals] for k, (_, vals) in idx.items()})
    print(f"PDF: {out / 'report.pdf'}")


if __name__ == "__main__":
    main()
