import re
from dataclasses import dataclass
from datetime import datetime, date
from typing import List, Optional

import requests
from bs4 import BeautifulSoup

from app.models.weekly_record import WeeklyBoxOfficeRecord


COMINGSOON_URL = "https://www.comingsoon.it/cinema/boxoffice/"


MONTHS_IT = {
    "gennaio": 1,
    "febbraio": 2,
    "marzo": 3,
    "aprile": 4,
    "maggio": 5,
    "giugno": 6,
    "luglio": 7,
    "agosto": 8,
    "settembre": 9,
    "ottobre": 10,
    "novembre": 11,
    "dicembre": 12,
}

# Riconosce il link a una scheda film, es:
# https://www.comingsoon.it/film/minions-e-monsters/67915/scheda/
FILM_LINK_HREF = re.compile(r"(?:https?://[^/]+)?/film/[^/]+/\d+/scheda/?$")
FILM_ID_FROM_HREF = re.compile(r"/film/[^/]+/(\d+)/scheda/?$")
COMINGSOON_ORIGIN = "https://www.comingsoon.it"

# Campi della card di classifica, uno per uno: ComingSoon ha cambiato piu' volte le etichette
# (fino a novembre 2026 "Inc. weekend" in euro; da dicembre "Spett. Weekend", cioe' gli spettatori,
# e non l'incasso del weekend). Un'etichetta mancante non deve far perdere tutta la riga.
# Etichette semplici, NIENTE markdown. Le card senza i campi obbligatori (es. widget USA in $,
# altri box) non producono match e vengono scartate.
_NUM = r"([\d\.\,]+)"
_LABEL_END = r"(?=\s*(?:Inc\.?\s*(?:weekend|totale)|Spett\.?\s*(?:weekend|totale)|Schermi:|$))"
FIELD_PATTERNS = {
    "weeks": re.compile(r"Settimane:\s*(\d+)", re.IGNORECASE),
    "distributor": re.compile(r"Distribuzione:\s*(.+?)\s*" + _LABEL_END, re.IGNORECASE | re.DOTALL),
    "screens": re.compile(r"Schermi:\s*(\d+)", re.IGNORECASE),
    "total_gross": re.compile(r"Inc\.?\s*totale:\s*\u20ac\s*" + _NUM, re.IGNORECASE),
    # facoltativi: dipendono dal formato della pagina
    "weekend_gross": re.compile(r"Inc\.?\s*weekend:\s*\u20ac\s*" + _NUM, re.IGNORECASE),
    "weekend_admissions": re.compile(r"Spett\.?\s*weekend:\s*" + _NUM, re.IGNORECASE),
    "total_admissions": re.compile(r"Spett\.?\s*totale:\s*" + _NUM, re.IGNORECASE),
}
REQUIRED_FIELDS = ("weeks", "distributor", "screens", "total_gross")


def extract_card_fields(text: str) -> Optional[dict]:
    """Campi di una card di classifica, o None se non e' una riga di classifica completa.

    Serve l'incasso totale in euro piu' almeno uno tra incasso e spettatori del weekend.
    """
    found = {}
    for name, pattern in FIELD_PATTERNS.items():
        match = pattern.search(text)
        if match:
            found[name] = match.group(1)
    if any(name not in found for name in REQUIRED_FIELDS):
        return None
    if "weekend_gross" not in found and "weekend_admissions" not in found:
        return None
    return found


RANK_PATTERN = re.compile(r"\b(\d{1,2})\b")


def parse_euro(value: str) -> float:
    cleaned = value.replace("€", "").replace(".", "").replace(",", ".").strip()
    return float(cleaned)


def parse_int(value: str) -> int:
    return int(value.replace(".", "").strip())


def parse_italian_date(day: str, month_name: str, year: str) -> date:
    month = MONTHS_IT.get(month_name.lower())
    if not month:
        raise ValueError(f"Nome mese non riconosciuto: '{month_name}'")

    dt = datetime(int(year), month, int(day))
    return dt.date()


