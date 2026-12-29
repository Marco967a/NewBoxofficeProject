"""Registra (o toglie) una settimana mancante e non recuperabile: l'health check la segnala come "nota".

    python scripts/mark_gap.py --week 2026-11-26 --reason "PC spento, nessuno snapshot Wayback"
    python scripts/mark_gap.py --list
    python scripts/mark_gap.py --remove 2026-11-26

--week e' il giovedi della settimana (week_start), come in weekly_box_office.
"""
import argparse
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.console import ensure_utf8_output
from app.db import get_connection


def _week(value: str) -> date:
    d = date.fromisoformat(value)
    if d.weekday() != 3:
        raise argparse.ArgumentTypeError(f"{value} non e' un giovedi: serve il week_start della settimana")
    return d


def main() -> None:
    ensure_utf8_output()
    parser = argparse.ArgumentParser(description="Buchi noti nello storico settimanale")
    parser.add_argument("--source-name", default="comingsoon")
    parser.add_argument("--territory", default="IT")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--week", type=_week, help="Giovedi della settimana da segnare")
    action.add_argument("--remove", type=_week, metavar="WEEK", help="Toglie la settimana dai buchi noti")
    action.add_argument("--list", action="store_true", help="Elenca i buchi noti")
    parser.add_argument("--reason", help="Motivo (obbligatorio con --week)")
    args = parser.parse_args()

    # Registrare/elencare basta il ruolo app; togliere un buco e' raro e richiede il ruolo owner (DELETE).
    with get_connection(role="owner" if args.remove else "app") as conn, conn.cursor() as cur:
        if args.list:
            cur.execute(
                "SELECT week_start, reason FROM known_gaps WHERE source_name = %s AND territory = %s ORDER BY 1",
                (args.source_name, args.territory),
            )
            for week_start, reason in cur.fetchall():
                print(f"{week_start}  {reason}")
        elif args.remove:
            cur.execute(
                "DELETE FROM known_gaps WHERE source_name = %s AND territory = %s AND week_start = %s",
                (args.source_name, args.territory, args.remove),
            )
            print(f"Rimossi {cur.rowcount} buchi noti")
        else:
            if not args.reason:
                raise SystemExit("--week richiede --reason")
            cur.execute(
                """
                INSERT INTO known_gaps (source_name, territory, week_start, reason) VALUES (%s, %s, %s, %s)
                ON CONFLICT (source_name, territory, week_start) DO NOTHING
                """,
                (args.source_name, args.territory, args.week, args.reason),
            )
            print(f"Buco noto registrato: {args.week}" if cur.rowcount else f"Gia' registrato: {args.week}")


if __name__ == "__main__":
    main()
