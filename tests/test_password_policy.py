"""app/password_policy.py: each rule with a password it refuses and one it takes."""
import pytest

from app import password_policy as pp

CONTEXT = ("nordwind-ops", "Nordwind Handel GmbH", "billing@nordwind.example")
GOOD = "seven grey herons cross the canal"


@pytest.fixture
def broken_list(monkeypatch, tmp_path):
    def use(text):
        path = tmp_path / "list.txt"
        if text is not None:
            path.write_text(text)
        monkeypatch.setattr(pp, "LIST_PATH", path)
        pp.common_digests.cache_clear()
    yield use
    pp.common_digests.cache_clear()


def test_a_long_passphrase_passes():
    pp.check(GOOD, *CONTEXT)
    pp.check("kv7-Tbn2-qLw9xR", *CONTEXT)  # 15 characters, no word at all


@pytest.mark.parametrize("password, word", [
    ("kv7-Tbn2-qLw9x", "at least 15"),
    ("x" * 10 + "ä" * 40, "at most 72 bytes"),
    ("seven grey\0herons cross", "NUL"),
    ("123456789012345", "common or leaked"),
    ("passwordpassword", "common or leaked"),
    ("PasswordPassword", "common or leaked"),
    ("NordwindHandel2026", "company name"),
    ("nordwind-ops-nordwind-ops", "company name"),
    ("MolTrust-Reseller-2026", "company name"),
])
def test_a_weak_password_is_refused_and_not_quoted(password, word):
    with pytest.raises(pp.WeakPassword) as e:
        pp.check(password, *CONTEXT)
    assert word in str(e.value) and password not in str(e.value)


def test_the_company_name_may_be_part_of_a_password_that_is_long_without_it():
    pp.check("nordwind: seven grey herons", *CONTEXT)


def test_the_context_belongs_to_the_account():
    pp.check("NordwindHandel2026", "acme", "Acme AG", None)


def test_sixty_four_characters_are_accepted():
    pp.check(("seven grey herons cross the canal " * 2)[:64], *CONTEXT)


def test_a_generated_start_password_is_random_and_passes():
    made = {pp.new_start_password() for _ in range(500)}
    assert len(made) == 500
    for password in made:
        pp.check(password, *CONTEXT)
        # 25 characters out of 31 are 123 bits. None of them is easily misread.
        assert len(password.replace("-", "")) == 25 and not set(password) & set("01ilo")


def test_the_list_covers_more_than_the_3000_entries_asvs_names():
    assert len(pp.common_digests()) > 3000


@pytest.mark.parametrize("text", [None, "", "# entries: 2\n0123456789abcdef\n", "0123456789abcdef\n",
                                  "# entries: 0\n"])
def test_an_incomplete_list_accepts_no_password(broken_list, text):
    broken_list(text)
    with pytest.raises(pp.ListUnavailable):
        pp.check(GOOD, *CONTEXT)


def test_a_complete_list_is_read(broken_list):
    broken_list(f"# entries: 1\n{pp.digest(pp.normalise(GOOD))}\n")
    with pytest.raises(pp.WeakPassword):
        pp.check(GOOD, *CONTEXT)
    pp.check("violet tram stops at seven bridges", *CONTEXT)