def build_archive_candidate_urls(reference_date: date) -> List[str]:
    year = reference_date.year
    month = f"{reference_date.month:02d}"
    day = f"{reference_date.day:02d}"
    return [
        f"https://www.comingsoon.it/cinema/boxoffice/{year}/{month}/{day}/",
        f"https://www.comingsoon.it/cinema/boxoffice/{year}-{month}-{day}/",
        f"https://www.comingsoon.it/cinema/boxoffice/?date={year}-{month}-{day}",
        f"https://www.comingsoon.it/cinema/boxoffice/?year={year}&month={month}&day={day}",
    ]


def extract_week_range(text: str) -> tuple[Optional[date], Optional[date]]:
    # Try pattern with possibly different months/years for start and end
    pattern_multi_both_years = re.search(
        r"dal\s+(\d{1,2})\s+([a-zà]+)\s+(\d{4})\s+al\s+(\d{1,2})\s+([a-zà]+)\s+(\d{4})",
        text,
        re.IGNORECASE,
    )

    if pattern_multi_both_years:
        d1, m1, y1, d2, m2, y2 = pattern_multi_both_years.groups()
        start = parse_italian_date(d1, m1, y1)
        end = parse_italian_date(d2, m2, y2)
        return start, end

    # Pattern where the year appears only at the end, e.g. "dal 30 luglio al 02 agosto 2026"
    pattern_multi_end_year = re.search(
        r"dal\s+(\d{1,2})\s+([a-zà]+)\s+al\s+(\d{1,2})\s+([a-zà]+)\s+(\d{4})",
        text,
        re.IGNORECASE,
    )

    if pattern_multi_end_year:
        d1, m1, d2, m2, y2 = pattern_multi_end_year.groups()
        start = parse_italian_date(d1, m1, y2)
        end = parse_italian_date(d2, m2, y2)
        return start, end

    # Fallback: same-month pattern
    pattern = re.search(
        r"dal\s+(\d{1,2})\s+al\s+(\d{1,2})\s+([a-zà]+)\s+(\d{4})",
        text,
        re.IGNORECASE,
    )

    if not pattern:
        return None, None

    day_start, day_end, month_name, year = pattern.groups()
    week_start = parse_italian_date(day_start, month_name, year)
    week_end = parse_italian_date(day_end, month_name, year)

    return week_start, week_end


