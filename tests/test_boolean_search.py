"""LinkedIn Boolean search (CLAUDE.md Section 14): dynamic per-person queries for Jobs and Hiring Posts."""
import asyncio
import re

import pytest
from conftest import JAVA_SKILLS

from core import storage
from core.matcher import DEFAULT_SKIP_TITLE_KEYWORDS, MatchRules
from scrapers import ScrapeContext, SearchOptions, boolean_search, google_jobs, linkedin, linkedin_posts, runner

SAP_SKILLS = [{"name": "SAP SD", "weight": 3}, {"name": "SAP S/4HANA", "weight": 3},
              {"name": "Order to Cash", "weight": 2}, {"name": "SAP Functional", "weight": 2}]
QA_SKILLS = [{"name": "Selenium", "weight": 3}, {"name": "QA", "weight": 3},
             {"name": "Automation Testing", "weight": 3}, {"name": "Jira", "weight": 1}]
DATA_SKILLS = [{"name": "SQL", "weight": 3}, {"name": "Power BI", "weight": 3}, {"name": "Excel", "weight": 2}]
# what Setup leaves in skip_title for a 4+ years profile (senior / sr / lead removed)
SENIOR_SKIP = [k for k in DEFAULT_SKIP_TITLE_KEYWORDS if k not in ("senior", "sr", "lead")]


def rules_for(skills, queries, skip=None, allow_intern=False):
    return MatchRules(skip_title_keywords=skip, skills=skills, allow_intern=allow_intern, target_titles=queries)


def not_terms(query):
    match = re.search(r" NOT \((.*)\)$", query)
    return [t.strip() for t in match.group(1).split(" OR ")] if match else []


def assert_strict_syntax(query):
    assert not re.search(r"[*+{}\[\]“”‘’]", query)
    assert not re.search(r"\s-|-\s", query)
    assert not re.search(r"\s(?:and|or|not|And|Or|Not)\s", query)       # operators only in UPPERCASE
    assert query.count('"') % 2 == 0 and query.count("(") == query.count(")")


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ personas: LinkedIn Jobs

def test_junior_java_pairs_generic_title_and_excludes_senior_and_intern():
    queries = ["Java Backend Developer", "Spring Boot Developer", "Backend Developer"]
    [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=2), rules_for(JAVA_SKILLS, queries))
    assert query == ('("Java Backend Developer" OR "Spring Boot Developer" OR ("Backend Developer" AND "Java")) '
                     'NOT (Senior OR Sr OR Lead OR Architect OR Principal OR Staff OR Manager OR Intern)')
    assert_strict_syntax(query)


def test_senior_sap_sd_keeps_senior_lead_and_excludes_junior_noise():
    queries = ["SAP SD Consultant", "SAP SD Lead", "Functional Consultant"]
    rules = rules_for(SAP_SKILLS, queries, SENIOR_SKIP)
    [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=6), rules)
    assert query == ('("SAP SD Consultant" OR "SAP SD Lead" OR ("Functional Consultant" AND "SAP SD")) '
                     'NOT (Intern OR Fresher OR Trainee)')
    for word in ("Senior", "Sr", "Lead"):
        assert word not in not_terms(query)


def test_senior_profile_even_with_default_filters_never_excludes_senior_words():
    queries = ["SAP SD Consultant"]
    for exp in (4, 5, 8):
        [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=exp), rules_for(SAP_SKILLS, queries))
        assert not {"Senior", "Sr", "Lead"} & set(not_terms(query))
    [four] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=4), rules_for(SAP_SKILLS, queries))
    assert "Architect" in not_terms(four) and "Intern" in not_terms(four)


def test_qa_lead_never_excludes_lead():
    queries = ["QA Lead", "QA Automation Engineer", "SDET"]
    rules = rules_for(QA_SKILLS, queries, ["lead", "manager", "architect", "intern"])
    [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=5), rules)
    assert query == '("QA Lead" OR "QA Automation Engineer" OR "SDET") NOT (Intern OR Fresher OR Trainee)'
    # even a junior search keeps Lead when "QA Lead" is one of the user's own titles
    rules = MatchRules(skills=QA_SKILLS)                         # skip_title not pre-cleaned
    [junior] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=2), rules)
    assert "Lead" not in not_terms(junior) and "Senior" in not_terms(junior)


