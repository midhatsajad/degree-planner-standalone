"""Plan validator (docs/plan-format.md): rules code, no LLM.

Checks prerequisite order, credit totals, program requirements, double-counted
credits, and claimed exceptions. Returns a new Plan with `prerequisite_edges`,
`flags`, and `summary` filled in. Used by the frontend's drag-and-drop check and
by the agent's `check_plan` tool.
"""

from __future__ import annotations

import json
import re
import sqlite3
from functools import cache
from pathlib import Path

from degree_planner_backend.lookups import NotFoundError, get_course, get_program, program_years
from degree_planner_backend.models import DoubleCount, Program, Requirement, RequirementGroup
from degree_planner_backend.plan_models import (
    CountsToward,
    Edge,
    Flag,
    FlagSeverity,
    FlagType,
    Plan,
    RequirementStatus,
    Semester,
    Summary,
)

# A transcript's placeholder credit, as the transcript reader numbers it: "HASS2XX-1" (subject, level digit).
_PLACEHOLDER_CODE = re.compile(r"^([A-Z]{2,5})(\d)XX(?:-?\d+)?$")  # the agent drops the hyphen: "HASS2XX1"
_SUBJECT_LEVEL = re.compile(r"^([A-Z]{2,5})(\d)\d{2}[A-Z]?$")
_GRADUATE_LEVELS = ("master", "phd")
# 2026-2027 Graduate Catalog: up to 15 credits a semester without extra approval for a graduate
# student; 18 for an undergraduate (BUG-026a). The same numbers the agent's planner.md already
# tells the model to count for itself, since check_plan didn't check this until now.
_SEMESTER_CREDIT_LIMIT_GRADUATE = 15.0
_SEMESTER_CREDIT_LIMIT_UNDERGRAD = 18.0


def _course_number(code: str) -> int | None:
    """The numeric part of a course code (e.g. 562 for "CSCI562"), or None if it has none."""
    match = re.search(r"\d+", code)
    return int(match.group()) if match else None


def _combined_fill_tier(code: str, plan_codes: set[str], stand_in: dict[str, str], declared_shared: set[str]) -> int:
    """Fill order for a combined program's bachelor's part: 0 undergraduate (below 500, including
    placeholders such as FREE1XX), 1 a graduate course the master's declares as shared, 2 any other
    graduate course. A listed code the plan holds only through an equivalent is ranked by that equivalent."""
    actual = code if code in plan_codes else stand_in.get(code, code)
    if (_course_number(actual) or 0) < 500:
        return 0
    return 1 if actual in declared_shared else 2


_SEMESTER_SEASON_TERM = {"Fall": "fall", "Spring": "spring", "Summer": "summer"}


def _semester_term_and_year(label: str) -> tuple[str | None, int | None]:
    """A Semester.label is always "<Fall|Spring|Summer> <year>" (agent/request_models.py's
    semester_labels); split it back out for BUG-045's term_not_offered check."""
    season, _, year_text = label.partition(" ")
    return _SEMESTER_SEASON_TERM.get(season), int(year_text) if year_text.isdigit() else None


def _join_terms(terms: list[str]) -> str:
    names = [t.capitalize() for t in terms]
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) == 2:
        return f"{names[0]} or {names[1]}"
    return f"{names[0]}, {names[1]}, or {names[2]}"


def _resolve(requirement: Requirement | None, satisfied_codes: set[str]) -> bool:
    if requirement is None:
        return True
    if requirement.type == "course":
        return requirement.code in satisfied_codes
    if requirement.type == "exception":
        return True
    if requirement.type == "AND":
        return all(_resolve(sub, satisfied_codes) for sub in requirement.of)
    return any(_resolve(sub, satisfied_codes) for sub in requirement.of)  # OR


def _describe(requirement: Requirement) -> str:
    if requirement.type == "course":
        return requirement.code
    if requirement.type == "exception":
        return f"an exception ({requirement.label})"
    if requirement.type == "AND":
        return " and ".join(_describe(sub) for sub in requirement.of)
    return "(" + " or ".join(_describe(sub) for sub in requirement.of) + ")"


def _course_codes(requirement: Requirement | None) -> list[str]:
    if requirement is None or requirement.type == "exception":
        return []
    if requirement.type == "course":
        return [requirement.code]
    return [code for sub in requirement.of for code in _course_codes(sub)]


def _satisfied_branch(requirement: Requirement, satisfied_codes: set[str]) -> list[str] | None:
    """The course codes of one combination requirement describes that satisfied_codes meets (the
    first OR branch that works, every course of an AND), or None if no combination does (BUG-038:
    a "requirement" group, e.g. the Thorson swap, is met by one specific pair, never a mix)."""
    if requirement.type == "course":
        return [requirement.code] if requirement.code in satisfied_codes else None
    if requirement.type == "exception":
        return []
    if requirement.type == "AND":
        codes: list[str] = []
        for sub in requirement.of:
            sub_codes = _satisfied_branch(sub, satisfied_codes)
            if sub_codes is None:
                return None
            codes.extend(sub_codes)
        return codes
    for sub in requirement.of:  # OR
        sub_codes = _satisfied_branch(sub, satisfied_codes)
        if sub_codes is not None:
            return sub_codes
    return None


