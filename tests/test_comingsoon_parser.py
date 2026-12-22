import unittest
from datetime import date
from pathlib import Path

from app.parsers.comingsoon_parser import (
    build_archive_candidate_urls,
    parse_boxoffice_page,
)


class ComingSoonParserArchiveUrlTests(unittest.TestCase):
    def test_build_archive_candidate_urls_includes_common_patterns(self) -> None:
        urls = build_archive_candidate_urls(date(2024, 2, 15))

        self.assertTrue(urls)
        self.assertIn("https://www.comingsoon.it/cinema/boxoffice/2024/02/15/", urls)
        self.assertIn("https://www.comingsoon.it/cinema/boxoffice/2024-02-15/", urls)
        self.assertIn("https://www.comingsoon.it/cinema/boxoffice/?date=2024-02-15", urls)
        self.assertIn("https://www.comingsoon.it/cinema/boxoffice/?year=2024&month=02&day=15", urls)

    def test_parse_boxoffice_page_extracts_records_from_html(self) -> None:
        html = """
        <html><body>
        <div>dal 2 febbraio 2024 al 8 febbraio 2024</div>
        <a href="/film/film-test/123/scheda/" title="Film Test">
            1 Film Test
        </a>
        <div>
            Settimane: 4 Distribuzione: Warner Bros. Inc. weekend: €1.234.567 Schermi: 600 Inc. totale: €2.345.678
        </div>
        </body></html>
        """

        records = parse_boxoffice_page(html)

        self.assertEqual(1, len(records))
        self.assertEqual("Film Test", records[0].external_movie_title)
        self.assertEqual(date(2024, 2, 2), records[0].week_start)
        self.assertEqual(date(2024, 2, 8), records[0].week_end)
        self.assertEqual(1234567.0, records[0].weekly_gross)
        self.assertEqual(2345678.0, records[0].total_gross)
        self.assertEqual(4, records[0].weeks_in_release)

    PAGE = """
    <html><body>
    <div>dal 2 febbraio 2024 al 8 febbraio 2024</div>
    <a href="/film/film-test/123/scheda/" title="Film Test">1 Film Test</a>
    <div>Settimane: 4 Distribuzione: Warner Bros. Inc. weekend: €1.234.567 Schermi: 600 Inc. totale: €2.345.678</div>
    </body></html>
    """

    def test_parser_captures_comingsoon_film_id_and_url(self) -> None:
        records = parse_boxoffice_page(self.PAGE)

        self.assertEqual("123", records[0].source_movie_id)
        self.assertEqual("https://www.comingsoon.it/film/film-test/123/scheda/", records[0].source_url)

    def test_requested_date_inside_page_week_keeps_real_week(self) -> None:
        records = parse_boxoffice_page(self.PAGE, requested_date=date(2024, 2, 5))

        self.assertEqual(date(2024, 2, 2), records[0].week_start)
        self.assertEqual(date(2024, 2, 8), records[0].week_end)

    def test_requested_date_outside_page_week_is_rejected_not_relabelled(self) -> None:
        # ComingSoon ignora i parametri data e serve sempre la classifica corrente:
        # rietichettarla creerebbe settimane false.
        with self.assertRaises(RuntimeError):
            parse_boxoffice_page(self.PAGE, requested_date=date(2023, 1, 1))

    def test_page_without_week_range_is_rejected_even_with_requested_date(self) -> None:
        with self.assertRaises(RuntimeError):
            parse_boxoffice_page("<html><body>niente</body></html>", requested_date=date(2024, 2, 5))


FIXTURES = Path(__file__).parent / "fixtures"


class ComingSoonParserNewFormatTests(unittest.TestCase):
    """Dal dicembre 2026 le schede hanno gli spettatori del weekend al posto dell'incasso in euro."""

    @classmethod
    def setUpClass(cls) -> None:
        html = (FIXTURES / "comingsoon_boxoffice_2026-12-17.html").read_text(encoding="utf-8")
        cls.records = parse_boxoffice_page(html)

    def test_week_and_rows_from_real_page(self) -> None:
        self.assertEqual([1, 2, 3, 4], [r.rank for r in self.records])
        self.assertEqual({(date(2026, 12, 17), date(2026, 12, 20))}, {(r.week_start, r.week_end) for r in self.records})

    def test_each_card_keeps_its_own_values(self) -> None:
        first, second = self.records[0], self.records[1]
        self.assertEqual("Avengers: Doomsday", first.external_movie_title)
        self.assertEqual("62160", first.source_movie_id)
        self.assertEqual(1, first.weeks_in_release)
        self.assertEqual("The Walt Disney Company Italia", first.distributor)
        self.assertEqual(560, first.screen_count)
        self.assertEqual(15925870.0, first.total_gross)
        self.assertEqual(1282224, first.weekend_admissions)
        self.assertEqual(1775708, first.total_admissions)
        self.assertEqual("Warner Bros.", second.distributor)
        self.assertEqual(443, second.screen_count)
        self.assertEqual(256314, second.weekend_admissions)

    def test_weekend_gross_is_missing_not_invented(self) -> None:
        self.assertTrue(all(r.weekly_gross is None for r in self.records))

    def test_old_format_has_no_admissions(self) -> None:
        old = ComingSoonParserArchiveUrlTests.PAGE
        record = parse_boxoffice_page(old)[0]
        self.assertEqual(1234567.0, record.weekly_gross)
        self.assertIsNone(record.weekend_admissions)
        self.assertIsNone(record.total_admissions)

    def test_card_missing_a_field_does_not_borrow_it_from_the_next_card(self) -> None:
        html = """<html><body><p>dal 17 al 20 dicembre 2026</p><div>
        <a href="/film/a/1/scheda/" title="A">1 A Settimane: 1 Distribuzione: X Spett. Weekend: 10 Schermi: 5 Inc. Totale: \u20ac 100</a>
        <a href="/film/b/2/scheda/" title="B">2 B Settimane: 2 Distribuzione: Y Schermi: 7 Inc. Totale: \u20ac 200</a>
        </div></body></html>"""

        records = parse_boxoffice_page(html)

        self.assertEqual(["A"], [r.external_movie_title for r in records])

    def test_unrecognised_cards_raise_a_clear_error(self) -> None:
        html = """<html><body><p>dal 17 al 20 dicembre 2026</p>
        <a href="/film/a/1/scheda/" title="A">1 A Settimane: 1 Distribuzione: X Visite: 10 Schermi: 5</a></body></html>"""

        with self.assertRaisesRegex(RuntimeError, "formato cambiato"):
            parse_boxoffice_page(html)


if __name__ == "__main__":
    unittest.main()
