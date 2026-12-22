import copy
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.export_site_data import validate_payload

VALID = {
    "schema_version": 2,
    "metric": {"key": "weekend_gross", "label": "Incasso del weekend", "unit": "EUR"},
    "generated_at": "2026-09-22T19:31:28.975600+00:00",
    "source": "comingsoon",
    "territory": "IT",
    "currency": "EUR",
    "latest_week": "2026-09-17",
    "has_quality_warnings": False,
    "note": "nota",
    "weekly_trend": [{"week_start": "2026-09-17", "value": 6391944.0, "titles": 20}],
    "top_titles": [
        {"rank": 1, "title": "Film", "value": 1440852.0, "screen_count": 345},
        {"rank": 2, "title": "Altro", "value": 10.0, "screen_count": None},
    ],
}


class ValidatePayloadTests(unittest.TestCase):
    def test_valid_payload_has_no_problems(self) -> None:
        self.assertEqual(validate_payload(VALID), [])

    def test_missing_key_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        del payload["currency"]
        self.assertTrue(any(p.startswith("currency") for p in validate_payload(payload)))

    def test_empty_top_titles_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["top_titles"] = []
        self.assertTrue(any(p.startswith("top_titles") for p in validate_payload(payload)))

    def test_non_numeric_gross_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["top_titles"][0]["value"] = "1.000"
        self.assertTrue(any(p.startswith("top_titles[0]") for p in validate_payload(payload)))

    def test_admissions_metric_is_valid(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["metric"] = {"key": "weekend_admissions", "label": "Spettatori del weekend", "unit": "spettatori"}
        self.assertEqual(validate_payload(payload), [])

    def test_metric_with_wrong_unit_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["metric"] = {"key": "weekend_admissions", "label": "Spettatori", "unit": "EUR"}
        self.assertTrue(any(p.startswith("metric") for p in validate_payload(payload)))

    def test_old_schema_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["schema_version"] = 1
        self.assertTrue(any(p.startswith("schema_version") for p in validate_payload(payload)))

    def test_invalid_date_is_reported(self) -> None:
        payload = copy.deepcopy(VALID)
        payload["generated_at"] = "ieri"
        self.assertTrue(any(p.startswith("generated_at") for p in validate_payload(payload)))


if __name__ == "__main__":
    unittest.main()