def _exception_labels(requirement: Requirement | None) -> list[str]:
    # BUG-026(d) (held back): an earlier version of this only returned labels for branches "needed"
    # to satisfy an OR (e.g. not OR(CSCI100, exception) once CSCI100 is satisfied). Reverted: the
    # chatbot's whole Exception handling feature (chat_tools.py's open_exceptions/accept_exception,
    # test_chat_tools.py, test_chat_loop.py) is built on this unconditionally surfacing every
    # exception a course's prerequisites could rely on, regardless of whether another branch is
    # already satisfied — e.g. test_accept_an_exception_the_student_was_granted plans TEST101 (which
    # would satisfy OR(TEST101, exception)) in an earlier semester and still expects TEST201 to show
    # as an open exception. Needs Samantha's call, same shape as the other held-back bugs.
    if requirement is None or requirement.type == "course":
        return []
    if requirement.type == "exception":
        return [requirement.label]
    return [label for sub in requirement.of for label in _exception_labels(sub)]


SUMMER_COURSES_PATH = Path(__file__).resolve().parents[3] / "data" / "json" / "summer-courses.json"


@cache
def _summer_courses() -> frozenset[str]:
    """Courses taken in a summer term (data/json/summer-courses.json): the course data does not record terms."""
    if not SUMMER_COURSES_PATH.exists():
        return frozenset()
    return frozenset(json.loads(SUMMER_COURSES_PATH.read_text())["summer_courses"])


_ADD_ON_LEVELS = ("minor", "asi", "certificate")
# The 9-credit-unshared rule below (policy-minor-requirements and policy-asi-requirements) is
# stated only for minors and ASIs; no certificate policy is loaded yet, so it stays narrower than
# _ADD_ON_LEVELS rather than guessing the same rule applies.
_UNSHARED_MIN_LEVELS = ("minor", "asi")
# Minor and ASI share the same rule: at least 9 credits not used for any other part of the
# degree except free electives (18 total for a minor, 12 for an ASI). Confirmed 2026-11-25
# (BUG-052) against the 2025-2026 Undergraduate Catalog (p. 24, "Minimum Hours Outside of Degree
# Requirements - 9.0", stated identically for Minors and for Areas of Special Interest), the
# newest catalog PDF Mines has published, plus the live CASA advising FAQ (casa.mines.edu/faqs,
# current as of Spring 2027 registration), which independently states the same 9-credit minor
# rule; catalog.mines.edu itself (which may already show 2026-2027) was unreachable to check
# directly. The rule has held unchanged across at least the 2019-2020 through 2025-2026 catalogs.
ADD_ON_UNSHARED_MIN = 9.0


def _unshared_credits(
    add_on: Program, degree_parts: list[Program], have: set[str], credits: dict[str, float]
) -> tuple[float, list[str]]:
    """Credits filling the minor or ASI that the degree does not also need, read in the student's
    favor because a plan does not say which course fills which group:
    - a course is shared when a degree part needs it: it is in an "all" group, or in a listed
      choose group the plan's other courses do not already fill (a group with no list is free
      electives, which may be shared);
    - the add-on is filled group by group, unshared courses first, whole courses, up to each
      group's credits; a group with no list takes any course not already counted for it.
    Returns the unshared credits and the shared courses used."""
    degree_all = {c for part in degree_parts for g in part.requirement_groups if g.kind == "all" for c in g.courses or []}

    def is_shared(code: str) -> bool:
        if code in degree_all:
            return True
        for part in degree_parts:
            for g in part.requirement_groups:
                if g.kind != "all" and g.courses and code in g.courses:
                    others = sum(credits.get(c, 0.0) for c in g.courses if c in have and c != code and c not in degree_all)
                    if others < (g.credits_required or 0.0):
                        return True
        return False

    used: dict[str, bool] = {}
    for group in add_on.requirement_groups:
        if group.kind == "all":
            for code in group.courses or []:
                if code in have:
                    used.setdefault(code, is_shared(code))
            continue
        pool = sorted(c for c in (group.courses or sorted(have)) if c in have and c not in used)
        pool.sort(key=is_shared)  # unshared first; sort is stable, so code order otherwise
        earned = 0.0
        for code in pool:
            if earned >= (group.credits_required or 0.0):
                break
            used[code] = is_shared(code)
            earned += credits.get(code, 0.0)
    unshared = sum(credits.get(c, 0.0) for c, shared in used.items() if not shared)
    return unshared, sorted(c for c, shared in used.items() if shared)


def _equivalents(connection: sqlite3.Connection, code: str, catalog_year: str) -> list[str]:
    """Courses the catalog calls equivalent to code (BUG-041); [] for a code not in the catalog."""
    try:
        return list(get_course(connection, code, catalog_year).equivalent_with)
    except NotFoundError:
        return []