def test_own_titles_never_excluded_manager_and_intern():
    queries = ["Engineering Manager", "Java Intern"]
    [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=2), MatchRules(skills=JAVA_SKILLS))
    assert "Manager" not in not_terms(query) and "Intern" not in not_terms(query)


def test_allow_intern_drops_intern_and_senior_juniors_noise():
    queries = ["Java Developer"]
    opts = SearchOptions(exp=1, allow_intern=True)
    [query] = linkedin.build_boolean_job_queries(queries, opts, rules_for(JAVA_SKILLS, queries))
    assert "Intern" not in not_terms(query)
    [senior] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=7, allow_intern=True),
                                                  rules_for(JAVA_SKILLS, queries, SENIOR_SKIP))
    assert " NOT " not in senior and senior == '"Java Developer"'


def test_data_analyst_paired_with_top_core_skill():
    queries = ["Data Analyst", "Power BI Developer"]
    [query] = linkedin.build_boolean_job_queries(queries, SearchOptions(exp=2), rules_for(DATA_SKILLS, queries))
    assert query.startswith('(("Data Analyst" AND "SQL") OR "Power BI Developer")')


def test_no_resume_skills_means_no_pairing():
    [query] = linkedin.build_boolean_job_queries(["Backend Developer"], SearchOptions(exp=2), MatchRules())
    assert query.startswith('"Backend Developer" NOT (')


def test_not_clause_capped_at_eight_terms():
    skip = ["senior", "sr", "lead", "architect", "principal", "staff", "manager", "director", "vp", "trainer"]
    [query] = linkedin.build_boolean_job_queries(["Java Developer"], SearchOptions(exp=2, allow_intern=True),
                                                 rules_for(JAVA_SKILLS, ["Java Developer"], skip))
    assert len(not_terms(query)) == 8


def test_five_or_six_titles_split_into_two_batches_without_dropping_any():
    for titles in (["A1 Developer", "B2 Developer", "C3 Developer", "D4 Developer", "E5 Developer"],
                   ["A1 Developer", "B2 Developer", "C3 Developer", "D4 Developer", "E5 Developer", "F6 Developer"]):
        built = linkedin.build_boolean_job_queries(titles, SearchOptions(exp=2), rules_for(JAVA_SKILLS, titles))
        assert len(built) == 2
        assert built[0].count(" OR ", 0, built[0].index(" NOT ")) == 3          # 4 titles in the first batch
        assert all(f'"{t}"' in " ".join(built) for t in titles)


def test_boolean_passthrough_and_strict_syntax_cleanup():
    custom = '("Java" OR "Kotlin") AND "Backend" NOT Senior'
    titles = ["Java Developer", custom, "Full-Stack Developer [Remote]", "“Curly” Java Developer"]
    built = linkedin.build_boolean_job_queries(titles, SearchOptions(exp=2), rules_for(JAVA_SKILLS, ["Java Developer"]))
    assert built[-1] == custom                                   # untouched
    assert boolean_search.is_boolean(custom) and boolean_search.is_boolean('"Java Developer"')
    assert not boolean_search.is_boolean("Research and Development Engineer")   # lowercase "and" is a word
    assert '"Full Stack Developer Remote"' in built[0] and '"Curly Java Developer"' in built[0]
    assert_strict_syntax(built[0])


def test_duplicate_titles_deduplicated():
    built = linkedin.build_boolean_job_queries(["Java Developer", "java developer"], SearchOptions(exp=2),
                                               rules_for(JAVA_SKILLS, ["Java Developer"]))
    assert built[0].startswith('"Java Developer" NOT')


# ------------------------------------------------------------------ URLs

def test_linkedin_url_sorts_by_most_recent_and_work_mode():
    base = SearchOptions(days=1, exp=2, location="India")
    url = linkedin.search_url('"Java Developer" NOT (Senior)', base)
    assert "&sortBy=DD" in url and "f_E=2%2C3" in url and "f_WT" not in url
    assert "keywords=%22Java%20Developer%22%20NOT%20%28Senior%29" in url
    for mode, code in (("onsite", "1"), ("remote", "2"), ("hybrid", "3")):
        assert f"&f_WT={code}" in linkedin.search_url("x", SearchOptions(exp=6, work_mode=mode))
    assert "f_E" not in linkedin.search_url("x", SearchOptions(exp=6, work_mode="remote"))


