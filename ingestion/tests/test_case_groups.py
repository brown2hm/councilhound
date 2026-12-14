"""Companion zoning cases (councilhound.case_groups)."""
from councilhound.case_groups import case_core, lead_rank, same_applicant
from councilhound.db.models import CityProject


def test_same_applicant_ignores_corporate_words_and_numerals():
    assert same_applicant("TPC Freedom I LC", "TPC Freedom II LC")
    assert same_applicant("K. Hovnanian at Lincoln Park II, LLC", "K. Hovnanian at Lincoln Park, LLC")
    assert same_applicant("The Board of Supervisors of Fairfax County",
                          "INOVA Health Care Services and The Board of Supervisors of Fairfax County, Virginia")
    assert not same_applicant("Kingstowne M&N LP and Federal Realty Partners LP",
                              "BP Kingstowne Office Building T LLC")
    assert not same_applicant(None, "Pulte Home Company, LLC")


def test_case_core_and_lead():
    assert case_core("fdpa-2011-pr-011-03-002") == "2011-pr-011"
    assert case_core("pca-75-2-016-05") == "75-2-016"
    assert case_core("x") is None
    cases = [CityProject(external_slug=s) for s in ("fdp-2025-dr-00021", "rz-2025-dr-00021", "pca-80-c-028-08")]
    assert min(cases, key=lead_rank).external_slug == "rz-2025-dr-00021"


def test_shared_model_registers_the_county_grouper():
    from councilhound import shared_model

    assert "fairfax_county_va" in shared_model.GROUPERS
    assert "fairfax_city_va" not in shared_model.GROUPERS
