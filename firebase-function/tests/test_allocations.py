import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from flask import Flask, request
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functions"))
from allocations import compute_allocations, engine_inputs
from main import allocate_tournament
from models import Tournament
from referee_solver import _is_upgrade_group


def example():
    return json.loads((ROOT / "example.json").read_text(encoding="utf-8"))


def day_two():
    return json.loads((ROOT / "example-day2.json").read_text(encoding="utf-8"))


def compute(payload):
    with redirect_stdout(io.StringIO()):
        result = compute_allocations(Tournament.model_validate(payload))
    return json.loads(json.dumps(result, allow_nan=False))


class AllocationTests(unittest.TestCase):
    def test_low_game_badge_group_selection(self):
        payload = example()
        payload["referees"] = [
            {"id": "level3", "totalScore": 20, "badgeLevel": 3, "upgradeStatus": True},
            {"id": "level4", "totalScore": 20, "badgeLevel": 4, "upgradeStatus": True},
            {"id": "other4", "totalScore": 20, "badgeLevel": 4},
        ]
        for settings, expected in (({}, ["level3", "level4"]),
                                   ({"lowGameBadgeGroups": ["4*"]}, ["level4"]),
                                   ({"lowGameBadgeGroups": []}, [])):
            with self.subTest(settings=settings):
                data = engine_inputs(Tournament.model_validate(payload | {"settings": settings}))
                selected = [r["id"] for r in data["referees"] if _is_upgrade_group(r, data["settings"])]
                self.assertEqual(selected, expected)

    def test_completed_day_uses_replacement_and_observations(self):
        payload = day_two()
        result = compute(payload)
        self.assertTrue(result["validation"]["valid"], result)
        self.assertEqual([g["gameId"] for g in result["games"]], ["m2"])
        game = result["games"][0]
        self.assertEqual(set(game["refereeIds"]), {"r3", "r5", "r6"})
        self.assertNotIn("r2", game["waterCarrierIds"])
        self.assertEqual(game["observations"], [])
        self.assertEqual(compute(payload), result)
        payload["completedDays"][0]["games"][0]["observations"] = []
        self.assertIn("Must see", [v["category"] for v in compute(payload)["validation"]["violations"]])

    def test_carry_history_changes_only_eligible_future_duties(self):
        payload = day_two()
        payload["options"]["includeCoaches"] = False
        payload["games"][1]["pinnedRefereeIds"] = ["r3", "r5", "r6"]
        payload["referees"].extend([{"id": "r7", "totalScore": 18},
                                    {"id": "r8", "totalScore": 18, "unavailableDays": [2]}])
        past = payload["completedDays"][0]["games"][0]
        past["refereeIds"] = ["r3", "r5", "r6"]
        past["waterCarrierIds"] = []
        first = compute(payload)["games"][0]
        past["waterCarrierIds"] = list(first["waterCarrierIds"])
        second = compute(payload)["games"][0]
        self.assertEqual(first["refereeIds"], second["refereeIds"])
        self.assertEqual(len(set(second["waterCarrierIds"])), 2)
        self.assertEqual(len(set(first["waterCarrierIds"]) & set(second["waterCarrierIds"])), 1)
        self.assertFalse(set(second["waterCarrierIds"]) & {"r2", "r3", "r5", "r6", "r8"})

    def test_multiple_completed_days_and_end_of_tournament(self):
        payload = day_two()
        actual = compute(payload)["games"][0]
        payload["completedDays"].append({"day": 2, "games": [actual]})
        self.assertEqual(compute(payload), {"schemaVersion": 1, "games": [],
                                            "validation": {"valid": True, "violations": [], "warnings": []}})
        payload["games"].append(dict(payload["games"][-1], id="m3", day=3))
        self.assertEqual([g["gameId"] for g in compute(payload)["games"]], ["m3"])

    def test_invalid_completed_days(self):
        past = day_two()["completedDays"][0]["games"][0]
        cases = [
            [{"day": 1, "games": []}], [{"day": 1, "games": [past]}] * 2,
            [{"day": 1, "games": [past, past]}], [{"day": 1, "games": [dict(past, gameId="m2")]}],
            [{"day": 1, "games": [dict(past, refereeIds=["unknown"])]}],
            [{"day": 1, "games": [dict(past, waterCarrierIds=["r4"])]}],
            [{"day": 1, "games": [dict(past, observations=[{"coachId": "unknown"}])]}],
        ]
        for records in cases:
            with self.subTest(records=records), self.assertRaises(ValidationError):
                Tournament.model_validate(day_two() | {"completedDays": records})

    def test_independent_options(self):
        for coaches in (False, True):
            for water in (False, True):
                with self.subTest(coaches=coaches, water=water):
                    payload = example()
                    payload["options"] = {"includeCoaches": coaches, "includeWaterCarriers": water}
                    result = compute(payload)
                    game = result["games"][0]
                    self.assertTrue(result["validation"]["valid"], result)
                    self.assertEqual(len(game["refereeIds"]), 3)
                    self.assertEqual("observations" in game, coaches)
                    self.assertEqual("waterCarrierIds" in game, water)
                    if coaches:
                        self.assertEqual(game["observations"][0]["coachId"], "c1")
                    if water:
                        self.assertEqual(len(set(game["waterCarrierIds"]) - set(game["refereeIds"])), 2)

    def test_full_games_by_default_half_games_opt_in(self):
        payload = example()
        payload["options"] = {"includeCoaches": True}
        result = compute(payload)
        observations = [o for g in result["games"] for o in g.get("observations", [])]
        self.assertTrue(observations)
        self.assertFalse(any(o["partialGame"] for o in observations))
        payload["settings"] = dict(payload.get("settings") or {}, halfGames=True)
        self.assertTrue(compute(payload)["validation"]["valid"])

    def test_default_and_pins_with_overlapping_ids(self):
        payload = example()
        del payload["options"], payload["coaches"]
        payload["referees"][4]["id"] = "r"
        payload["games"][0]["pinnedRefereeIds"] = ["r"]
        result = compute(payload)
        self.assertIn("r", result["games"][0]["refereeIds"])
        self.assertEqual(set(result["games"][0]), {"gameId", "refereeIds"})

    def test_empty_crew_is_reported(self):
        payload = example()
        for ref in payload["referees"]:
            ref["unavailableDays"] = [1]
        result = compute(payload)
        self.assertFalse(result["validation"]["valid"])
        self.assertEqual(result["games"][0]["refereeIds"], [])
        self.assertEqual(result["games"][0]["waterCarrierIds"], [])
        self.assertTrue(any(v.get("gameId") == "m1" for v in result["validation"]["violations"]))

    def test_unavailable_and_carry_before_refereeing(self):
        payload = example()
        payload["games"].append(dict(payload["games"][0], id="m2", slot="10:00"))
        payload["referees"] += [{"id": f"r{i}", "totalScore": 22} for i in range(6, 12)]
        payload["referees"][0]["unavailableSlots"] = [{"day": 1, "slot": "09:00"}]
        first, second = compute(payload)["games"]
        self.assertNotIn("r1", first["refereeIds"] + first["waterCarrierIds"])
        self.assertFalse(set(first["waterCarrierIds"]) & set(second["refereeIds"]))

    def test_invalid_contracts(self):
        for changes in ({"schemaVersion": True}, {"options": {"includeCoaches": "yes"}},
                        {"games": []}, {"extra": 0},
                        {"settings": {"lowGameBadgeGroups": "3*,4*"}},
                        {"settings": {"lowGameBadgeGroups": ["4"]}}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                Tournament.model_validate(example() | changes)
        payload = example()
        payload["games"][0]["pinnedRefereeIds"] = ["unknown"]
        with self.assertRaises(ValidationError):
            Tournament.model_validate(payload)

    def test_zones_and_mandatory_observations(self):
        payload = example()
        payload["zones"] = {"fields": {"Nord": [1], "Sud": [2]},
                            "travelMinutes": {"Nord": {"Sud": 12}}}
        payload["coaches"][0]["mustSeeRefereeIds"] = ["r5"]
        result = compute(payload)
        self.assertIn("Must see", [v["category"] for v in result["validation"]["violations"]])
        payload["zones"]["travelMinutes"]["Sud"] = {"Nord": 11}
        with self.assertRaises(ValidationError):
            Tournament.model_validate(payload)

    def test_callable_envelope_and_authentication(self):
        app = Flask(__name__)

        @app.post("/")
        def call():
            return allocate_tournament(request)

        client = app.test_client()
        self.assertEqual(client.post("/", json={"data": example()}).status_code, 401)
        with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "sample-user"}):
            headers = {"Authorization": "Bearer test-token"}
            invalid = client.post("/", headers=headers, json={"data": {}})
            self.assertEqual(invalid.status_code, 400)
            self.assertIn("details", invalid.json["error"])
            with redirect_stdout(io.StringIO()):
                ok = client.post("/", headers=headers, json={"data": example()})
            self.assertEqual(ok.status_code, 200, ok.json)
            self.assertTrue(ok.json["result"]["validation"]["valid"])