def test_google_appends_remote_only_for_remote_mode():
    remote = google_jobs.search_url("Java Developer", SearchOptions(days=1, location="India", work_mode="remote"))
    assert remote == "https://www.google.com/search?q=Java+Developer+remote+jobs+in+India+since+yesterday&udm=8"
    hybrid = google_jobs.search_url("Java Developer", SearchOptions(days=1, location="India", work_mode="hybrid"))
    assert "remote" not in hybrid


# ------------------------------------------------------------------ Hiring Posts

def test_post_queries_require_hiring_intent_and_exclude_seekers():
    queries = ["Java Backend Developer", "Backend Developer", "Java Developer hiring"]
    [query] = linkedin_posts.build_boolean_post_queries(queries, SearchOptions(exp=2), rules_for(JAVA_SKILLS, queries))
    assert query.startswith('("Java Backend Developer" OR ("Backend Developer" AND "Java") OR "Java Developer") AND '
                            '("we are hiring" OR "hiring" OR "send cv" OR "share resume" OR "email" OR "gmail")')
    terms = not_terms(query)
    assert terms[:3] == ['"open to work"', '"seeking job"', '"looking for job"']
    assert "Senior" in terms and "Intern" in terms and len(terms) <= 8
    assert_strict_syntax(query)


def test_post_queries_senior_and_passthrough():
    queries = ["SAP SD Consultant", "Functional Consultant"]
    [query] = linkedin_posts.build_boolean_post_queries(queries, SearchOptions(exp=6),
                                                        rules_for(SAP_SKILLS, queries, SENIOR_SKIP))
    assert '("Functional Consultant" AND "SAP SD")' in query
    assert query.endswith('NOT ("open to work" OR "seeking job" OR "looking for job" OR Intern OR Fresher OR Trainee)')
    custom = '"SAP" AND "hiring"'
    assert linkedin_posts.build_boolean_post_queries([custom], SearchOptions(exp=6)) == [custom]
    assert linkedin_posts.hiring_keywords(custom) == custom
    assert linkedin_posts.hiring_keywords('"Java" OR "Kotlin"') == '"Java" OR "Kotlin"'


def test_post_queries_batch_six_titles():
    titles = [f"T{i} Developer" for i in range(6)]
    built = linkedin_posts.build_boolean_post_queries(titles, SearchOptions(exp=2), rules_for(JAVA_SKILLS, titles))
    assert len(built) == 2 and all(f'"{t}"' in " ".join(built) for t in titles)


# ------------------------------------------------------------------ 0-card fallback (no browser)

class FakeSeen:
    def __len__(self):
        return 0


def make_ctx(opts, rules):
    return ScrapeContext(opts=opts, rules=rules, seen=FakeSeen())


@pytest.fixture
def signed_in(monkeypatch):
    async def ok(page, ctx):
        return None
    monkeypatch.setattr(linkedin, "ensure_signed_in", ok)
    monkeypatch.setattr(linkedin_posts, "ensure_signed_in", ok)


def test_jobs_fall_back_to_single_titles_when_batch_finds_nothing(monkeypatch, signed_in):
    calls = []

    async def fake_query(page, ctx, query, limit, label=None, stats=None):
        calls.append((query, label))
        if stats is not None:
            stats["first_page_cards"] = 0 if query.startswith("(") else 5
        return 0 if query.startswith("(") else 1

    monkeypatch.setattr(linkedin, "scrape_query", fake_query)
    queries = ["Java Developer", "Backend Developer"]
    ctx = make_ctx(SearchOptions(exp=2), rules_for(JAVA_SKILLS, queries))
    assert run(linkedin.scrape(object(), ctx, queries, 10)) == 2
    assert calls[0][0].startswith('("Java Developer" OR ("Backend Developer" AND "Java")) NOT (')
    assert calls[0][1] == "Java Developer / Backend Developer"
    assert calls[1:] == [('"Java Developer"', "Java Developer"),
                         ('"Backend Developer" AND "Java"', "Backend Developer AND Java")]


