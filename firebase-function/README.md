# Tournament allocation API

`allocate_tournament` is an HTTPS callable Firebase function written in Python 3.13 and configured for `europe-west1`. Each call takes a tournament and returns a schedule as JSON. The caller must be signed in with Firebase Authentication. The function computes the schedule in memory without reading or writing Firestore documents.

## Call the function


Once the user has signed in, pass the tournament object directly to the Firebase client SDK. The SDK adds the ID token and wraps the payload for the callable protocol.

```javascript
import { getFunctions, httpsCallable } from "firebase/functions";

const functions = getFunctions(app, "europe-west1");
const allocate = httpsCallable(functions, "allocate_tournament", { timeout: 540_000 });
const { data: schedule } = await allocate(tournament);

if (schedule.validation.valid) {
  displaySchedule(schedule.games);
} else {
  displayScheduleForReview(schedule.games, schedule.validation.violations);
}
```

For a direct HTTP call, send a `POST` with `Content-Type: application/json`, `Authorization: Bearer <Firebase ID token>` and the body `{"data": <tournament>}`. A successful HTTP response contains `{"result": <schedule>}`. When using the client SDK, read the schedule from `result.data`. [Firebase callable protocol](https://firebase.google.com/docs/functions/callable-reference)

## JSON input, version 1

For referee assignments alone, the three required fields are `schemaVersion`, `games` and `referees`. For a complete request with coaching and water carriers enabled, see [example.json](example.json).

| Top-level field | Type | Requirement and meaning |
|---|---|---|
| `schemaVersion` | integer | Required. Must be `1`. |
| `games` | array of games | Required. At least one game. |
| `completedDays` | array of completed days | Defaults to `[]`. Send actual assignments for all closed days on every replan. The response contains only games on open days. See [Daily replanning](#daily-replanning). |
| `referees` | array of referees | Required. At least one referee. Water carriers are selected from this list. |
| `coaches` | array of coaches | Defaults to `[]`. Supply at least one coach when `includeCoaches` is enabled. |
| `options` | object | Defaults to `{}`. Selects roles, finals, carrier mode and calculation passes. See [Calculation options](#calculation-options). |
| `settings` | object | Solver settings, described below. Defaults to `{}`. |
| `zones` | object or `null` | Optional travel settings. By default, the engine treats every field as reachable. |
| `badgeConversion` | object or `null` | Optional foreign-badge points table. See [Score and availability inputs](#score-and-availability-inputs). |
| `fitnessDistances` | object or `null` | Latest Cooper distance per referee ID, in one common unit. Omit to use the submitted scores as supplied. |
| `conditionReport` | array | Availability and reduced-load reports, keyed by referee ID and day. |
| `coachingRules` | array | Standing cohort assignments selected by coach ID, initials or minimum level. See [Coach](#coach). |

Use stable application IDs. Each ID must be a nonempty, case-sensitive string and must be unique within its list. Text strings cannot start or end with whitespace. Numbers must be finite. Use the JSON booleans `true` and `false`. The function rejects unknown keys at every level. Omitted optional arrays default to `[]`.

### Game

| Field | Type | Requirement and meaning |
|---|---|---|
| `id` | string | Required. Returned as `gameId` in the output. |
| `day` | integer from 1 to 5 | Required. Tournament day number. |
| `slot` | `HH:MM` string | Required. Local time on a 24-hour clock, with a leading zero when needed, e.g. `"09:05"`. |
| `field` | integer ≥ 1 | Required. Field number. Each combination of day, time and field must be unique. |
| `division` | string | Required. Division code. The engine recognizes `"MO"`, `"WO"` and `"XO"` as Open divisions. |
| `team1`, `team2` | strings or `null` | Team IDs or codes used for conflicts and team exposure. Omitted, empty or null means unresolved. An unresolved gold game can put its entire day on hold. |
| `gameTotal` | number ≥ 0 or `null` | Required key. Target difficulty on the scale of the crew's combined scores. Use `null` for an unknown target. |
| `gameType` | string | Stage label, default `"Pool"`. Use `"Gold Medal"` for a medal final. |
| `goldMedalOrder` | integer ≥ 1 or `null` | Gold match assigned to the nominated team of this ordinal. Also identifies the match as gold. Defaults to `null`. |
| `pinnedRefereeIds` | array of 0 to 3 IDs | On open days, referees to assign after the initial calculation. Each ID must exist. A referee can be pinned only once per time slot. Check the returned violations if a pin conflicts with a rule. On completed days, the actual crew supersedes these pins. |

The engine measures referee rest and water-carrier availability in schedule slots. Send all games in a single call so it can balance workloads across fields and days.

### Referee

| Field | Type | Requirement and meaning |
|---|---|---|
| `id` | string | Required. Used in assignments, pins and observations. |
| `totalScore` | number ≥ 0 or `null` | Required key. Submitted score including any previous fitness bonus. A null score is unknown and receives no fitness adjustment. |
| `display` | string or `null` | Optional exact workbook referee display, including badge prefix, for rules that inspect it. Defaults to a prefix built from the badge, senior and upgrade fields followed by ` - ` and the ID. Effective display names must be unique. Output always uses IDs. |
| `randomNumber` | number, default `0` | Numeric referee ordering and tie-break value from the workbook. Use the same values and input order to reproduce ties. |
| `badgeCode` | string or `null` | Foreign badge code for conversion when the numeric badge level is absent. |
| `previousFitnessBonus` | number ≥ 0, default `0` | Amount already included in `totalScore` to replace when refreshing fitness. |
| `goldMedalTeam` | integer ≥ 1 or `null` | Finals crew ordinal. Give the same ordinal to the three nominated referees. |
| `dailyCaps` | day-to-integer map, default `{}` | Positive maximum games for this referee on each specified day. Can lower the engine's usual cap. For zero games use `unavailableDays`. |
| `badgeLevel` | integer ≥ 1 or `null` | Referee badge level. Used to build crews and select referees for observation. Defaults to `null`. |
| `seniorOrOpen` | `"S"`, `"O"` or `null` | `S` means Senior and `O` means Open. The engine uses its Open convention when no value is supplied. |
| `upgradeStatus`, `enhanced` | booleans | Whether the referee is an upgrade candidate and whether they receive enhanced coaching, respectively. Both default to `false`. |
| `rankable`, `rankDays` | boolean, array of days | By default the referee has no ranking days. With `rankable: true` alone, all five days are eligible. Explicit `rankDays` specifies the initial set; any listed day makes the referee rankable. Use `rankable: true, rankDays: []` for a candidate whose days are assigned solely through `rankPoolByDay`. |
| `unavailableDays` | array of day numbers from 1 to 5 | Full days when the referee is unavailable. |
| `unavailableSlots` | array of objects | Individual slots when the referee is unavailable. Each object requires both `day` and `slot`, e.g. `{"day": 1, "slot": "09:00"}`. |
| `noBelow`, `noAbove` | numbers ≥ 0 or `null` | Inclusive lower and upper limits on `gameTotal`. Each defaults to `null`. If both are set, `noBelow ≤ noAbove`. |
| `hardConflicts`, `softConflicts` | arrays of conflicts | Teams to exclude or preferably avoid, respectively. Each conflict requires a `team` string and accepts an optional `division` string or `null`. |

For example, `{"team": "ENG", "division": "MO"}` applies a conflict in the MO division. Omit `division` to cover all divisions. The engine recognizes national codes within squad codes such as `ENG20`. For club teams, use the same codes in the game and conflict records.

### Score and availability inputs

* **Badge conversion.** For example, `"badgeConversion": {"codePoints": {"AU2": 18}, "levelPoints": {"2": 10, "3": 20}}` converts `"badgeCode": "AU2"` to level 3. The code lookup ignores case. The nearest numeric points value wins, with the first listed level winning a tie. A supplied numeric `badgeLevel` takes precedence. An unknown code leaves the level unset.
* **Fitness.** Send the latest result for each participating referee, e.g. `"fitnessDistances": {"r1": 2800, "r2": 2600}`. Values must be nonnegative and may be in metres or kilometres as long as all use the same unit. The original Cooper calculation scales the shortest distance to 1 point and the longest to 6. Equal distances all earn 1 point. The revised score is `totalScore - previousFitnessBonus + newBonus`. A referee missing from a supplied map earns zero new points. An empty map removes all previous bonuses. Omitting the map or sending `null` skips the refresh.
* **Condition reports.** A record takes `refereeId` and `day`, plus `status` (default `"Fit"`) and `detail` (default `""`). For example, `{"refereeId":"r4","day":2,"status":"Restricted - reduce load","detail":"first two slots"}` blocks the first two scheduled times across all fields. The engine also recognizes explicit times. A restriction without matching slots caps the day at two games. An explicit lower `dailyCaps` value still applies. `"Not attending today"`, `"Unavailable"`, `"Unavailable - injury"` and `"Unavailable - illness"` block the day. The engine also reads availability notes such as `"avoid the first slot"` or `"needs to leave at 16:00"` on a Fit record. Medical follow-up and unrecognized statuses appear in `validation.warnings` on a scheduling run. Full-day and slot exclusions accumulate across records.

### Coach

| Field | Type | Requirement and meaning |
|---|---|---|
| `id` | string | Required. Coach ID returned in observations. |
| `level` | integer ≥ 1 | Required. Coaching level, used in decisions such as mentoring assignments. |
| `ranking`, `developing`, `panelChair`, `remote` | booleans | Whether the coach ranks referees, is a developing coach, chairs the panel or works remotely, respectively. Each defaults to `false`. |
| `minSeniorFrac` | number from 0 to 1 | Target fraction of a developing coach’s observations to carry out alongside a senior coach. Defaults to `0`. |
| `upgradeVoting` | array of integers ≥ 1 | **Target** levels the coach can vote on. For example, `[4]` allows the coach to assess an upgrade from level 3 to level 4. |
| `focus` | array of 0 to 3 strings | Priorities, highest first. Recognized labels include `"Ranking"`, `"Coach Coaches"`, `"3* Upgrade"` and `"2,3"`. Unrecognized labels have no effect on priorities. |
| `unavailableDays` | array of day numbers from 1 to 5 | Full days when the coach is unavailable. |
| `restrictedPitches` | array of integers ≥ 1 | Fields a remote coach can observe by video. An empty array means all fields. |
| `mustSeeRefereeIds` | array of IDs | Referees this coach must observe at least once. Each ID must exist in `referees`. Unmet requirements appear in `validation.violations`. |
| `initials` | string or `null` | Alternate selector in `coachingRules`. Use unique initials when selecting by initials. |
| `ruleCohorts` | array of labels or `null` | Standing cohorts added to the per-day labels. Omitted or null inherits `focus` for compatibility. Send `[]` to keep overall focus separate from standing cohorts, as in the workbook. |
| `daySpecs` | day-to-array map | Per-day role or cohort labels, e.g. `{"1":["Ranking Lead"],"3":["Coach Coaches","3* Upgrade"]}`. |
| `leadDays` | array of days | Explicit ranking-lead days, combined with days labelled `Ranking Lead` in `daySpecs`. Lead days enable ranking and the lead's partial-game sweep. |
| `dayFocus` | day-to-array map | Soft purpose priorities for this coach. A nonempty entry overrides `settings.dayFocus` on that day. Both use the same four purpose tokens below. |
| `mentorFirstFromDay` | day or `null` | Starting day for converting redundant ranking observations into mentoring, when the half-game planner finds a suitable developing coach. |
| `unavailableBefore`, `unavailableAfter` | day-to-time maps | For `{"2":"10:00"}`, the first field blocks slots **before** 10:00 and the second blocks slots **at or after** 10:00. They can define both ends of an availability window. |
| `remoteDays` | array of days | Full days of video observation. Pitch restrictions apply while remote. |
| `dayOnsiteFrom`, `remoteFrom` | day-to-time maps | Switch from remote to on-site, or on-site to remote, at the specified time on that day. |
| `onsiteFrom` | slot object or `null` | Tournament-wide end of the coach's default remote period, e.g. `{"day":3,"slot":"14:00"}`. |

Day maps use JSON string keys `"1"` through `"5"`. Times use local `HH:MM`. Optional maps default to `{}` unless their table specifies otherwise. A full-day absence prevents an observation under any remote setting. For remote status the engine checks the day's `dayOnsiteFrom`, then `remoteFrom`, then `remoteDays`, then the tournament-wide `remote` and `onsiteFrom`.

Each `coachingRules` entry requires a `cohort` such as `"Ranking"` or `"3* Upgrade"`. Optional `coaches` (default `[]`) selects IDs or initials, case-insensitively. Optional `minLevel` (positive integer or null) also selects every coach at or above that level. The two selectors are additive. For example, `{"cohort":"3* Upgrade","coaches":["AB"],"minLevel":5}` assigns the cohort to AB and every level-5-or-higher coach. Use `upgradeVoting` separately to grant voting eligibility.

Enabling coaching can change referee crews. The engine looks for swaps that let coaches observe the required referees. Water-carrier assignments are calculated from the final crews and do not influence referee selection.

### Solver settings and travel

| Field in `settings` | Type and default | Effect |
|---|---|---|
| `maxVariation` | integer ≥ 0, default `2` | Target difference in referee workloads over the tournament. |
| `lowGameThreshold` | number ≥ 0, default `49` | The daily low-game rule aims to give each selected upgrade candidate a game with `gameTotal` strictly below this value. |
| `lowGameBadgeGroups` | array of strings, default `["3*", "4*"]` | Badge groups targeted by the daily low-game rule (Scheduler Settings cell B6). Each entry is a positive badge level followed by `*`. A referee matches if their `badgeLevel` is listed and `upgradeStatus` is true. An empty array disables this objective. |
| `experienceSpread` | boolean, default `true` | Enables the pass that distributes experienced referees across crews. |
| `spreadProtectObserved` | boolean, default `false` | During experience spreading, keep rankable, upgrade and enhanced-coaching referees in place. Applies only to that pass. |
| `dayFocus` | day-to-array map, default `{}` | Soft coaching priorities. Allowed lowercase tokens are `ranking`, `assessing`, `coaching` and `mentoring`. Example: `{"1":["ranking","assessing"]}`. |
| `rankPoolByDay` | day-to-count map or `null` | Null or omitted keeps the supplied ranking days. `{}` activates the workbook defaults (day 3 top 30, day 4 top 25). A nonempty map replaces those defaults, e.g. `{"3":20,"4":10}`. Counts can be zero. After fitness scoring, the engine takes the highest-scored rankable referees for each listed day **only if nobody already has that day**. Equal scores retain roster order. |
| `lockDays` | array of days or `null` | Null or omitted locks all submitted `completedDays`. An explicit list selects exactly those records and `[]` reopens them all. Each selected day requires complete actuals. Nonconsecutive days are supported. |
| `halfGames` | boolean, default `false` | Coach half-game allocation. By default every coach observation is a full game, one game per coach per slot. `true` lets the half-game planner, run repair and must-see pass split a slot into two partial observations on two fields. |

For example, send `"settings": {"lowGameBadgeGroups": ["4*"]}` to target only level 4 upgrade candidates using the default threshold of 49. Other referees remain eligible to officiate lower-scoring games.

When fields are spread across sites, use `zones` to account for travel by on-site coaches and water carriers. All durations are in minutes.

```json
{
  "fields": {"North": [1, 2], "South": [3]},
  "travelMinutes": {"North": {"South": 12}},
  "gapMinutes": 5
}
```

`fields` is required. Each named zone contains at least one field and mapped fields must be unique. An unmapped field is treated as reachable. `travelMinutes` is an optional, symmetric matrix of nonnegative minutes, default `{}`. Either direction supplies a pair. Values supplied in both directions must agree. `withinZone` (default `0`) supplies the engine's fallback for missing inter-zone distances. Travel between fields in the same zone always takes zero minutes. `gapMinutes` (default `5`) is the time between games. Lateness is travel time minus this gap, floored at zero. `greenLateMax` (default `2`) and `amberLateMax` (default `12`) are inclusive upper bounds for the green and amber tiers. Longer travel is red. All durations accept zero and fractional minutes, and the amber threshold must be at least the green threshold.

### Calculation options

| Field in `options` | Type and default | Effect |
|---|---|---|
| `includeCoaches`, `includeWaterCarriers` | booleans, both `false` | Compute and return each optional role independently. |
| `singleCarrierDays` | array of days, `[]` | With carriers enabled, use the engine's single-carrier optimizer on these days. It selects at most one duty per person per day, excluding unavailable and currently refereeing people, and prioritizes distance from their own games. Other days use two carriers and the usual next-slot and travel rules. Any shortage is reported per game. |
| `heldDays` | array of days, `[]` | Postpone entire days. Their games are omitted from this response. An explicit hold also postpones a nominated final. |
| `finalsMode` | `"auto"` (default), `"on"`, `"off"` | Auto activates finals allocation when teams are nominated. On requests it explicitly. Both use ordinary scheduling when nobody is nominated. Off uses ordinary scheduling on appointable days. |
| `finalsDays` | array of days or `null` | Omitted or null detects gold days from `gameType` or `goldMedalOrder`. An explicit list replaces detection. `[]` selects none. Locked days and explicit holds always take precedence. |
| `finalsNonGoldRounds` | integer ≥ 0, `1` | After gold matches, each finals team can take one eligible non-gold game per round, in team order and subject to rest. Zero reserves nominees for gold matches. Remaining games use the non-nominated pool. |
| `protectFinalsCrews` | boolean, `true` | Preserve nominations when applying pins and skip daily balancing on finals days. Set to `false` for the workbook post-processing order in which explicit pins and the daily balance pass can alter open finals crews. Closed days always use actuals. |
| `refereePipeline` | `"standard"` (default) or `"direct"` | Standard applies the post-solve refinement, staffing, rest and daily balance passes. Direct returns the shared referee solver's crews, with any submitted pins applied. |
| `coachingPlanner` | `"halfGame"` (default) or `"fullGame"` | Half-game planning supports mandatory sightings and mentoring passes, and split observations when `settings.halfGames` is `true` (off by default, so observations are full games). Full-game planning calls the original `solve_coaching` entry point and returns its selected referee as `observedRefereeId` when available. Choose `refereePipeline: "direct"` and `coachingPlanner: "fullGame"` for the two calculation entry points in `run.py`. |
| `refinementRounds`, `coverageIterations`, `restaffRounds` | integers ≥ 0, defaults `6`, `12`, `200` | Limits on coaching-aware referee refinement, coverage swaps and staffing swaps per slot in the standard pipeline. Zero skips the respective moves. The first two need coaches. |
| `repairRefereeRest`, `balanceDaily` | booleans, both `true` | Enable the standard pipeline's final back-to-back repair and daily workload balancing, respectively. |
| `shiftRankingToMentoring`, `repairCoachRuns` | booleans, both `true` | Enable the final half-game passes for mentor-first coaches and for excessively long on-site runs. |
| `balanceMenteeMentoring` | boolean, `false` | Run the optional half-game pass that adds senior mentoring for underserved developing coaches. With coaching enabled, this switch and nonempty `mustSeeRefereeIds` require the half-game planner. |

For example, `"options": {"includeWaterCarriers":true,"singleCarrierDays":[4],"heldDays":[5]}` calculates two carriers on days 1–3, one on day 4, and postpones day 5. To release day 5, remove it from `heldDays` on the next call. The engine also automatically holds a day containing an unresolved `"Gold Medal"` or numbered gold game. Nominated finals may proceed through that automatic hold. An incompatible pin on a protected finals crew produces a violation. Once a day is locked, its actual crew always wins.

### Daily replanning

1. **Before play starts**, send the full tournament. Omit `completedDays` or send an empty array. Save the returned plan in your application.
2. **At the end of each day**, record who actually refereed, observed and carried water for each game. Apply substitutions and remove canceled duties before closing the day.
3. **For the next calculation**, send the full fixture list in `games`, all completed days in `completedDays`, and the updated availability for the remaining days. Keep participants who worked on completed days in the referee and coach lists. Mark departed participants unavailable on the remaining days.
4. **Merge the response by `gameId`** into the open portion of the schedule. The function returns every open, appointable game in request order. When all submitted days are closed or postponed, it returns `games: []` with an empty validation report.

The application owns the record of completed days. Each call uses only the history in that request. Omitting all history starts a fresh plan, so persist closed days and send them again on retries and subsequent calls.

| Field | Type | Meaning |
|---|---|---|
| `completedDays[].day` | integer from 1 to 5 | Required. A day can appear once. Captured days can be nonconsecutive. |
| `completedDays[].games` | array of actual game records | Required. Include each fixture from that day exactly once, matched against the top-level `games` list. |
| `gameId` | string | Required in each actual game record. Identifies the scheduled game on this day. |
| `refereeIds` | array of referee IDs | Required. The actual crew, even if it was short. Use `[]` when nobody officiated. These assignments carry forward workloads, team and division exposure, and prior referee pairings. |
| `waterCarrierIds` | array of referee IDs | Defaults to `[]`. Each recorded duty counts once toward that person's tournament load. On open days the scheduler can exchange eligible carriers to improve the balance of total duties. |
| `observations` | array of actual observations | Defaults to `[]`. Each entry records `coachId` (required), `purpose` (default `"Coaching"`) and `partialGame` (default `false`). The coach is credited with seeing the actual crew. Keep historical `rankDays` when updating referee records so the engine knows who was rankable that day. |

Use roster IDs for all historical duties. A referee can have one duty per slot across all games, including carrying water. Include historical observations and carrying duties even if that role is disabled for the current replan. An omitted or empty array records zero duties for that role. The optional switches govern what the function calculates for **open** days.

The day-two example records a substitution on day 1: `r4` officiated in place of the originally pinned `r3`. Coach `c1` therefore already saw `r4`. On day 2, `r2` is absent. The response contains only `m2`, and `r2` receives neither a referee nor a water-carrier assignment. [Complete day-two request](example-day2.json)

To turn confirmed game results into one completed-day record, start with the actual results for that day and copy the observation fields shown below. The per-observation referee lists in a planning response are derived from the crew. The input takes the confirmed crew once at game level.

```javascript
const completedDay = {
  day: 1,
  games: confirmedDayOneGames.map(game => ({
    gameId: game.gameId,
    refereeIds: game.refereeIds,
    waterCarrierIds: game.waterCarrierIds ?? [],
    observations: (game.observations ?? []).map(({ coachId, purpose, partialGame }) => ({
      coachId, purpose, partialGame
    }))
  }))
};
const { data: revised } = await allocate({
  ...updatedTournament,
  completedDays: [completedDay]
});
```

Locks apply to whole tournament days. Use `pinnedRefereeIds` for preselected crews on open days, including finals. Automatic assignment of finals crews by medal-game order is available through the workbook command.

## JSON output

The [example tournament](example.json) produces the following response payload.

```json
{
  "schemaVersion": 1,
  "games": [{
    "gameId": "m1",
    "refereeIds": ["r1", "r2", "r3"],
    "observations": [{
      "coachId": "c1", "purpose": "Ranking", "partialGame": false,
      "refereeIds": ["r1", "r2", "r3"], "rankableRefereeIds": ["r1"]
    }],
    "waterCarrierIds": ["r4", "r5"]
  }],
  "validation": {"valid": true, "violations": [], "warnings": []}
}
```

| Field | Meaning |
|---|---|
| `schemaVersion` | Integer `1`. |
| `games` | One entry per **open, appointable** game in request order, including games for which no referee could be assigned. Locked and postponed games are omitted. |
| `gameId` | Input game ID. Use it to look up the field, teams and start time. |
| `refereeIds` | Assigned referee IDs, sorted by ID. The target is three referees. An incomplete crew produces a violation. |
| `observations` | Present only when `includeCoaches` is enabled. The array is empty when no coach observes the game. A game can have a valid assignment without a coach. |
| `waterCarrierIds` | Present only when `includeWaterCarriers` is enabled. Target length is one on `singleCarrierDays` and two on other days. A shortage produces a violation. |
| `validation.valid` | Boolean. True when `violations` is empty. Warnings can still be present. During replanning, tournament-wide checks consider the actual history as well as future assignments. A diagnostic involving past play leaves the closed record intact. |
| `validation.violations`, `validation.warnings` | Arrays of objects containing `category` and `message` strings. An object also includes `gameId` when the check identifies a specific game. Messages from the existing engine are usually in English. |

Each observation contains `coachId`, a `purpose` label such as `Ranking` or `Coaching`, and a `partialGame` boolean. A partial observation covers part of the game without specifying which half. Within an observation, `refereeIds` lists the referees on the field. `rankableRefereeIds` lists those who count towards ranking coverage for that observation.

A valid request can produce a partial schedule. The client receives the usual response with `validation.valid = false`. For example, if a game has too few water carriers, the function returns the French message shown here: `{"category": "Water carriers", "message": "Équipe de porteurs d’eau incomplète", "gameId": "m1"}`.

## Callable errors

| SDK error code | HTTP status | Meaning |
|---|---|---|
| `functions/unauthenticated` | 401 | The caller is signed out or the ID token is invalid. |
| `functions/invalid-argument` | 400 | The payload violates the contract. Examples include invalid IDs, a field collision, a missing actual game on a closed day or overlapping historical referee and carrier duties. For tournament model errors, `error.details` contains an array of `{path, message}` objects. |
| `functions/internal` | 500 | An unexpected error occurred during execution. |

`path` is an array of property names and zero-based indices, e.g. `["games", 0, "slot"]`. A check involving several objects can return `[]`, which refers to the tournament as a whole. If the Firebase SDK rejects the request envelope, the error details can have a different format.

## Run and test locally

Run these commands from the **`firebase-function` directory** with Python 3.13 and the Firebase CLI installed.

```powershell
python -m venv functions/venv
functions/venv/Scripts/python -m pip install -r functions/requirements.txt
python prepare_engine.py
functions/venv/Scripts/python -m unittest discover -s tests -v
firebase emulators:exec --project demo-auto-tron --only "auth,functions" "python tests/emulator_smoke.py"
```

On macOS or Linux, use `functions/venv/bin/python` for the virtual environment’s Python executable. The end-to-end test creates a user in the Auth emulator, obtains an ID token and calls the function in the local demo project.

`prepare_engine.py` reads the original calculation modules from `../scripts` and copies them into the deployable `functions/engine` directory. Run it before local tests whenever the engine changes. The deployment configuration also runs it before deployment. The deployed function loads its bundled copy. For the mapping between workbook rules, Firebase adaptations and their regression tests, see the [maintenance guide](ADAPTATIONS.md).

Each function instance handles one request at a time, with a server timeout of 540 seconds. The `functions/.env` file sets the Python process’s hash seed to make tie-breaking consistent.

To deploy, use a Firebase account with permission to deploy Cloud Functions to the target project. Run the following command from the same directory, replacing `PROJECT_ID` with your Firebase project ID. The Firebase codebase name is `auto-tron`. [Deploy Python functions](https://firebase.google.com/docs/functions/get-started?gen=2nd)

```shell
firebase deploy --only functions:auto-tron --project PROJECT_ID
```
