import pytest

from grantfinda_collector import rules


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Winners receive up to $50,000 in grant funding.", (None, 50000, "USD", "Up to $50,000")),
        ("A grant of ₦5 million for each startup.", (5000000, 5000000, "NGN", "₦5,000,000")),
        ("Grants of N2,500,000 are available.", (2500000, 2500000, "NGN", "₦2,500,000")),
        ("Funding between €10,000 and €60,000 per project.", (10000, 60000, "EUR", "€10,000 – €60,000")),
        ("Awards range from $10,000 - 50,000 each.", (10000, 50000, "USD", "$10,000 – $50,000")),
        ("Prize money: USD 25,000 for the winner.", (25000, 25000, "USD", "$25,000")),
        ("Total prize of 1.5 million naira.", (1500000, 1500000, "NGN", "₦1,500,000")),
        ("A grant of up to £30k.", (None, 30000, "GBP", "Up to £30,000")),
    ],
)
def test_parse_amounts(text, expected):
    a = rules.parse_amounts(text)
    assert (a["amount_min"], a["amount_max"], a["currency"], a["amount_text"]) == expected


def test_fee_amount_is_not_taken_as_funding():
    a = rules.parse_amounts("Pay a ₦2,500 processing fee to receive your ₦50,000 grant.")
    assert a["amount_max"] == 50000 and a["currency"] == "NGN"


def test_no_amount():
    assert rules.parse_amounts("Mentoring and training for founders.")["amount_max"] is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Application deadline: 31 January 2027.", ("2027-01-31", False)),
        ("Applications close on March 5, 2027 at midnight.", ("2027-03-05", False)),
        ("Deadline: 15th Feb. 2027", ("2027-02-15", False)),
        ("Submit by 2027-04-30.", ("2027-04-30", False)),
        ("Deadline 25/03/2027", ("2027-03-25", False)),
        ("Deadline 03/04/2027", (None, False)),  # ambiguous day/month: never guessed
        ("The programme started on 1 June 2026 with 40 startups.", (None, False)),  # no deadline context
        ("Applications are reviewed on a rolling basis.", (None, True)),
    ],
)
def test_parse_deadline(text, expected):
    assert rules.parse_deadline(text) == expected


def test_emails():
    assert rules.find_emails("Contact a@b.org or A@B.org, or x@gmail.com. logo@2x.png") == ["a@b.org", "x@gmail.com"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("There is no application fee.", False),
        ("Applying is free.", False),
        ("The Foundation never charges application fees.", False),
        ("A non-refundable application fee of $50 applies.", True),
        ("Pay a ₦2,500 processing fee to release your funds.", True),
        ("Registration fee: N5,000.", True),
        ("Apply online before the deadline.", None),
    ],
)
def test_application_fee(text, expected):
    assert rules.detect_application_fee(text) is expected


def test_guess_type():
    assert rules.guess_type("Lagos Startup Pitch Competition", "") == "pitch_competition"
    assert rules.guess_type("Google for Startups Accelerator Africa", "") == "accelerator"
    assert rules.guess_type("Echoing Green Fellowship", "") == "fellowship"
    assert rules.guess_type("Hult Prize 2027", "") == "prize"
    assert rules.guess_type("Research Grant Call", "") == "grant"
    assert rules.guess_type("Something", "") is None


def test_eligibility_guesses():
    assert rules.guess_eligibility("Open to Nigerian youth.")["eligible_countries"] == ["NG"]
    africa = rules.guess_eligibility("Open to entrepreneurs across Africa.")
    assert africa["nigerians_eligible"] is True and africa["scope"] == "africa"
    assert rules.guess_eligibility("Open to applicants worldwide.")["eligible_countries"] == ["ALL"]
    assert rules.guess_eligibility("Only citizens of Kenya may apply.")["nigerians_eligible"] is False
    assert rules.guess_eligibility("Applicants from all African countries except Nigeria are eligible.")["nigerians_eligible"] is False
    assert rules.guess_eligibility("A programme for founders.")["nigerians_eligible"] is None


def test_open_call_detection():
    assert rules.looks_like_open_call("Applications are now open for the 2027 cohort.")
    assert not rules.looks_like_open_call("Applications are closed. Results soon.")
    assert not rules.looks_like_open_call("About our foundation and its history.")


def test_template_summary_is_two_sentences_max():
    item = {"funder": "Example Foundation", "opportunity_type": "grant", "applicant_types": ["startup", "sme"],
            "scope": "africa", "amount_text": "Up to $5,000", "deadline": "2027-03-01", "rolling": False}
    s = rules.template_summary(item)
    assert s == "Example Foundation: grant for startups and small businesses across Africa. Funding: Up to $5,000; closes 1 March 2027."


def test_amounts_without_funding_wording_or_perks_are_not_guessed():
    assert rules.parse_amounts("Each company gets access to $12M+ in free credits and deals.")["amount_max"] is None
    assert rules.parse_amounts("Our alumni have raised $2 billion.")["amount_max"] is None
    assert rules.parse_amounts("The office costs $300 a month.")["amount_max"] is None


def test_funder_guess_ignores_programme_names_and_equity_wording():
    from grantfinda_collector.enrich import _funding_model

    assert rules.guess_funder("UNCCD Land Hero 2027", "The Land Heroes Life Programme supports young people.") is None
    assert rules.guess_funder("Greenfield Foundation Agritech Grant", "") == "Greenfield Foundation"
    assert _funding_model("grant", "A grant promoting gender equity in farming.") == "non_dilutive"
    assert _funding_model("accelerator", "We invest $500,000 in exchange for 7% equity.") == "equity"
    assert _funding_model("accelerator", "Equity-free grant of $20,000 plus an equity investment option.") == "mixed"