def test_jobs_no_fallback_when_batch_has_results_or_boolean_off(monkeypatch, signed_in):
    calls = []

    async def fake_query(page, ctx, query, limit, label=None, stats=None):
        calls.append(query)
        if stats is not None:
            stats["first_page_cards"] = 3
        return 1

    monkeypatch.setattr(linkedin, "scrape_query", fake_query)
    queries = ["Java Developer", "Backend Developer"]
    rules = rules_for(JAVA_SKILLS, queries)
    run(linkedin.scrape(object(), make_ctx(SearchOptions(exp=2), rules), queries, 10))
    assert len(calls) == 1 and calls[0].startswith("(")
    calls.clear()
    run(linkedin.scrape(object(), make_ctx(SearchOptions(exp=2, use_boolean=False), rules), queries, 10))
    assert calls == queries                                     # plain titles, one by one, as before


def test_posts_fall_back_to_single_hiring_queries(monkeypatch, signed_in):
    calls = []

    async def fake_query(page, ctx, query, limit, targets=(), label=None, stats=None):
        calls.append(query)
        if stats is not None:
            stats["first_page_cards"] = 0 if " AND (" in query else 1
        return 0 if " AND (" in query else 2

    monkeypatch.setattr(linkedin_posts, "scrape_query", fake_query)
    queries = ["QA Engineer", "SDET"]
    ctx = make_ctx(SearchOptions(exp=2), rules_for(QA_SKILLS, queries))
    assert run(linkedin_posts.scrape(object(), ctx, queries, 10)) == 4
    assert calls[1:] == ['"QA Engineer" hiring', '"SDET" hiring']
    assert linkedin_posts.search_url('"QA Engineer" hiring', 1).count("hiring") == 1


def test_real_scrape_query_reports_first_page_cards(monkeypatch):
    async def no_op(*args, **kwargs):
        return None

    async def no_cards(page):
        return []

    monkeypatch.setattr(linkedin, "open_search", no_op)
    monkeypatch.setattr(linkedin, "read_cards", no_cards)
    monkeypatch.setattr(linkedin, "go_to_next_page", lambda *a: no_op())
    stats = {}
    ctx = make_ctx(SearchOptions(exp=2), MatchRules(skills=JAVA_SKILLS))
    assert run(linkedin.scrape_query(object(), ctx, '"X"', 5, "X", stats)) == 0
    assert stats == {"first_page_cards": 0}

    async def not_found(page, url, ctx):
        return False

    monkeypatch.setattr(linkedin_posts, "open_results", not_found)
    stats = {}
    assert run(linkedin_posts.scrape_query(object(), ctx, '"X" hiring', 5, (), None, stats)) == 0
    assert stats == {"first_page_cards": 0}


# ------------------------------------------------------------------ config + runner

def test_resolve_params_work_mode_and_boolean_setting(engine):
    storage.seed_defaults(engine)
    search = storage.get_config(engine, "search")
    assert search["work_mode"] == "" and search["linkedin_boolean"] is True
    storage.set_config(engine, "search", {**search, "queries": ["Java Developer"], "work_mode": "hybrid",
                                          "linkedin_boolean": False})
    params = runner.resolve_params(engine)
    assert params["work_mode"] == "hybrid" and params["linkedin_boolean"] is False
    opts = runner.search_options(params)
    assert opts.work_mode == "hybrid" and opts.use_boolean is False
    assert runner.resolve_params(engine, {"work_mode": "any"})["work_mode"] == ""
    assert runner.resolve_params(engine, {"work_mode": "On-site"})["work_mode"] == "onsite"
    with pytest.raises(ValueError):
        runner.resolve_params(engine, {"work_mode": "moon"})


def test_old_stored_search_without_new_keys_still_works(engine):
    storage.set_config(engine, "search", {"queries": ["QA Engineer"], "sources": ["linkedin"]})
    params = runner.resolve_params(engine)
    assert params["work_mode"] == "" and params["linkedin_boolean"] is True
    assert runner._stored_boolean_setting(engine) is True
