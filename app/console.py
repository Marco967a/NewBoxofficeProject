"""Impostazioni della console condivise dagli script."""
import sys


def ensure_utf8_output(*streams) -> None:
    """Imposta l'UTF-8 sull'output (stdout e stderr se non indicati altri flussi).

    La console di Windows usa cp1252 e fa fallire la print di titoli originali in cirillico, giapponese, ecc.
    (UnicodeEncodeError, per esempio in resolve_matches.py --review). I caratteri non rappresentabili sono sostituiti.
    Un flusso senza reconfigure() (output catturato, StringIO) resta com'e'.
    """
    for stream in streams or (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