def parse_boxoffice_page(html: str, requested_date: Optional[date] = None) -> List[WeeklyBoxOfficeRecord]:
    soup = BeautifulSoup(html, "html.parser")

    week_start, week_end = extract_week_range(soup.get_text(" ", strip=True))
    if not week_start or not week_end:
        raise RuntimeError("Impossibile estrarre l'intervallo settimanale dalla pagina ComingSoon")

    # ComingSoon non ha un archivio consultabile: gli URL con parametri data restituiscono
    # sempre la classifica corrente. Se la settimana della pagina non contiene la data
    # richiesta NON dobbiamo rietichettarla (si otterrebbero classifiche clonate con date false).
    if requested_date is not None and not (week_start <= requested_date <= week_end):
        raise RuntimeError(
            f"La pagina ComingSoon riguarda la settimana {week_start}..{week_end}, "
            f"non contiene la data richiesta {requested_date}"
        )

    film_links = soup.find_all("a", href=FILM_LINK_HREF)

    records: List[WeeklyBoxOfficeRecord] = []
    seen_ranks = set()

    for a in film_links:
        entry_text = a.get_text("\n", strip=True)
        parents = []
        parent = a.parent
        while parent is not None and len(parents) < 3:
            parents.append(parent)
            parent = parent.parent

        # I campi si cercano prima nel testo del link; solo se la scheda li tiene fuori dal link
        # (vecchio layout) si ricorre al testo dei contenitori. Mai mescolare le due fonti: il
        # contenitore puo' includere altre card e un campo mancante verrebbe preso dalla card accanto.
        parent_text = "\n".join(part.get_text("\n", strip=True) for part in parents)
        combined_text = "\n".join([entry_text, parent_text])

        fields = extract_card_fields(entry_text)
        if fields is None and "Settimane:" not in entry_text:
            fields = extract_card_fields(combined_text)
        if fields is None:
            # Non è una riga di classifica completa (es. widget secondario,
            # sezione "film più attesi", box USA in $ invece che €, ecc.)
            continue

        rank_match = RANK_PATTERN.search(combined_text)
        title = (a.get("title") or a.get_text(" ", strip=True)).strip()

        if not rank_match or not title:
            continue

        rank_int = int(rank_match.group(1))
        if rank_int in seen_ranks:
            continue
        seen_ranks.add(rank_int)

        href = a.get("href", "")
        id_match = FILM_ID_FROM_HREF.search(href)
        source_url = href if href.startswith("http") else f"{COMINGSOON_ORIGIN}{href}"

        records.append(
            WeeklyBoxOfficeRecord(
                source_name="comingsoon",
                territory="IT",
                week_start=week_start,
                week_end=week_end,
                rank=rank_int,
                external_movie_title=title,
                distributor=" ".join(fields["distributor"].split()),
                weekly_gross=parse_euro(fields["weekend_gross"]) if "weekend_gross" in fields else None,
                total_gross=parse_euro(fields["total_gross"]),
                screen_count=parse_int(fields["screens"]),
                weeks_in_release=int(fields["weeks"]),
                weekend_admissions=parse_int(fields["weekend_admissions"]) if "weekend_admissions" in fields else None,
                total_admissions=parse_int(fields["total_admissions"]) if "total_admissions" in fields else None,
                movie_id=None,
                source_movie_id=id_match.group(1) if id_match else None,
                source_url=source_url,
            )
        )

    if not records and "Settimane:" in soup.get_text(" ", strip=True):
        # La pagina ha delle schede di classifica ma nessuna e' stata riconosciuta: ComingSoon ha
        # quasi certamente cambiato le etichette. Meglio un errore chiaro che una settimana vuota.
        raise RuntimeError(
            "Pagina ComingSoon con schede di classifica ma nessuna riconosciuta: formato cambiato? "
            f"Campi obbligatori: {', '.join(REQUIRED_FIELDS)} e incasso o spettatori del weekend"
        )

    records.sort(key=lambda r: r.rank)
    return records


def parse_comingsoon_weekly_boxoffice() -> List[WeeklyBoxOfficeRecord]:
    return parse_comingsoon_weekly_boxoffice_for_date()


@dataclass(frozen=True)
class FetchResult:
    """Pagina scaricata (URL + HTML grezzo) e record estratti da essa."""
    url: str
    html: str
    records: List[WeeklyBoxOfficeRecord]


def fetch_comingsoon_weekly_boxoffice(reference_date: Optional[date] = None) -> FetchResult:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0 Safari/537.36"
    }

    urls = [COMINGSOON_URL]
    if reference_date is not None:
        urls = [*urls, *build_archive_candidate_urls(reference_date)]

    last_error: Optional[Exception] = None
    for url in urls:
        try:
            response = requests.get(url, timeout=30, headers=headers)
            response.raise_for_status()
            records = parse_boxoffice_page(response.text, requested_date=reference_date)
            if records:
                return FetchResult(url=url, html=response.text, records=records)
        except (requests.RequestException, RuntimeError) as exc:
            last_error = exc
            continue

    if last_error is not None:
        raise RuntimeError(f"Impossibile recuperare i dati box office da ComingSoon: {last_error}")

    raise RuntimeError("Impossibile recuperare i dati box office da ComingSoon")


def parse_comingsoon_weekly_boxoffice_for_date(reference_date: Optional[date] = None) -> List[WeeklyBoxOfficeRecord]:
    return fetch_comingsoon_weekly_boxoffice(reference_date).records


if __name__ == "__main__":
    records = parse_comingsoon_weekly_boxoffice()

    print(f"Record trovati: {len(records)}")
    for record in records[:5]:
        print(record)