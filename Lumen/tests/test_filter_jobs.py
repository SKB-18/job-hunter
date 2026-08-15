"""What the job filter must and must not throw away.

Every case here is one that actually went wrong against live scrape data. A job
wrongly dropped is invisible - it never reaches the board and nobody notices -
so the bias throughout is: when a signal is ambiguous, keep the posting.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import filter_jobs as FJ


# ── URL identity ────────────────────────────────────────────────────
class TestNormalizeUrl:
    """Boards put the job id in the QUERY string, so dropping the query
    collapsed every posting at a company onto one key. Six applied URLs were
    measured hiding 237 jobs across 196 company+title pairs."""

    def test_two_postings_on_one_board_stay_distinct(self):
        a = FJ.normalize_url("https://boards.greenhouse.io/mongodb?gh_jid=12345")
        b = FJ.normalize_url("https://boards.greenhouse.io/mongodb?gh_jid=67890")
        assert a != b

    def test_tracking_parameters_are_ignored(self):
        bare = FJ.normalize_url("https://boards.greenhouse.io/mongodb?gh_jid=12345")
        tracked = FJ.normalize_url(
            "https://boards.greenhouse.io/mongodb?gh_jid=12345&utm_source=linkedin")
        assert bare == tracked

    def test_scheme_www_slash_and_fragment_are_cosmetic(self):
        assert (FJ.normalize_url("https://boards.greenhouse.io/mongodb?gh_jid=12345")
                == FJ.normalize_url(
                    "http://www.boards.greenhouse.io/mongodb/?gh_jid=12345#apply"))

    def test_path_based_boards_still_distinguish_postings(self):
        assert (FJ.normalize_url("https://jobs.lever.co/acme/abc-123")
                != FJ.normalize_url("https://jobs.lever.co/acme/def-456"))

    def test_empty_url_is_not_an_identity(self):
        assert FJ.normalize_url("") == ""
        assert FJ.normalize_url(None) == ""


# ── location ────────────────────────────────────────────────────────
class TestLocation:
    """"Remote" was checked before the country, so "Remote - Spain" passed."""

    @pytest.mark.parametrize("location", [
        "Remote - Spain", "Remote, EMEA", "Dublin, Ireland", "Tallinn, Estonia",
        "London, United Kingdom", "Bangalore, India", "Toronto, Canada",
        "India (remote)", "Germany (remote)", "Mainland China (remote)",
        "France, Remote; Germany, Remote; Ireland, Remote; Spain, Remote",
    ])
    def test_non_us_is_dropped_even_when_remote(self, location):
        assert not FJ.is_us_or_remote(location, source="linkedin")

    @pytest.mark.parametrize("location", [
        "Remote", "Remote - US", "Remote (USA)", "San Francisco, CA",
        "New York, NY", "United States", "Austin, TX", "Columbus, OH",
        "Remote - US, Canada",
    ])
    def test_us_and_unqualified_remote_are_kept(self, location):
        assert FJ.is_us_or_remote(location, source="linkedin")

    @pytest.mark.parametrize("location", ["Dublin, OH", "Indianapolis, IN"])
    def test_us_cities_that_look_foreign_are_kept(self, location):
        """Callers lowercase the location, and the state-abbreviation pattern
        was uppercase-only, so Ohio read as Ireland and Indiana as India."""
        assert FJ.is_us_or_remote(location, source="linkedin")

    @pytest.mark.parametrize("location", [
        "Hybrid - San Francisco, New York City, London",
        "Bellevue, Washington; Chicago, Illinois; Toronto, Ontario, Canada",
    ])
    def test_a_us_site_survives_a_foreign_one_in_the_same_string(self, location):
        assert FJ.is_us_or_remote(location, source="linkedin")

    # ── trailing ISO country codes (SmartRecruiters) ────────────────
    # "City, Region, countrycode" collides with the US state list, and the
    # state list used to win: ", de" matched Delaware, ", in" matched Indiana,
    # ", co" matched Colorado. 99 foreign postings sat on the board because of
    # it, most of them Bosch's German-language listings. Case is what separates
    # the two namespaces - across every stored location ending in two letters,
    # uppercase was always a state and lowercase always a country.
    @pytest.mark.parametrize("location", [
        "Gerlingen, BW, de",            # Germany, was read as Delaware
        "bangalore, in",                # India, was read as Indiana
        "Bengaluru, KA, in",
        "Remote -- Alcobendas, MD, es",  # Spain, with a US state abbr in the middle
        "Sao Paulo, SP, br",
        "Bucharest, B, ro",
    ])
    def test_a_trailing_country_code_marks_a_posting_non_us(self, location):
        assert FJ.is_non_us_location(location)
        assert not FJ.is_us_or_remote(location, source="smartrecruiters")

    @pytest.mark.parametrize("location", [
        "Pittsburgh, PA, us",           # the same shape, genuinely US
        "Columbus, OH",                 # a state, not Ohio-the-country
        "Dublin, OH",
        "Indianapolis, IN",
        "Los Angeles, CA",
    ])
    def test_a_trailing_state_abbreviation_is_not_a_country_code(self, location):
        assert not FJ.is_non_us_location(location)
        assert FJ.is_us_or_remote(location, source="smartrecruiters")


# ── PhD ─────────────────────────────────────────────────────────────
class TestPhdOnly:
    """The candidate holds a bachelor's and is a master's student, so a
    PhD-ONLY posting is an unreachable requirement. Hedged ones are not."""

    @pytest.mark.parametrize("title,description", [
        ("Research Engineer", "PhD in Machine Learning is required."),
        ("PhD Software Engineer", "Join our research team."),
        ("Research Scientist", "Must have a PhD in Computer Science."),
        ("Scientist", "Requires a PhD in physics or related field."),
        ("Scientist", "An earned doctorate in a technical discipline."),
    ])
    def test_hard_phd_requirements_are_dropped(self, title, description):
        assert FJ.requires_phd_only(title, description)

    @pytest.mark.parametrize("title,description", [
        ("Software Engineer", "MS or PhD in Computer Science."),
        ("Research Scientist", "PhD preferred but not required."),
        ("Research Scientist", "PhD or equivalent practical experience."),
        ("ML Engineer", "Master's degree required; PhD a plus."),
        ("ML Engineer", "Advanced degree (MS/PhD) in a quantitative field."),
        ("Engineer", "We value PhD-level rigor in our work."),
        ("Backend Engineer", "Build APIs with Go and Postgres."),
    ])
    def test_a_masters_satisfying_posting_is_kept(self, title, description):
        assert not FJ.requires_phd_only(title, description)


# ── minimum qualifications ──────────────────────────────────────────
class TestYearsAboutTheEmployerAreNotARequirement:
    """"N years of experience" describes the applicant only sometimes.

    Employers open with their own history in exactly the same words, and three
    postings were dropped as too senior on the strength of it: KLA's "With over
    40 years of semiconductor process control experience", Raytheon's "the
    strength of more than 100 years of experience", and a DoorDash range whose
    dash arrived as a mojibake byte so "2-4 years" was read as 24.

    Both guards fail towards KEEPING a posting. Ignoring a figure can only put a
    job back on the board; missing one takes a reachable job away silently.
    """

    @pytest.mark.parametrize("text", [
        "With over 40 years of semiconductor process control experience",
        "We bring the strength of more than 100 years of experience",
        "Our team has over 30 years of combined experience",
        "Founded on more than 25 years of experience in payments",
        "24+ years of industry experience operating production systems",
    ])
    def test_the_employers_own_history_sets_no_bar(self, text):
        assert FJ.min_years_required(text) is None
        assert not FJ._demands_too_many_years(text)

    @pytest.mark.parametrize("text,expected", [
        ("We need at least seven years of experience.", 7),
        ("Minimum 3 years of experience with Python", 3),
        ("5+ years of professional software experience required", 5),
        ("You have over 4 years of experience building backends", 4),
        ("Requires more than 6 years of relevant experience", 6),
    ])
    def test_a_real_requirement_still_counts(self, text, expected):
        """The guard must not swallow first-person requirements - "We need..."
        is an employer talking about the CANDIDATE."""
        assert FJ.min_years_required(text) == expected

    def test_a_figure_no_job_would_ask_for_is_ignored(self):
        assert FJ.min_years_required("100 years of experience") is None
        assert FJ.min_years_required("15 years of experience") == 15

    def test_boilerplate_does_not_hide_the_real_bar(self):
        """KLA quoted its own age first and its actual requirement later. The
        boilerplate must not be what decides the posting either way."""
        text = ("With over 40 years of semiconductor experience. "
                "Requires a minimum of 5 years of relevant experience")
        assert FJ.min_years_required(text) == 5
        assert FJ._demands_too_many_years(text)

    def test_a_three_digit_year_is_not_read_as_its_first_two_digits(self):
        """"100 years" matched as a 10-to-0 range, so a century of company
        history came back as a ten-year requirement - above the bar, and enough
        to drop the posting on its own."""
        assert FJ._years_mentioned("100 years of experience") == []
        assert FJ._years_mentioned("2-4 years of experience") == [2]
        assert FJ._years_mentioned("10 years of experience") == [10]


class TestMinYearsRequired:
    """Scanning the whole spec and taking ANY figure treated "5+ years
    preferred" as a hard bar. Walmart's SWE III and a Google SWE posting were
    both dropped for offering a path we qualify for."""

    @pytest.mark.parametrize("description,expected", [
        ("Option 1: Bachelor's and 2 years experience. Option 2: 4 years experience.", 2),
        ("Minimum qualifications: 2 years of experience.\n"
         "Preferred qualifications: 5+ years of experience.", 2),
        ("Requirements: 5+ years of experience building distributed systems.", 5),
        ("Bachelor's degree required. No experience necessary.", None),
        ("3+ years of experience with Python.", 3),
        ("Minimum qualifications: 1 year of experience.\n"
         "Nice to have: 8+ years of experience.", 1),
        ("We need at least seven years of experience.", 7),
        ("Preferred qualifications: 4+ years of experience.", None),
    ])
    def test_lowest_required_path_wins(self, description, expected):
        assert FJ.min_years_required(description) == expected


class TestSeniorityTier:
    @pytest.mark.parametrize("title,description,expected", [
        ("Software Engineer, New Grad", "Bachelor's degree.", FJ.TIER_NEW_GRAD),
        ("Software Engineer I", "Entry level role. 0-2 years.", FJ.TIER_NEW_GRAD),
        ("Software Engineer", "Minimum: 1 year of experience.", FJ.TIER_ENTRY),
        ("Software Engineer", "Build backend services.", FJ.TIER_ENTRY),
        ("Software Engineer II", "Minimum qualifications: 2 years of experience.",
         FJ.TIER_EARLY_MID),
        # Two years is the top of the reachable band - the candidate has
        # exactly two - so a three-year posting is out of range.
        ("Software Engineer", "Minimum qualifications: 3 years of experience.",
         FJ.TIER_SENIOR),
        ("Software Engineer", "Minimum qualifications: 4 years of experience.",
         FJ.TIER_SENIOR),
        ("Senior Software Engineer", "5+ years.", FJ.TIER_SENIOR),
        ("Software Engineer", "Minimum qualifications: 6+ years of experience.",
         FJ.TIER_SENIOR),
    ])
    def test_tiers(self, title, description, expected):
        assert FJ.seniority_tier(title, description) == expected

    def test_the_reachable_band_stops_at_two_years(self):
        """The candidate has exactly two years, so a two-year bar is met and a
        three-year one is not. Admitting three-year roles produced resumes that
        scored badly for the honest reason that the tenure was not there."""
        assert not FJ._demands_too_many_years("Minimum: 2 years of experience.")
        assert FJ._demands_too_many_years("Minimum: 3 years of experience.")
        assert FJ.is_entry_level("Software Engineer", "Requires 2 years of experience.")
        assert not FJ.is_entry_level("Software Engineer", "Requires 3 years of experience.")

    def test_a_posting_that_states_no_experience_is_still_kept(self):
        """An unstated bar is not a high bar - tightening the ceiling must not
        start discarding the postings that never named one."""
        assert FJ.is_entry_level("Privacy Engineer", "Build privacy tooling. BS in CS.")

    def test_new_grad_and_entry_share_top_priority_ahead_of_early_mid(self):
        """Deliberate change: ENTRY used to sort below NEW_GRAD.

        A posting that states no experience requirement at all is classified
        ENTRY, and most postings state none - so ranking ENTRY second pushed
        every silent posting behind every one that happened to use the words
        "new grad", regardless of which was the better job. Silence is not a
        weaker signal than a label, so the two now compete on merit.
        """
        assert (FJ.TIER_PRIORITY[FJ.TIER_NEW_GRAD]
                == FJ.TIER_PRIORITY[FJ.TIER_ENTRY]
                < FJ.TIER_PRIORITY[FJ.TIER_EARLY_MID]
                < FJ.TIER_PRIORITY[FJ.TIER_SENIOR])

    def test_a_posting_stating_no_experience_is_reachable_and_top_priority(self):
        """The case the change exists for: no years mentioned anywhere."""
        tier = FJ.seniority_tier("Software Engineer", "Build and ship backend services.")
        assert tier in (FJ.TIER_NEW_GRAD, FJ.TIER_ENTRY)
        assert FJ.TIER_PRIORITY[tier] == 0


class TestStretchPostings:
    """A posting reachable only at the bottom of its own range is KEPT but
    ranked below every ordinary entry role. The user's call: "it can be
    considered, but give it low priority."
    """

    @pytest.mark.parametrize("description", [
        "Minimum qualifications: 2 to 5 years of experience.",
        "Minimum qualifications: 2-5 years of experience.",
        "Minimum: 1-3 years of experience.",
        "Requires 2 years of experience. Also 4 years of experience with Go.",
    ])
    def test_a_stretch_posting_is_recognised(self, description):
        assert FJ.is_stretch(description)

    @pytest.mark.parametrize("description", [
        "Minimum qualifications: 2 years of experience with Python.",
        "Entry level. 0-2 years of experience.",
        "Minimum: 1 year of experience.",
        "Build privacy tooling. BS in CS.",
    ])
    def test_a_role_squarely_in_range_is_not_a_stretch(self, description):
        assert not FJ.is_stretch(description)

    def test_an_explicit_range_is_visible_at_all(self):
        """_years_mentioned anchors on the word "years", which follows only the
        SECOND number, so "2 to 5 years" read as [2] and the commonest way of
        writing a range was invisible to exactly the check meant to catch it."""
        assert FJ._range_bounds("2 to 5 years of experience") == [2, 5]
        assert FJ._range_bounds("2-5 years of experience") == [2, 5]

    def test_a_range_unrelated_to_experience_is_ignored(self):
        """"Manage 2-5 direct reports" is not a tenure bar."""
        assert FJ._range_bounds("you will manage 2-5 engineers") == []

    def test_a_stretch_posting_is_still_kept(self):
        """The whole point: demoted, never discarded."""
        assert FJ.is_entry_level("Engineer", "Minimum: 2 to 5 years of experience.")

    def test_a_stretch_sorts_below_every_reachable_tier(self):
        assert FJ.TIER_STRETCH_RANK > FJ.TIER_PRIORITY[FJ.TIER_EARLY_MID]
        assert FJ.TIER_STRETCH_RANK > FJ.TIER_PRIORITY[FJ.TIER_ENTRY]
        assert FJ.TIER_STRETCH_RANK > FJ.TIER_PRIORITY[FJ.TIER_NEW_GRAD]

    def test_but_still_above_senior_which_is_dropped_entirely(self):
        assert FJ.TIER_STRETCH_RANK < FJ.TIER_PRIORITY[FJ.TIER_SENIOR]


class TestTitleSeniority:
    """A substring list missed "Staff Software Engineer" (it only knew "staff
    engineer") and any title STARTING with the word, so Staff+ roles were
    reaching the board tiered as entry level."""

    @pytest.mark.parametrize("title", [
        "Staff+ Software Engineer, Caching", "Staff Software Engineer, Growth",
        "Senior Software Engineer", "Sr. Backend Engineer", "Lead Engineer",
        "Principal Engineer", "Engineering Manager", "Director of Engineering",
        "Solutions Architect", "Software Engineering Intern", "Tech Lead, Payments",
        "Senior Member of Technical Staff",
    ])
    def test_senior_titles_are_recognised(self, title):
        assert FJ._title_is_senior(title)

    @pytest.mark.parametrize("title", [
        "Member of Technical Staff", "Member of Technical Staff, Full Stack Engineer",
        "Software Engineer", "Software Engineer II", "Software Engineer, New Grad",
        "Backend Engineer", "Data Scientist", "Software Engineer III",
    ])
    def test_individual_contributor_titles_are_kept(self, title):
        """"Member of Technical Staff" is a standard IC title at AI labs."""
        assert not FJ._title_is_senior(title)

    @pytest.mark.parametrize("title", [
        "Software Engineer III", "Machine Learning Engineer 5", "Software Engineer (L6)",
    ])
    def test_a_title_numeral_alone_never_makes_a_posting_senior(self, title):
        """A level is not a years requirement.

        The seniority cap is about years of experience, so a numeral in the
        title cannot decide the matter by itself - "Software Engineer III"
        asking for 2+ years is reachable. The description's experience floor
        decides, and the ranker's `senior_level` disqualifier covers postings
        that state no years at all.
        """
        assert not FJ._title_is_senior(title)
        assert FJ.is_entry_level(title, "You will need 2+ years of experience.")
        assert not FJ.is_entry_level(title, "You will need 6+ years of experience.")


class TestDeclaredLevel:
    """Government and staffing listings publish the whole labor-category rate
    card, so the lowest year figure is 0 even when the advertised role is the
    Expert one. A B4Corp posting tiered as new_grad and scored 21%."""

    @pytest.mark.parametrize("description", [
        "Position Level: Level 2 - Expert\nJunior (0-2 years experience)",
        "Labor Category: Software Engineer\nPosition Level: Senior",
        "Job Level: Principal",
    ])
    def test_a_declared_senior_level_beats_the_year_arithmetic(self, description):
        assert FJ.declares_senior_level(description)
        assert FJ.seniority_tier("Software Engineer", description) == FJ.TIER_SENIOR

    @pytest.mark.parametrize("description", [
        "Position Title: Software Developer\nMinimum qualifications: 2 years.",
        "We are hiring a backend engineer. Minimum: 1 year of experience.",
        "Role: Full Stack Engineer\nBachelor degree required.",
        "Our senior leadership team is supportive.",
    ])
    def test_ordinary_postings_are_unaffected(self, description):
        assert not FJ.declares_senior_level(description)

    def test_a_declaration_may_not_span_a_line_break(self):
        """The separator allowed \\s, so it crossed newlines and paired a
        heading with the first word of the next line. Samsara's "Software
        Engineer I - New Grad, SF" was dropped because "Minimum requirements
        for the role:" was followed by "Current Senior pursuing a Bachelor's
        degree" - a sentence that says the exact opposite."""
        text = ("Minimum requirements for the role:\n"
                "Current Senior pursuing a Bachelor's degree in Computer Science")
        assert not FJ.declares_senior_level(text)
        assert FJ.is_entry_level("Software Engineer I - New Grad, SF", text)

    @pytest.mark.parametrize("description", [
        "Requirements for the role:\nGraduating senior enrolled in a CS program",
        "For this role: rising seniors pursuing a BS are encouraged to apply",
        "Job: open to college seniors studying computer science",
    ])
    def test_a_fourth_year_student_is_not_a_senior_engineer(self, description):
        """"Senior" is also the last year of a US degree, where it is the
        strongest new-grad signal a posting can carry."""
        assert not FJ.declares_senior_level(description)

    def test_a_genuinely_senior_role_is_still_caught(self):
        """The student carve-out reads the match, not the whole posting, so
        campus-recruiting boilerplate elsewhere cannot launder a senior role."""
        text = ("Position Level: Senior\nWe also run a programme for "
                "graduating seniors pursuing a BS, advertised separately.")
        assert FJ.declares_senior_level(text)


# ── sponsorship ─────────────────────────────────────────────────────
class TestSponsorship:
    @pytest.mark.parametrize("description", [
        "We are unable to provide visa sponsorship for this role.",
        "We cannot offer sponsorship at this time.",
        "This role does not provide visa sponsorship.",
        "No visa sponsorship is available.",
        "Sponsorship is not available for this position.",
        "Applicants must be authorized to work in the U.S. without sponsorship "
        "now or in the future.",
        "We will not sponsor H1B visas.",
        "US citizens only due to federal contract.",
        "This position requires access to information protected under ITAR requirements.",
    ])
    def test_explicit_refusals_are_dropped(self, description):
        assert FJ.requires_no_sponsorship("Software Engineer", description)

    def test_export_control_boilerplate_is_not_a_visa_refusal(self):
        """"...under U.S. export laws WITHOUT SPONSORSHIP for an export license"
        is a sentence about export licences. It was discarding 132 postings at
        companies like Cloudflare that sponsor readily."""
        assert not FJ.requires_no_sponsorship(
            "Software Engineer",
            "Authorization to receive software or technology controlled under "
            "these U.S. export laws without sponsorship for an export license.")

    @pytest.mark.parametrize("description", [
        "We welcome applicants requiring visa sponsorship.",
        "We are happy to sponsor visas for exceptional candidates.",
        "Build backend services with Go.",
    ])
    def test_sponsoring_and_neutral_postings_are_kept(self, description):
        """"appliCANTs" contains "cant", which matched a negation pattern that
        lacked a word boundary."""
        assert not FJ.requires_no_sponsorship("Software Engineer", description)


# ── staffing agencies ───────────────────────────────────────────────
class TestStaffingAgencies:
    """The advertised employer is not the real one, so the role, team and stack
    are whatever an unnamed client needs and the resume cannot be tailored
    honestly."""

    @pytest.mark.parametrize("company", [
        "Monarch Recruiters", "7Seventy Recruiting", "Amberes Recruitment",
        "Professional Search Group - OC", "Prowess Consulting", "Tech Consulting",
        "Randstad", "TEKsystems", "Insight Global", "Diverse Lynx", "Collabera",
    ])
    def test_named_agencies_are_dropped(self, company):
        assert FJ.is_staffing_agency(company)

    @pytest.mark.parametrize("company", [
        "Tata Consultancy Services", "Capgemini", "HCLTech", "PwC", "Infosys",
        "Accenture", "Cognizant", "Wipro", "Deloitte",
    ])
    def test_it_consultancies_are_employers_not_agencies(self, company):
        """These hire onto their own payroll and are among the largest H1B
        sponsors in the US, so they are kept. Grouping them with body shops
        conflated 'places contractors at an unnamed client' with 'runs its own
        delivery teams'. Flip EXCLUDE_IT_CONSULTANCIES to exclude them."""
        assert FJ.is_it_consultancy(company)
        assert not FJ.is_staffing_agency(company)

    def test_the_consultancy_switch_still_works(self, monkeypatch):
        monkeypatch.setattr(FJ, "EXCLUDE_IT_CONSULTANCIES", True)
        assert FJ.is_staffing_agency("Tata Consultancy Services")
        assert FJ.is_staffing_agency("Capgemini")

    @pytest.mark.parametrize("description", [
        "Our client is a seed-stage, venture-backed startup building simulation software.",
        "$65,000 starting salary with our client partner after a paid training program.",
        "Our client, a Fortune 500 bank, seeks a backend engineer.",
        "This is a corp to corp opportunity.",
        "W2 only, no third party candidates.",
        "Contract duration: 12 months at the client's site.",
    ])
    def test_placement_wording_in_the_body_is_dropped(self, description):
        assert FJ.is_staffing_agency("Some Firm", description)

    @pytest.mark.parametrize("company", [
        "Meta", "datadog", "Scale AI", "IBM", "Goldman Sachs", "Wealthfront",
        "Amazon Web Services (AWS)", "Snap Inc.", "Reddit, Inc.", "MSCI Inc.",
        "S&P Global", "Expedia Group", "BAE Systems, Inc.", "L3Harris Technologies",
        "anthropic", "stripe",
    ])
    def test_real_employers_are_kept(self, company):
        """"Inc", "Group", "Technologies" and "Solutions" are not agency
        markers - a company-name pattern broad enough to catch body shops by
        shape alone dropped every one of these."""
        assert not FJ.is_staffing_agency(company)

    @pytest.mark.parametrize("description", [
        "Educate our clients on the use of the platform.",
        "Help our clients turn their savings into long-term wealth.",
        "Coordinate with product owners and third-party vendor support teams.",
        "Collaborate with managed service providers and third-party vendors.",
    ])
    def test_a_product_company_talking_about_its_customers_is_kept(self, description):
        """Plural "our clients" and "third-party vendors" are ordinary language;
        they matched Datadog, Wealthfront, IBM, Scale AI, Goldman Sachs and Meta."""
        assert not FJ.is_staffing_agency("Datadog", description)

    def test_contract_terms_no_longer_count_as_sponsorship_signals(self):
        """"corp to corp" and "w2 contract" were promoting the very listings
        that are now excluded."""
        assert not FJ.is_h1b_friendly("Some Firm", "This is a corp to corp w2 contract role.")


# ── salary floor ────────────────────────────────────────────────────
class TestSalaryFloor:
    @pytest.mark.parametrize("text,expected", [
        ("Salary: $120,000 - $160,000 per year", 120000),
        ("Compensation: $95,000", 95000),
        ("$120K - $160K", 120000),
        ("USD 130,000 annually", 130000),
        ("The range is $180,000 to $220,000", 180000),
        ("Pay: $65/hour", 65 * 2080),
        ("$60 per hour depending on experience", 60 * 2080),
        ("Up to $250,000", 250000),
    ])
    def test_the_lower_bound_is_what_the_posting_commits_to(self, text, expected):
        assert FJ.salary_floor(text) == expected

    @pytest.mark.parametrize("text", [
        "Build backend services with Go and Postgres.",
        "We serve 12,000 banks across 200 countries.",
        "Series B, $50 million raised.",
        "",
    ])
    def test_text_with_no_salary_returns_none(self, text):
        """None means "not stated", which is different from zero."""
        assert FJ.salary_floor(text) is None

    def test_a_posting_quoting_nothing_is_kept(self):
        """Most good postings omit pay. Dropping them would cost far more than
        the filter saves, so silence passes - the same way the sponsorship
        check treats silence."""
        assert FJ.meets_salary_floor("Software Engineer", "Build APIs.", 80000)

    def test_a_posting_below_the_floor_is_dropped(self):
        assert not FJ.meets_salary_floor(
            "Software Engineer", "Salary: $55,000 per year", 80000)

    def test_a_posting_at_or_above_the_floor_is_kept(self):
        assert FJ.meets_salary_floor(
            "Software Engineer", "Salary: $80,000 per year", 80000)
        assert FJ.meets_salary_floor(
            "Software Engineer", "Salary: $145,000 - $190,000", 80000)

    def test_a_range_is_judged_on_its_TOP(self):
        """Deliberate reversal: this used to be judged on the lower bound.

        For experience the floor decides eligibility; for pay the ceiling
        decides whether the job is worth having. Judging pay on the bottom
        dropped 607 of 916 salary rejections in the 2026-08-14 scrape, among
        them a Databricks "AI Engineer" at $117,300-$201,650 and a Twilio
        "Software Engineer (L2)" at $116,960-$171,900 - both well above the cap
        at the top of their band. A wide range is usually one requisition
        covering several levels, exactly like a "2 to 7 years" posting.
        """
        assert FJ.meets_salary_floor(
            "Software Engineer", "$60,000 - $200,000", 80000)
        assert FJ.meets_salary_floor(
            "AI Engineer", "$117,300 - $201,650", 120000)

    def test_a_posting_whose_best_figure_is_still_low_is_dropped(self):
        """The ceiling rule widens the net; it does not remove the floor."""
        assert not FJ.meets_salary_floor(
            "Technical Support Engineer 1", "$60,000 - $66,000", 120000)

    @pytest.mark.parametrize("text,expected", [
        ("$120,000 - $180,000", 180000),
        ("$117,300 - $201,650", 201650),
        ("Up to $250,000", 250000),
        ("Build backend services with Go.", None),
    ])
    def test_the_ceiling_reads_the_top_of_the_range(self, text, expected):
        assert FJ.salary_ceiling(text) == expected

    def test_zero_disables_the_filter(self):
        assert FJ.meets_salary_floor("SWE", "Salary: $30,000", 0)
        assert FJ.meets_salary_floor("SWE", "Salary: $30,000", None)


# ── citizenship and clearance ───────────────────────────────────────
class TestCitizenshipAndClearance:
    """Roles restricted to US persons cannot be taken on an H1B."""

    @pytest.mark.parametrize("description", [
        "U.S. citizens only.", "US citizenship required for this position.",
        "Must be a U.S. citizen.", "Active clearance required.",
        "Security clearance required.", "This role requires an active clearance.",
        "Green card holders only.", "Permanent residents only.",
        "This position is subject to ITAR requirements.",
    ])
    def test_restricted_roles_are_dropped(self, description):
        assert FJ.requires_no_sponsorship("Software Engineer", description)


# ── discipline ──────────────────────────────────────────────────────
class TestDiscipline:
    """`always_allow_titles` passes anything containing "new grad", which
    admitted every new-grad opening at hardware-heavy employers."""

    @pytest.mark.parametrize("title", [
        "New Graduate Engineer, Mechanical (Starlink)",
        "December 2026 New Graduate Engineer, Propulsion",
        "Entry Level - Laser Production Technician",
        "(Entry Level) Production Technician - PCBA",
        "ENGINEER - RESEARCH ENGINEER - Turbomachinery Aerodynamics",
        "Field Service Engineer",
    ])
    def test_non_software_disciplines_are_dropped(self, title):
        assert FJ.is_off_discipline(title)

    @pytest.mark.parametrize("title", [
        "Offensive Hardware Security Engineer, Platform Security",
        "Platform Security Engineer, OpenBMC",
        "Software Engineer, New Grad", "Data Scientist, Marketing",
        "ML Systems Engineer", "Entry Level Software Developer", "Backend Engineer",
        "New Graduate Engineer, Electrical - Satellites",
    ])
    def test_software_adjacent_titles_are_kept(self, title):
        assert not FJ.is_off_discipline(title)
