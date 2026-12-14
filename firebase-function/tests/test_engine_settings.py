import io
from contextlib import redirect_stdout
from datetime import time
import unittest

from test_allocations import compute, day_two, engine_inputs, example, Tournament
from coaching_solver import coach_available_at, coach_remote_at, solve_coaching
from pydantic import ValidationError
from referee_solver import solve
from zones import tier, travel_minutes


class EngineSettingsTests(unittest.TestCase):
    def test_scoring_conversion_and_pool_order(self):
        p = example()
        p["referees"] = [
            {"id": "!?", "badgeCode": "au", "totalScore": 19, "previousFitnessBonus": 2, "rankDays": [1]},
            {"id": "é", "totalScore": 17, "rankDays": [1], "randomNumber": -3.25},
            {"id": "x", "totalScore": 23, "previousFitnessBonus": 3, "rankDays": [1]}]
        p["badgeConversion"] = {"codePoints": {"AU": 18}, "levelPoints": {"2": 10, "3": 20}}
        p["fitnessDistances"] = {"!?": 2200, "é": 2800}
        p["settings"] = {"rankPoolByDay": {"1": 0, "3": 1}, "spreadProtectObserved": True}
        with redirect_stdout(io.StringIO()):
            data = engine_inputs(Tournament.model_validate(p))
        a, b, c = data["referees"]
        self.assertEqual([r["total_score"] for r in (a, b, c)], [18, 23, 20])
        self.assertEqual((a["badge_level"], b["random_number"]), (3, -3.25))
        self.assertEqual([r["rank_days"] for r in (a, b, c)], [{1}, {1, 3}, {1}])
        self.assertTrue(data["settings"]["spread_protect_observed"])
        p["referees"][2].pop("rankDays")
        p["referees"][2]["rankable"] = True
        del p["fitnessDistances"]
        self.assertEqual(engine_inputs(Tournament.model_validate(p))["referees"][2]["rank_days"], set(range(1, 6)))

    def test_condition_records_and_caps(self):
        p = example()
        p["referees"][0]["dailyCaps"] = {"1": 1}
        p["conditionReport"] = [
            {"refereeId": "r1", "day": 1, "status": "Restricted - reduce load"},
            {"refereeId": "r2", "day": 1, "detail": "avoid the first slot"},
            {"refereeId": "r3", "day": 1, "status": "Unavailable - injury"},
            {"refereeId": "r4", "day": 1, "status": "Needs physio / medical"}]
        data = engine_inputs(Tournament.model_validate(p))
        self.assertEqual(data["referees"][0]["daily_cap_map"], {1: 1})
        result = compute(p)
        game = result["games"][0]
        self.assertFalse({"r2", "r3"} & set(game["refereeIds"] + game["waterCarrierIds"]))
        self.assertTrue(any("r4" in w["message"] for w in result["validation"]["warnings"]))

    def test_coach_windows_focus_rules_and_zones(self):
        p = example()
        p["settings"] = {"dayFocus": {"1": ["assessing"]}}
        p["zones"] = {"fields": {"N": [1], "S": [2]}, "withinZone": 1.5, "gapMinutes": 0,
                      "greenLateMax": 0, "amberLateMax": 1.5}
        p["coaches"][0].update(initials="AB", ranking=False, focus=[], remote=True,
                               unavailableBefore={"1": "09:30"}, unavailableAfter={"1": "18:00"},
                               remoteDays=[2], dayOnsiteFrom={"2": "12:00"}, remoteFrom={"3": "15:00"},
                               onsiteFrom={"day": 1, "slot": "10:00"}, daySpecs={"2": ["Ranking Lead"]},
                               leadDays=[3], dayFocus={"1": ["mentoring"]}, mentorFirstFromDay=3,
                               ruleCohorts=["3* Upgrade"])
        p["coachingRules"] = [{"cohort": "2* Upgrade", "coaches": ["ab"]}, {"cohort": "4*", "minLevel": 4}]
        data = engine_inputs(Tournament.model_validate(p))
        c = data["coaches"][0]
        self.assertEqual(c["rule_cohorts"], ["3* Upgrade", "2* Upgrade", "4* Upgrade"])
        self.assertEqual((c["lead_days"], c["day_focus"], c["mentor_first_from_day"]), ({2, 3}, {1: ["mentoring"]}, 3))
        self.assertEqual(data["settings"]["day_focus"], {1: ["assessing"]})
        self.assertEqual([coach_available_at(c, 1, t) for t in (time(9), time(9,30), time(18))],
                         [False, True, False])
        self.assertEqual([coach_remote_at(c, d, t) for d,t in [(1,time(10)), (2,time(11)), (2,time(12)), (3,time(15))]],
                         [False, True, False, True])
        self.assertEqual(tier(data["zones"], 1, 2), "amber")
        self.assertEqual(travel_minutes(data["zones"], 1, 99), 0)
        self.assertEqual(compute(p)["games"][0]["observations"], [])

    def test_sparse_locks_held_and_finals(self):
        p = day_two()
        p["options"].update(includeCoaches=False, singleCarrierDays=[1], finalsMode="on")
        p["settings"] = {"lockDays": [2]}
        p["completedDays"].append({"day": 2, "games": [{"gameId": "m2", "refereeIds": []}]})
        for r in p["referees"][:3]:
            r["goldMedalTeam"] = 1
        p["games"][0].update(goldMedalOrder=1, team1=None, pinnedRefereeIds=["r4"])
        p["games"][1].update(goldMedalOrder=1)
        p["games"].append(dict(p["games"][0], id="m3", day=3))
        p["options"]["heldDays"] = [3]
        for rounds in (0, 1, 2):
            p["options"]["finalsNonGoldRounds"] = rounds
            result = compute(p)
            self.assertEqual([r["gameId"] for r in result["games"]], ["m1"])
            g = result["games"][0]
            self.assertEqual(g["refereeIds"], ["r1", "r2", "r3"])
            self.assertEqual(len(g["waterCarrierIds"]), 1)
            self.assertIn("Forced referee", {v["category"] for v in result["validation"]["violations"]})
        p["options"]["protectFinalsCrews"] = False
        self.assertIn("r4", compute(p)["games"][0]["refereeIds"])
        p["options"]["finalsMode"] = "off"
        self.assertEqual(compute(p)["games"], [])

    def test_rounds_change_nongold_crews_and_carrier_modes(self):
        p = example()
        p["options"].update(includeCoaches=False, singleCarrierDays=[1])
        p["referees"] += [{"id": f"r{i}", "totalScore": 20} for i in range(6, 12)]
        for r in p["referees"][:3]:
            r["goldMedalTeam"] = 1
        base = p["games"][0]
        p["games"] = [dict(base, id=str(i), slot=f"{9+i:02}:00", gameTotal=50+i) for i in range(4)]
        p["games"][0]["goldMedalOrder"] = 1
        p["games"].append(dict(base, day=2))
        team = {"r1", "r2", "r3"}
        for rounds in (0, 1):
            p["options"]["finalsNonGoldRounds"] = rounds
            games = compute(p)["games"]
            self.assertEqual(set(games[0]["refereeIds"]), team)
            self.assertEqual(bool(team & set(games[3]["refereeIds"])), bool(rounds))
            singles = [r for g in games[:4] for r in g["waterCarrierIds"]]
            self.assertEqual(len(set(singles)), 4)
            self.assertEqual(len(games[-1]["waterCarrierIds"]), 2)

    def test_direct_pipeline_matches_shared_entry_points(self):
        p = example()
        p["options"].update(refereePipeline="direct", coachingPlanner="fullGame")
        p["games"][0]["gameTotal"] = None
        p["referees"][0]["totalScore"] = None
        data = engine_inputs(Tournament.model_validate(p))
        with redirect_stdout(io.StringIO()):
            refs = solve(data)
            observations = solve_coaching(data, refs)
        game = compute(p)["games"][0]
        self.assertEqual(game["refereeIds"], sorted(a["ref"]["id"] for a in refs))
        self.assertEqual([a["coachId"] for a in game["observations"]], [a["coach"]["name"] for a in observations])
        self.assertIn(game["observations"][0]["observedRefereeId"], game["refereeIds"])

    def test_invalid_engine_settings(self):
        for changes in ({"settings": {"lockDays": [2]}}, {"settings": {"dayFocus": {"6": ["ranking"]}}},
                        {"fitnessDistances": {"missing": 3}}, {"options": {"finalsMode": "yes"}},
                        {"options": {"coverageIterations": -1}}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                Tournament.model_validate(example() | changes)
