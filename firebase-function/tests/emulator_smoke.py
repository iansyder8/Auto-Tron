"""Run via firebase emulators:exec with the demo-auto-tron project."""
import json
from pathlib import Path
from urllib.request import Request, urlopen


def post(url, body, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=json.dumps(body).encode(), headers=headers)
    with urlopen(request, timeout=60) as response:
        return json.load(response)


if __name__ == "__main__":
    token = post("http://127.0.0.1:9099/identitytoolkit.googleapis.com/v1/accounts:signUp?key=demo",
                 {"returnSecureToken": True})["idToken"]
    tournament = json.loads((Path(__file__).resolve().parents[1] / "example.json").read_text())
    url = "http://127.0.0.1:5001/demo-auto-tron/europe-west1/allocate_tournament"
    result = post(url, {"data": tournament}, token)["result"]
    game = result["games"][0]
    assert result["validation"]["valid"], result
    assert len(game["refereeIds"]) == 3 and len(game["waterCarrierIds"]) == 2, game
    assert game["observations"][0]["coachId"] == "c1", game
    print("OK: authenticated callable, referees, coaching and water carriers.")
    day_two = json.loads((Path(__file__).resolve().parents[1] / "example-day2.json").read_text())
    replanned = post(url, {"data": day_two}, token)["result"]
    assert [g["gameId"] for g in replanned["games"]] == ["m2"], replanned
    assert replanned["validation"]["valid"], replanned
    assert "r2" not in replanned["games"][0]["refereeIds"] + replanned["games"][0]["waterCarrierIds"]
    print("OK: completed day preserved, replacement credited and new absence respected.")
    tournament["games"][0].update(goldMedalOrder=1, team1=None)
    for r in tournament["referees"][:3]:
        r["goldMedalTeam"] = 1
    tournament["options"].update(finalsMode="on", singleCarrierDays=[1])
    tournament["fitnessDistances"] = {"r1": 2800, "r2": 2600}
    tournament["coaches"][0]["unavailableBefore"] = {"1": "12:00"}
    final = post(url, {"data": tournament}, token)["result"]
    game = final["games"][0]
    assert game["refereeIds"] == ["r1", "r2", "r3"] and game["observations"] == [], final
    assert len(game["waterCarrierIds"]) == 1 and final["validation"]["valid"], final
    print("OK: finals nominations, Cooper scores, a time window and single-carrier optimization.")
