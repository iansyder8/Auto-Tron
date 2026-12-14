"""Version 1 of the public JSON contract."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

Text = Annotated[str, Field(min_length=1, pattern=r"^\S(?:.*\S)?$")]
Day = Annotated[int, Field(ge=1, le=5)]
Positive = Annotated[int, Field(ge=1)]
Score = Annotated[float, Field(ge=0)]
Clock = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
BadgeGroup = Annotated[str, Field(pattern=r"^[1-9][0-9]*\*$")]
DayKey = Annotated[str, Field(pattern=r"^[1-5]$")]
Count = Annotated[int, Field(ge=0)]
Purpose = Literal["ranking", "assessing", "coaching", "mentoring"]


class Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", strict=True,
                              allow_inf_nan=False)


class Slot(Model):
    day: Day
    slot: Clock


class Conflict(Model):
    team: Text
    division: Text | None = None


class Referee(Model):
    id: Text
    display: Text | None = None
    total_score: Score | None
    badge_level: Positive | None = None
    badge_code: Text | None = None
    random_number: float = 0
    gold_medal_team: Positive | None = None
    previous_fitness_bonus: Score = 0
    rankable: bool = False
    daily_caps: dict[DayKey, Positive] = {}
    senior_or_open: Literal["S", "O"] | None = None
    upgrade_status: bool = False
    enhanced: bool = False
    rank_days: list[Day] = []
    unavailable_days: list[Day] = []
    unavailable_slots: list[Slot] = []
    no_above: Score | None = None
    no_below: Score | None = None
    hard_conflicts: list[Conflict] = []
    soft_conflicts: list[Conflict] = []

    def engine_display(self):
        prefix = str(self.badge_level or self.badge_code or "?")
        senior = "S" if self.senior_or_open == "S" else ""
        star = "*" if self.upgrade_status else ""
        return self.display or f"{prefix}{senior}{star} - {self.id}"

    @model_validator(mode="after")
    def check_limits(self):
        if self.no_above is not None and self.no_below is not None and self.no_below > self.no_above:
            raise ValueError("noBelow doit être inférieur ou égal à noAbove")
        return self


class Coach(Model):
    id: Text
    level: Positive
    ranking: bool = False
    developing: bool = False
    panel_chair: bool = False
    min_senior_frac: Annotated[float, Field(ge=0, le=1)] = 0
    upgrade_voting: list[Positive] = []
    focus: Annotated[list[Text], Field(max_length=3)] = []
    rule_cohorts: list[Text] | None = None
    initials: Text | None = None
    day_specs: dict[DayKey, list[Text]] = {}
    day_focus: dict[DayKey, list[Purpose]] = {}
    lead_days: list[Day] = []
    mentor_first_from_day: Day | None = None
    unavailable_before: dict[DayKey, Clock] = {}
    unavailable_after: dict[DayKey, Clock] = {}
    remote_days: list[Day] = []
    day_onsite_from: dict[DayKey, Clock] = {}
    remote_from: dict[DayKey, Clock] = {}
    onsite_from: Slot | None = None
    unavailable_days: list[Day] = []
    remote: bool = False
    restricted_pitches: list[Positive] = []
    must_see_referee_ids: list[Text] = []


class Game(Slot):
    id: Text
    field: Positive
    division: Text
    team1: Text | Literal[""] | None = None
    team2: Text | Literal[""] | None = None
    gold_medal_order: Positive | None = None
    game_total: Score | None
    game_type: Text = "Pool"
    pinned_referee_ids: Annotated[list[Text], Field(max_length=3)] = []


class ActualObservation(Model):
    coach_id: Text
    purpose: Text = "Coaching"
    partial_game: bool = False


class ActualGame(Model):
    game_id: Text
    referee_ids: list[Text]
    observations: list[ActualObservation] = []
    water_carrier_ids: list[Text] = []


class CompletedDay(Model):
    day: Day
    games: list[ActualGame]


class Options(Model):
    include_coaches: bool = False
    include_water_carriers: bool = False
    single_carrier_days: list[Day] = []
    finals_mode: Literal["auto", "on", "off"] = "auto"
    finals_days: list[Day] | None = None
    finals_non_gold_rounds: Count = 1
    protect_finals_crews: bool = True
    held_days: list[Day] = []
    referee_pipeline: Literal["standard", "direct"] = "standard"
    coaching_planner: Literal["halfGame", "fullGame"] = "halfGame"
    refinement_rounds: Count = 6
    coverage_iterations: Count = 12
    restaff_rounds: Count = 200
    repair_referee_rest: bool = True
    balance_daily: bool = True
    repair_coach_runs: bool = True
    shift_ranking_to_mentoring: bool = True
    balance_mentee_mentoring: bool = False


class CoachingRule(Model):
    cohort: Text
    coaches: list[Text] = []
    min_level: Positive | None = None


class BadgeConversion(Model):
    code_points: dict[Text, float]
    level_points: Annotated[dict[Annotated[str, Field(pattern=r"^[1-9][0-9]*$")], float],
                            Field(min_length=1)]


class ConditionRecord(Model):
    referee_id: Text
    day: Day
    status: str = "Fit"
    detail: str = ""


class Settings(Model):
    max_variation: Annotated[int, Field(ge=0)] = 2
    low_game_threshold: Score = 49
    low_game_badge_groups: list[BadgeGroup] = ["3*", "4*"]
    experience_spread: bool = True
    spread_protect_observed: bool = False
    day_focus: dict[DayKey, list[Purpose]] = {}
    rank_pool_by_day: dict[DayKey, Count] | None = None
    lock_days: list[Day] | None = None
    # Coach half-game allocation is opt-in: by default every observation is a
    # full game (one game per coach per slot).
    half_games: bool = False


class Zones(Model):
    fields: Annotated[dict[Text, list[Positive]], Field(min_length=1)]
    travel_minutes: dict[Text, dict[Text, Score]] = {}
    gap_minutes: Score = 5
    within_zone: Score = 0
    green_late_max: Score = 2
    amber_late_max: Score = 12

    @model_validator(mode="after")
    def check_matrix(self):
        if self.green_late_max > self.amber_late_max:
            raise ValueError("greenLateMax must be <= amberLateMax")
        fields = [f for group in self.fields.values() for f in group]
        if any(not group for group in self.fields.values()) or len(fields) != len(set(fields)):
            raise ValueError("Chaque zone doit contenir au moins un terrain et chaque terrain une seule zone")
        for a, row in self.travel_minutes.items():
            if a not in self.fields or row.keys() - self.fields.keys():
                raise ValueError("travelMinutes référence une zone inconnue")
        for a in self.fields:
            for b in self.fields:
                if a >= b:
                    continue
                ab = self.travel_minutes.get(a, {}).get(b)
                ba = self.travel_minutes.get(b, {}).get(a)
                if ab is not None and ba is not None and ab != ba:
                    raise ValueError(f"Trajet asymétrique entre {a} et {b}")
        return self


class Tournament(Model):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    games: Annotated[list[Game], Field(min_length=1)]
    referees: Annotated[list[Referee], Field(min_length=1)]
    coaches: list[Coach] = []
    options: Options = Field(default_factory=Options)
    settings: Settings = Field(default_factory=Settings)
    zones: Zones | None = None
    completed_days: list[CompletedDay] = []
    coaching_rules: list[CoachingRule] = []
    badge_conversion: BadgeConversion | None = None
    fitness_distances: dict[Text, Score] | None = None
    condition_report: list[ConditionRecord] = []

    def locked_records(self):
        selected = self.settings.lock_days
        return [r for r in self.completed_days if selected is None or r.day in selected]

    @model_validator(mode="after")
    def check_references(self):
        for label, rows in (("games", self.games), ("referees", self.referees), ("coaches", self.coaches)):
            if len({r.id for r in rows}) != len(rows):
                raise ValueError(f"{label} contient un identifiant en double")
        occupied = set()
        pins = set()
        refs = {r.id: r for r in self.referees}
        displays = [r.engine_display() for r in self.referees]
        if len(set(displays)) != len(displays):
            raise ValueError("Referee display names must be unique")
        closed = {record.day for record in self.locked_records()}
        if set(self.settings.lock_days or []) - closed:
            raise ValueError("Each locked day requires a completedDays record")
        if set(self.fitness_distances or {}) - refs.keys() or any(
                rec.referee_id not in refs for rec in self.condition_report):
            raise ValueError("Unknown referee in fitnessDistances or conditionReport")
        if self.options.coaching_planner == "fullGame" and self.options.include_coaches and (
                self.options.balance_mentee_mentoring or any(c.must_see_referee_ids for c in self.coaches)):
            raise ValueError("Mandatory observations and mentee balancing require the halfGame planner")
        for game in self.games:
            place = (game.day, game.slot, game.field)
            if place in occupied:
                raise ValueError(f"{game.id} partage un terrain et un créneau avec un autre match")
            occupied.add(place)
            if game.day in closed:
                continue  # Completed assignments supersede the original pins.
            for rid in game.pinned_referee_ids:
                if rid not in refs or (game.day, game.slot, rid) in pins:
                    raise ValueError(f"{game.id} contient un arbitre imposé inconnu ou déjà affecté à ce créneau")
                pins.add((game.day, game.slot, rid))
        if self.options.include_coaches and not self.coaches:
            raise ValueError("includeCoaches exige au moins un coach")
        for coach in self.coaches:
            if set(coach.must_see_referee_ids) - refs.keys():
                raise ValueError(f"{coach.id} référence un arbitre inconnu dans mustSeeRefereeIds")
        return self

    @model_validator(mode="after")
    def check_completed_days(self):
        if not self.completed_days:
            return self
        days = {record.day for record in self.completed_days}
        if len(days) != len(self.completed_days):
            raise ValueError("Duplicate day in completedDays")
        games = {g.id: g for g in self.games}
        refs = {r.id for r in self.referees}
        coaches = {c.id for c in self.coaches}
        for record in self.completed_days:
            expected = {g.id for g in self.games if g.day == record.day}
            actual_ids = [a.game_id for a in record.games]
            if len(actual_ids) != len(expected) or set(actual_ids) != expected:
                raise ValueError(f"Day {record.day} must contain exactly one actual for each scheduled game")
            occupied = set()
            for actual in record.games:
                slot = games[actual.game_id].slot
                for rid in [*actual.referee_ids, *actual.water_carrier_ids]:
                    if rid not in refs or (slot, rid) in occupied:
                        raise ValueError(f"{actual.game_id}: unknown referee or duplicate duty at {slot}: {rid}")
                    occupied.add((slot, rid))
                if any(obs.coach_id not in coaches for obs in actual.observations):
                    raise ValueError(f"{actual.game_id}: unknown coach in observations")
        return self