def _inferred_equivalents(connection: sqlite3.Connection, code: str, catalog_year: str) -> list[str]:
    """The subset of _equivalents(code, ...) the catalog text never actually states, only inferred
    by the team's rule (BUG-055); [] for a code not in the catalog."""
    try:
        return list(get_course(connection, code, catalog_year).equivalent_with_inferred)
    except NotFoundError:
        return []


def _add_on_with_fallback(connection: sqlite3.Connection, program_id: str, requested_year: str) -> tuple[Program, str] | None:
    """A minor, ASI or certificate not re-collected for the student's own catalog year falls back
    to its own newest stored year no later than requested_year, unlike the student's actual degree
    (bachelor's/master's/combined), which never falls back: using a stale year for an add-on is a
    much smaller risk than for the degree itself. None if nothing usable is stored at or before
    requested_year, or the fallback year's program turns out not to be an add-on level either."""
    years = [year for year in program_years(connection, program_id) if year <= requested_year]
    if not years:
        return None
    fallback_year = max(years)
    try:
        program = get_program(connection, program_id, fallback_year)
    except NotFoundError:
        return None
    return (program, fallback_year) if program.degree_level in _ADD_ON_LEVELS else None


def check_plan(connection: sqlite3.Connection, plan: Plan) -> Plan:
    student = plan.student
    catalog_year = student.catalog_year

    previously_overridden = {(flag.type, flag.course_id) for flag in plan.flags if flag.overridden}

    semesters = [
        Semester(
            semester_id=semester.semester_id,
            label=semester.label,
            courses=semester.courses,
            total_credits=sum(course.credits for course in semester.courses),
        )
        for semester in plan.semesters
    ]

    code_to_course_ids: dict[str, list[tuple[int, str]]] = {}
    for index, semester in enumerate(semesters):
        for course in semester.courses:
            code_to_course_ids.setdefault(course.code, []).append((index, course.course_id))

    flags: list[Flag] = []
    edges: list[Edge] = []
    flag_count = 0

    def add_flag(flag_type: FlagType, severity: FlagSeverity, course_id: str | None, message: str, overridable: bool) -> None:
        nonlocal flag_count
        flag_count += 1
        flags.append(
            Flag(
                flag_id=f"flag-{flag_count}",
                type=flag_type,
                severity=severity,
                course_id=course_id,
                message=message,
                overridable=overridable,
                overridden=overridable and (flag_type, course_id) in previously_overridden,
            )
        )

    # Which requirement groups each planned course fills (code -> groups), for Plan.counts_toward.
    counts: dict[str, list[CountsToward]] = {}

    # Whether each requirement group is met, in the programs' own order, for Plan.requirement_status.
    statuses: list[tuple[int, int, RequirementStatus]] = []
    program_rank = 0

    def report(group: RequirementGroup, program: Program, met: bool, **fields: float | int | bool | None) -> None:
        order = [g.group_id for g in program.requirement_groups]
        statuses.append(
            (
                program_rank,
                order.index(group.group_id),
                RequirementStatus(
                    program_id=program.program_id, group_id=group.group_id, label=group.label, kind=group.kind, met=met, **fields
                ),
            )
        )

    def record(code: str, program: Program, group: RequirementGroup) -> None:
        entry = CountsToward(program_id=program.program_id, group_id=group.group_id, label=group.label)
        if entry not in counts.setdefault(code, []):
            counts[code].append(entry)

    equivalent: dict[str, list[str]] = {}
    inferred_equivalent: dict[str, list[str]] = {}

    in_catalog: dict[str, float | None] = {}

    def catalog_credits(code: str) -> float | None:
        """The course's catalog credits, or None for a code the course data does not have."""
        if code not in in_catalog:
            try:
                in_catalog[code] = get_course(connection, code, catalog_year).credits
            except NotFoundError:
                in_catalog[code] = None
        return in_catalog[code]

    def confirm_with_advisor(program: Program, group: RequirementGroup, why: str) -> None:
        add_flag(
            "unlisted_course",
            "warning",
            None,
            f"{program.name}: {group.label} {why} Confirm with your advisor how to meet it.",
            False,
        )

    def with_equivalents(codes: set[str]) -> set[str]:
        """codes plus their equivalent courses: an equivalent course satisfies a prerequisite (BUG-041)."""
        out = set(codes)
        for code in codes:
            if code not in equivalent:
                equivalent[code] = _equivalents(connection, code, catalog_year)
                inferred_equivalent[code] = _inferred_equivalents(connection, code, catalog_year)
            out.update(equivalent[code])
        return out

    def assumed_background(requirement: Requirement | None, satisfied: set[str]) -> bool:
        """Whether a master's or PhD student's unmet rule needs only undergraduate (below 500) courses that the plan
        does not hold: their bachelor's degree is where those come from, and the plan has no record of it. A course
        the plan does hold, but too late, is still out of order. Combined students are not covered: their
        undergraduate courses are in the plan."""
        if requirement is None or student.degree_level not in _GRADUATE_LEVELS:
            return False
        assumed = {
            code
            for code in _course_codes(requirement)
            if code not in code_to_course_ids and (_course_number(code) or 500) < 500
        }
        return bool(assumed) and _resolve(requirement, satisfied | assumed)

    satisfied_before = with_equivalents({completed.code for completed in student.completed_courses})
    for semester in semesters:
        # BUG-049: a corequisite, unlike a prerequisite, is met by the same semester as well as an
        # earlier one.
        satisfied_with_semester = satisfied_before | with_equivalents({c.code for c in semester.courses})
        for course in semester.courses:
            try:
                fetched = get_course(connection, course.code, catalog_year)
                requirement = fetched.prerequisites
                coreq = fetched.corequisites
            except NotFoundError:
                fetched = None
                requirement = None
                coreq = None

            for code in _course_codes(requirement):
                candidates = [(i, cid) for i, cid in code_to_course_ids.get(code, []) if cid != course.course_id]
                if candidates:
                    _, from_id = min(candidates, key=lambda pair: pair[0])
                    edges.append(Edge(**{"from": from_id, "to": course.course_id}))

            for label in _exception_labels(requirement):
                add_flag(
                    "exception_claimed",
                    "warning",
                    course.course_id,
                    f"{course.code} relies on a claimed exception ({label}); confirm it still applies.",
                    True,
                )

            assumed = []
            if course.status == "planned" and not _resolve(requirement, satisfied_before):
                assert requirement is not None  # _resolve(None, ...) is always True
                if assumed_background(requirement, satisfied_before):
                    assumed.append(requirement)
                else:
                    add_flag(
                        "broken_prerequisite",
                        "error",
                        course.course_id,
                        f"{course.code} requires {_describe(requirement)} to be completed in an earlier semester.",
                        False,
                    )

            if course.status == "planned" and not _resolve(coreq, satisfied_with_semester):
                assert coreq is not None  # _resolve(None, ...) is always True
                if assumed_background(coreq, satisfied_with_semester):
                    assumed.append(coreq)
                else:
                    add_flag(
                        "broken_prerequisite",
                        "error",
                        course.course_id,
                        f"{course.code} needs {_describe(coreq)} as a corequisite, in the same semester "
                        "or an earlier one.",
                        False,
                    )

            if assumed:
                add_flag(
                    "undergraduate_prerequisite",
                    "warning",
                    course.course_id,
                    f"{course.code} builds on {' and '.join(_describe(rule) for rule in assumed)}: undergraduate "
                    "coursework this plan assumes from your bachelor's degree. Confirm with your advisor that you "
                    "have it.",
                    False,
                )

            # BUG-045: the catalog's (I)/(II)/(S) term marker and "even/odd years" phrasing, parsed
            # onto the course by data/tools/build_courses_json.py. Both are None for most courses
            # (the catalog does not say), which raises no flag either way.
            if course.status == "planned" and fetched is not None:
                season, year = _semester_term_and_year(semester.label)
                if fetched.terms_offered and season is not None and season not in fetched.terms_offered:
                    add_flag(
                        "term_not_offered",
                        "warning",
                        course.course_id,
                        f"{course.code} is usually offered in {_join_terms(fetched.terms_offered)}, but is "
                        f"planned in {semester.label}. Confirm it is offered this term.",
                        False,
                    )
                if fetched.offered_years and year is not None and (year % 2 == 0) != (fetched.offered_years == "even"):
                    add_flag(
                        "term_not_offered",
                        "warning",
                        course.course_id,
                        f"{course.code} is offered in {fetched.offered_years} years only, but is planned in "
                        f"{semester.label}. Confirm it is offered that year.",
                        False,
                    )

        satisfied_before |= with_equivalents({course.code for course in semester.courses})

    has_summer = any(semester.label.startswith("Summer") for semester in semesters)
    for semester in semesters:
        if semester.label.startswith("Summer"):
            continue
        for course in semester.courses:
            if course.status == "planned" and course.code in _summer_courses():
                advice = (
                    "Move it to a summer semester."
                    if has_summer
                    else "This plan has no summer term there: include summer terms, or confirm with your advisor."
                )
                add_flag(
                    "summer_course",
                    "warning",
                    course.course_id,
                    f"{course.code} is taken in summer, but is planned in {semester.label}. {advice}",
                    False,
                )

    code_credits: dict[str, float] = {completed.code: completed.credits for completed in student.completed_courses}
    for semester in semesters:
        for course in semester.courses:
            code_credits.setdefault(course.code, course.credits)

    # Of a set of equivalent courses only the first (completed, then by semester) counts toward the
    # degree; the others still satisfy prerequisites above but add no credits and fill no group
    # (BUG-041). stand_in lets a group that lists one course be filled by its counted equivalent.
    taken_in_order = [completed.code for completed in student.completed_courses] + [
        course.code for semester in semesters for course in semester.courses
    ]
    plan_codes: set[str] = set()
    duplicate_of: dict[str, str] = {}
    for code in dict.fromkeys(taken_in_order):
        twin = next((other for other in equivalent.get(code, []) if other in plan_codes), None)
        if twin is None:
            plan_codes.add(code)
        else:
            duplicate_of[code] = twin
    stand_in: dict[str, str] = {}
    for code in sorted(plan_codes):
        for other in equivalent.get(code, []):
            if other not in plan_codes:
                stand_in.setdefault(other, code)
    for code, twin in duplicate_of.items():
        add_flag(
            "requirement_unmet",
            "warning",
            next((cid for _, cid in code_to_course_ids.get(code, [])), None),
            f"{code} is equivalent to {twin}, so only {twin} counts toward the degree; {code} adds no credits.",
            False,
        )

    # BUG-055: flag a stand-in only once per (listed, actual) pair, and only when the catalog
    # never actually states the equivalence (it's the team's own inference, worth confirming),
    # unlike an equivalence the catalog states as fact.
    flagged_assumed: set[tuple[str, str]] = set()

    def flag_if_assumed(listed_code: str, actual_code: str) -> None:
        if actual_code == listed_code or (listed_code, actual_code) in flagged_assumed:
            return
        if listed_code not in inferred_equivalent.get(actual_code, []):
            return
        flagged_assumed.add((listed_code, actual_code))
        add_flag(
            "assumed_equivalent",
            "warning",
            next((cid for _, cid in code_to_course_ids.get(actual_code, [])), None),
            f"{actual_code} stands in for {listed_code} here, but the catalog never states they are "
            "equivalent; this is the team's own inference. Confirm with your advisor.",
            False,
        )

    # A minor or ASI adds no credit total of its own on top of a degree (BUG-037): its groups make
    # sure its courses are planned, and its courses may also be the degree's free electives. Its
    # total counts only when the student has no degree program.
    loaded = []
    for program_id in student.programs:
        try:
            loaded.append(get_program(connection, program_id, catalog_year))
        except NotFoundError:
            fallback = _add_on_with_fallback(connection, program_id, catalog_year)
            if fallback is None:
                continue
            program, fallback_year = fallback
            loaded.append(program)
            add_flag(
                "stale_program_year",
                "warning",
                None,
                f"{program.name} is not in the {catalog_year} catalog data; using the newest version "
                f"on record ({fallback_year}) instead. Confirm its requirements with your advisor.",
                False,
            )
    has_degree = any(p.degree_level not in _ADD_ON_LEVELS for p in loaded)
    total_credits_required = 0.0
    # The first semester after a combined program's bachelor's part is done (BUG-026a: that's also
    # when the per-semester credit limit switches from undergraduate to graduate), or None if the
    # student isn't in a combined program or no planned course counts toward its bachelor's part.
    # Set after every group is assigned (pending_combined, below): the last semester holding a
    # course that counts toward the bachelor's part (BUG-063).
    # KEEP IN SYNC: agent/chat_tools.py (_combined_boundary_semester, semester_credit_limits)
    # reads this boundary from counts_toward to show the chatbot each semester's limit and room.
    # If you change how counts_toward or this boundary is found, check it there too
    # (test_chat_limits_match_the_validator checks it).
    combined_boundary_semester: int | None = None
    # BUG-060: double_counts_with checks are collected here and settled only after every program
    # below has had its groups fully assigned, so a pair's actual overlap (via counts, below) is
    # complete by the time each pair is checked.
    pending_double_counts: list[tuple[Program, DoubleCount]] = []
    # Combined programs' (bachelor's part, non-thesis graduate part or None), settled once counts is
    # complete, like the double counts.
    pending_combined: list[tuple[Program, Program | None]] = []
    for program in loaded:
        if not (has_degree and program.degree_level in _ADD_ON_LEVELS):
            total_credits_required += program.total_credits_required

        requirement_programs: list[Program]
        if program.combines:
            requirement_programs = []
            for component_id in program.combines:
                try:
                    requirement_programs.append(get_program(connection, component_id, catalog_year))
                except NotFoundError:
                    continue
        else:
            requirement_programs = [program]

        if program.combines:
            # A combined-program student is still an undergraduate until the bachelor's part is
            # done, and may take 700-level credits before then only in a thesis-based master's/PhD
            # (BUG-044). thesis_based is None (unknown) for most programs on purpose, so this only
            # fires where the data says the master's/PhD part is known non-thesis. Settled after
            # every group is assigned (below), because the bachelor's part ends with the last
            # course that actually counts toward it, not the last course its lists name.
            bachelor_part = next((p for p in requirement_programs if p.degree_level == "bachelor"), None)
            grad_part = next(
                (p for p in requirement_programs if p.degree_level in _GRADUATE_LEVELS and p.thesis_based is False),
                None,
            )
            if bachelor_part is not None:
                pending_combined.append((bachelor_part, grad_part))

        for req_program in requirement_programs:
            program_rank += 1
            for double_count in req_program.double_counts_with:
                pending_double_counts.append((req_program, double_count))

            # A course counts toward at most one group of this program (BUG-025): "all" groups and
            # "requirement" groups (BUG-038) claim their courses first, then choose_credits groups
            # with an explicit list, in the order they're declared, then choose_credits groups with
            # no list (free electives) take whatever is left. Cross-program double counting within
            # a single program's own groups is unaffected; that's double_counts_with's job, settled
            # once every program's groups are assigned (BUG-060, below).
            available = set(plan_codes)
            all_groups = [g for g in req_program.requirement_groups if g.kind == "all"]
            requirement_groups_kind = [g for g in req_program.requirement_groups if g.kind == "requirement"]
            choose_with_list = [g for g in req_program.requirement_groups if g.kind == "choose_credits" and g.courses]
            choose_without_list = [
                g for g in req_program.requirement_groups if g.kind == "choose_credits" and not g.courses
            ]

            # BUG-061: an open (no-list) elective group used to take sorted(available) with no
            # regard for a sibling combined-program component that can only fill its own open
            # elective group from a narrower pool (e.g. BUG-043's graduate-only >=500 filter,
            # below). That let an avoidable choice here (any course would do) manufacture overlap
            # that the sibling's group had no choice but to also need, which double_counts_with
            # then flagged (BUG-060) even though unshared courses could have filled this group
            # instead. Only matters when a sibling program is graduate-level with an open elective
            # group of its own; otherwise every course is equally "contested" and order is moot.
            sibling_grad_only_elective = any(
                sibling is not req_program
                and sibling.degree_level in _GRADUATE_LEVELS
                and any(g.kind == "choose_credits" and not g.courses for g in sibling.requirement_groups)
                for sibling in requirement_programs
            )

            def contested(code: str) -> bool:
                return sibling_grad_only_elective and (_course_number(code) or 0) >= 500

            for group in all_groups:
                listed = group.courses or []
                missing = [code for code in listed if code not in plan_codes and code not in stand_in]
                # a required course the course data does not have cannot be planned: confirm it, not an error
                unlisted = [code for code in missing if catalog_credits(code) is None]
                plannable = [code for code in missing if code not in unlisted]
                if plannable:
                    add_flag(
                        "requirement_unmet",
                        "error",
                        None,
                        f"{req_program.name}: {group.label} is missing {', '.join(plannable)}.",
                        False,
                    )
                if unlisted:
                    confirm_with_advisor(
                        req_program,
                        group,
                        f"requires {', '.join(unlisted)}, which the course catalog data does not have.",
                    )
                report(
                    group,
                    req_program,
                    not missing,
                    credits_earned=sum(code_credits.get(code, 0.0) for code in listed if code in plan_codes),
                    missing_count=len(missing),
                    confirm=bool(unlisted) and not plannable,
                )
                if group.every_semester:
                    # BUG-042: a 0-credit graduate seminar required every fall and spring
                    # semester isn't met by appearing once anywhere, unlike a normal "all" group.
                    for semester in semesters:
                        if not semester.label.startswith(("Fall", "Spring")):
                            continue
                        semester_codes = {course.code for course in semester.courses}
                        still_missing = [code for code in listed if code not in semester_codes]
                        if still_missing:
                            add_flag(
                                "requirement_unmet",
                                "error",
                                None,
                                f"{req_program.name}: {group.label} needs {', '.join(still_missing)} "
                                f"in every fall and spring semester; missing in {semester.label}.",
                                False,
                            )
                for code in listed:
                    actual = code if code in plan_codes else stand_in.get(code, "")
                    if actual in plan_codes:
                        record(actual, req_program, group)
                        flag_if_assumed(code, actual)
                available -= set(listed) | {stand_in[code] for code in listed if code in stand_in}

            for group in requirement_groups_kind:
                assert group.requirement is not None  # enforced by the model
                satisfied_codes = plan_codes | set(stand_in.keys())
                branch = _satisfied_branch(group.requirement, satisfied_codes)
                unlisted = [c for c in _course_codes(group.requirement) if c not in satisfied_codes and catalog_credits(c) is None]
                blocked_by_data = (
                    branch is None
                    and bool(unlisted)
                    and _satisfied_branch(group.requirement, satisfied_codes | set(unlisted)) is not None
                )
                report(group, req_program, branch is not None, credits_required=group.credits_required, confirm=blocked_by_data)
                if blocked_by_data:
                    confirm_with_advisor(
                        req_program, group, f"needs {', '.join(unlisted)}, which the course catalog data does not have."
                    )
                elif branch is None:
                    add_flag(
                        "requirement_unmet",
                        "error",
                        None,
                        f"{req_program.name}: {group.label} needs {_describe(group.requirement)}.",
                        False,
                    )
                else:
                    for code in branch:
                        actual = code if code in plan_codes else stand_in.get(code, "")
                        if actual in plan_codes:
                            record(actual, req_program, group)
                            flag_if_assumed(code, actual)
                    available -= set(branch) | {stand_in[code] for code in branch if code in stand_in}

            # The bachelor's part of a combined program fills its choose groups with undergraduate
            # courses first (minor courses and extra completed credit included), then the graduate
            # courses its partner declares as shared, then other graduate courses: a graduate course
            # only counts toward the bachelor's when nothing else can fill the group, so the plan's
            # overlap with the master's stays at what it really needs (cap checked below, BUG-060).
            # A stable sort: the existing order holds within each tier, and a plan outside a
            # combined program keeps exactly the old order.
            combined_bachelor = bool(program.combines) and req_program.degree_level == "bachelor"
            declared_shared = {
                code
                for partner in requirement_programs
                for dc in partner.double_counts_with
                if dc.program_id == req_program.program_id
                for code in dc.shared_courses
            }

            for group in choose_with_list + choose_without_list:
                # BUG-061 (Midhat): an open group prefers courses no graduate sibling's open group
                # could use. BUG-063 (Samantha): a combined bachelor's then orders by tier; the sort
                # is stable, so the tier decides first and BUG-061's order holds within each tier.
                candidates = group.courses if group.courses else sorted(available, key=lambda code: (contested(code), code))
                if combined_bachelor:
                    candidates = sorted(
                        candidates, key=lambda code: _combined_fill_tier(code, plan_codes, stand_in, declared_shared)
                    )
                # A graduate-degree elective group with no fixed course list still can't be filled
                # by an undergraduate-level course (BUG-043): the Graduate Catalog says
                # undergraduate courses don't count toward a graduate degree's requirements. A
                # group that does list its courses is trusted as-is (e.g. a combined program's
                # project group may deliberately list a 700-level course for a master's student).
                if not group.courses and req_program.degree_level in _GRADUATE_LEVELS:
                    candidates = [code for code in candidates if (_course_number(code) or 0) >= 500]
                credits_required = group.credits_required or 0.0
                earned = 0.0
                claimed: set[str] = set()
                # Placeholder credit from a transcript ("HASS2XX-1": a 200-level HASS elective Mines granted
                # without naming the course) fills a listed group when the group lists a course of the same
                # subject and level. It counts before planned courses: credit already earned fills the group
                # first, so a planned course it makes unnecessary shows as extra. "FREE1XX" matches no list,
                # so it stays a free elective.
                if group.courses:
                    levels = {(m.group(1), m.group(2)) for c in group.courses if (m := _SUBJECT_LEVEL.match(c))}
                    for code in sorted(available):
                        placeholder = _PLACEHOLDER_CODE.match(code)
                        if not placeholder or (placeholder.group(1), placeholder.group(2)) not in levels:
                            continue
                        if earned >= credits_required:
                            break
                        earned += code_credits.get(code, 0.0)
                        claimed.add(code)
                for listed_code in candidates:
                    code = listed_code if listed_code in available else stand_in.get(listed_code, "")
                    if code not in available or code in claimed:
                        continue
                    if earned >= credits_required:
                        break
                    earned += code_credits.get(code, 0.0)
                    claimed.add(code)
                    flag_if_assumed(listed_code, code)
                # The listed courses cannot add up to the requirement (one is missing from the data, or must be
                # repeated, which a plan cannot hold), and the plan already has every one it can: confirm it.
                blocked_by_data = False
                if earned < credits_required and group.courses:
                    available_credits = sum(catalog_credits(c) or 0.0 for c in group.courses)
                    blocked_by_data = available_credits < credits_required and all(
                        c in plan_codes or c in stand_in for c in group.courses if catalog_credits(c) is not None
                    )
                report(
                    group, req_program, earned >= credits_required,
                    credits_required=credits_required, credits_earned=earned, confirm=blocked_by_data,
                )
                if blocked_by_data:
                    confirm_with_advisor(
                        req_program,
                        group,
                        f"needs {credits_required:g} credits, but the courses in the data add up to only "
                        f"{available_credits:g} (a course is missing or has to be repeated).",
                    )
                elif earned < credits_required:
                    add_flag(
                        "credit_shortfall",
                        "error",
                        None,
                        f"{req_program.name}: {group.label} needs {credits_required} credits, "
                        f"only {earned} completed or planned.",
                        False,
                    )
                for code in claimed:
                    record(code, req_program, group)
                available -= claimed

    # Cross-program double counting (BUG-060): every program above has now had its groups fully
    # assigned, so counts (above) says exactly which groups of which programs each planned course
    # actually fills. shared_courses alone used to undercount real overlap - any other course that
    # happened to satisfy an elective group in both of a combined program's components double
    # counted with no cap at all, since it was never in the two explicitly-named courses. The cap
    # now applies to the explicitly-named courses (as before, even if a plan doesn't actually use
    # them to meet a group, e.g. test coverage with an empty requirement_groups) plus any other
    # course the plan genuinely counted toward both programs' groups.
    for req_program, double_count in pending_double_counts:
        shared_codes = set(double_count.shared_courses) | {
            code
            for code in plan_codes
            if any(entry.program_id == req_program.program_id for entry in counts.get(code, []))
            and any(entry.program_id == double_count.program_id for entry in counts.get(code, []))
        }
        shared_used = sum(code_credits.get(code, 0.0) for code in shared_codes if code in plan_codes)
        if shared_used > double_count.shared_credit_limit:
            add_flag(
                "double_count_exceeded",
                "error",
                None,
                f"{req_program.name} and {double_count.program_id} share {shared_used} credits, "
                f"over the {double_count.shared_credit_limit}-credit cap.",
                False,
            )

    # Where a combined program's bachelor's part ends: the last semester holding a planned course
    # that counts toward one of its groups. A graduate course its elective lists name, but that the
    # plan counts only toward the master's, does not keep the bachelor's open.
    for bachelor_part, grad_part in pending_combined:
        bachelor_semesters = [
            index
            for code in plan_codes
            if any(entry.program_id == bachelor_part.program_id for entry in counts.get(code, []))
            for index, _ in code_to_course_ids.get(code, [])
        ]
        if not bachelor_semesters:
            continue
        last_bachelor_semester = max(bachelor_semesters)
        combined_boundary_semester = last_bachelor_semester
        if grad_part is None:
            continue
        grad_codes = {c for g in grad_part.requirement_groups for c in (g.courses or [])}
        for code in sorted(grad_codes):
            if code not in plan_codes or (_course_number(code) or 0) < 700:
                continue
            for index, course_id in code_to_course_ids.get(code, []):
                if index <= last_bachelor_semester:
                    add_flag(
                        "ineligible_course",
                        "error",
                        course_id,
                        f"{code} is a 700-level course in {grad_part.name}, a non-thesis "
                        f"program; {bachelor_part.name} still has work planned through "
                        f"{semesters[last_bachelor_semester].label}. Combined-program "
                        "undergraduates may take 700-level credits only in a thesis-based "
                        "program.",
                        False,
                    )

    # No semester over the Mines per-term credit limit (BUG-026a): graduate throughout for a
    # master's/PhD student, graduate only after the bachelor's part is done for a combined student,
    # undergraduate otherwise.
    # KEEP IN SYNC: agent/chat_tools.py (semester_credit_limits, CREDIT_LIMIT_UNDERGRADUATE/GRADUATE)
    # copies these limits and this rule. If you change them, change it there too.
    for index, semester in enumerate(semesters):
        is_graduate_semester = student.degree_level in _GRADUATE_LEVELS or (
            combined_boundary_semester is not None and index > combined_boundary_semester
        )
        limit = _SEMESTER_CREDIT_LIMIT_GRADUATE if is_graduate_semester else _SEMESTER_CREDIT_LIMIT_UNDERGRAD
        if semester.total_credits > limit:
            add_flag(
                "semester_overload",
                "error",
                None,
                f"{semester.label} has {semester.total_credits:g} credits, over the {limit:g}-credit "
                f"limit for {'a graduate' if limit == _SEMESTER_CREDIT_LIMIT_GRADUATE else 'an undergraduate'} "
                "semester.",
                False,
            )
        # No fall or spring graduate semester without a credit-bearing course (BUG-057): the
        # 2026-2027 Graduate Catalog (p. 8) requires at least 1 credit every fall and spring, or
        # the degree program is terminated unless the student files a Leave of Absence. Summers
        # aren't covered by this rule.
        if (
            is_graduate_semester
            and semester.label.startswith(("Fall", "Spring"))
            and semester.total_credits < 1
        ):
            add_flag(
                "semester_underload",
                "error",
                None,
                f"{semester.label} has {semester.total_credits:g} credits; graduate students must "
                "register for at least 1 credit every fall and spring.",
                False,
            )

    # Every minor and ASI: at least 9 of its credits not used for any other part of the degree
    # except free electives (BUG-036; policy-minor-requirements and policy-asi-requirements).
    if has_degree:
        degree_parts: list[Program] = []
        for program in loaded:
            if program.degree_level in _ADD_ON_LEVELS:
                continue
            if program.combines:
                for component_id in program.combines:
                    try:
                        degree_parts.append(get_program(connection, component_id, catalog_year))
                    except NotFoundError:
                        continue
            else:
                degree_parts.append(program)
        for add_on in (p for p in loaded if p.degree_level in _UNSHARED_MIN_LEVELS):
            unshared, shared = _unshared_credits(add_on, degree_parts, plan_codes, code_credits)
            if unshared < ADD_ON_UNSHARED_MIN:
                add_flag(
                    "requirement_unmet",
                    "error",
                    None,
                    f"{add_on.name}: only {unshared:g} of its credits are not also used for the degree "
                    f"(shared: {', '.join(shared) or 'none'}); at least {ADD_ON_UNSHARED_MIN:g} must not be, "
                    "except free electives.",
                    False,
                )

    total_credits = sum(semester.total_credits for semester in semesters) + sum(
        completed.credits for completed in student.completed_courses
    ) - sum(code_credits.get(code, 0.0) for code in duplicate_of)
    if total_credits < total_credits_required:
        add_flag(
            "credit_shortfall",
            "error",
            None,
            f"Plan has {total_credits} credits; needs {total_credits_required}.",
            False,
        )

    requirements_met = not any(flag.severity == "error" and not flag.overridden for flag in flags)

    return Plan(
        plan_id=plan.plan_id,
        student=student,
        semesters=semesters,
        prerequisite_edges=edges,
        flags=flags,
        summary=Summary(
            total_credits=total_credits,
            total_credits_required=total_credits_required,
            requirements_met=requirements_met,
        ),
        requirement_status=[status for _, _, status in sorted(statuses, key=lambda s: (s[0], s[1]))],
        counts_toward={
            course.course_id: counts[course.code]
            for semester in semesters
            for course in semester.courses
            if course.code in counts
        },
    )
