"""Member search served from memory (core/member_search.py): matching, ranking, and staying current."""

from core import member_search, members
from engine.member_loader import create_member
from models.members import MemberInput

from .fixtures import make_members


def _names(conn, term, **kwargs):
    return [m.name for m in members.search_members(conn, term=term, **kwargs).items]


def test_every_word_must_match_name_entity_code_or_city(conn):
    make_members(conn)
    assert _names(conn, "MERCY") == ["Mercy Medical Center"]
    assert _names(conn, "ec003") == ["Desert Regional Health"]
    assert _names(conn, "medical dallas") == ["Mercy Medical Center"]      # name + city
    assert _names(conn, "medical austin") == []
    assert _names(conn, "  center   mercy ") == ["Mercy Medical Center"]   # any order, extra spaces
    assert _names(conn, "santa fe") == ["Desert Regional Health"]
    assert _names(conn, "100%") == []                                      # nothing is a wildcard


def test_best_matches_come_first(conn):
    for name, code in [("Abbott Mercy Clinic", "A1"), ("Mercy West", "A2"), ("Summercy Dental", "A3"),
                       ("Zeta Hospital", "MERCY"), ("Mercy East", "A5")]:
        create_member(conn, name, premier_entity_code=code)
    # exact entity code, names starting with the term (in name order), a word starting with it, the rest
    assert _names(conn, "mercy") == ["Zeta Hospital", "Mercy East", "Mercy West", "Abbott Mercy Clinic",
                                    "Summercy Dental"]
    page = members.search_members(conn, term="mercy", limit=2)
    assert [m.name for m in page.items] == ["Zeta Hospital", "Mercy East"] and page.total == 5


def test_no_term_lists_everyone_in_name_order(conn):
    make_members(conn)
    page = members.search_members(conn, limit=2)
    assert [m.name for m in page.items] == ["Desert Regional Health", "General Hospital"] and page.total == 3


def test_created_member_is_searchable_at_once(conn, monkeypatch):
    make_members(conn)
    assert _names(conn, "walk") == []                      # index now loaded
    monkeypatch.setattr(member_search, "RECHECK_SECONDS", 3600)   # no re-check: only put() can add it
    members.create_member(conn, MemberInput(name="Walk-in Clinic", city="Waco"))
    assert _names(conn, "walk waco") == ["Walk-in Clinic"]


def test_changes_from_outside_are_picked_up_on_the_next_check(conn, monkeypatch):
    make_members(conn)
    monkeypatch.setattr(member_search, "RECHECK_SECONDS", 3600)
    assert _names(conn, "lakeside") == []
    create_member(conn, "Lakeside Hospital")               # e.g. a script: the index isn't told
    assert _names(conn, "lakeside") == []                  # still inside the re-check interval
    monkeypatch.setattr(member_search, "RECHECK_SECONDS", 0)
    assert _names(conn, "lakeside") == ["Lakeside Hospital"]


def test_search_without_a_connection_uses_the_loaded_index(conn, monkeypatch):
    make_members(conn)
    assert _names(None, "mercy") == ["Mercy Medical Center"]      # opens its own connection to load
    monkeypatch.setattr(member_search, "RECHECK_SECONDS", 3600)
    monkeypatch.setattr(member_search, "get_connection", lambda: (_ for _ in ()).throw(AssertionError("opened")))
    assert _names(None, "general") == ["General Hospital"]        # answered from memory, no connection
