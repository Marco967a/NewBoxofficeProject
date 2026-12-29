import io
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import resolve_matches

TITLE = "Балканский рубеж"   # titolo originale reale di un candidato TMDB: il cirillico non esiste in cp1252


class Utf8OutputTests(unittest.TestCase):
    def _console(self) -> tuple[io.BytesIO, io.TextIOWrapper]:
        raw = io.BytesIO()
        return raw, io.TextIOWrapper(raw, encoding="cp1252")

    def test_cp1252_console_cannot_print_the_title(self) -> None:
        _, console = self._console()
        with self.assertRaises(UnicodeEncodeError):
            console.write(TITLE)
            console.flush()

    def test_utf8_output_makes_the_title_printable(self) -> None:
        raw, console = self._console()
        resolve_matches.utf8_output(console)
        console.write(TITLE)
        console.flush()
        self.assertEqual(raw.getvalue().decode("utf-8"), TITLE)

    def test_streams_without_reconfigure_are_left_alone(self) -> None:
        resolve_matches.utf8_output(io.StringIO())   # non deve sollevare eccezioni


if __name__ == "__main__":
    unittest.main()
