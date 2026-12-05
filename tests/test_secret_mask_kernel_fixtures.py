"""One masker (frame pipeline T4, 2026-12-05): every fixture of the kernel's former masker
(imperal_kernel/core/repo_memory.py tests: test_repo_memory_store, test_frame_speed_1028, test_external_tools_unit),
held by the SDK's. Same meaning -- the secret is gone, the rest stays -- in the SDK's mask format (<redacted:kind>)."""
import time

import pytest

from imperal_sdk.secret_mask import is_code_path, scrub_file_text, scrub_secrets as s

GONE = [
    ("api_key=sk-abc123def456ghi", "sk-abc123def456ghi"),
    ("AKIAIOSFODNN7EXAMPLE here", "AKIAIOSFODNN7EXAMPLE"),
    ("connect via postgres://myuser:mypass@dbhost:5432/app", "mypass"),
    ('config: {"token":"abc123def456ghi"}', "abc123def456ghi"),
    ("Authorization: Bearer eyJhbGciOi.J9.sig", "eyJhbGciOi"),
    ("stripe key sk_live_abcdefghij1234567890 in use", "sk_live_abcdefghij1234567890"),
    ("AIzaSyA1234567890abcdefghijklmnopqrstuv key", "AIzaSyA1234567890abcdefghijklmnopqrstuv"),
    ("DB_PASS: v1x", "v1x"), ("PGPASSWORD=v1x", "v1x"), ("spring.datasource.password=hunter2", "hunter2"),
    ("DB_PASS=$ecret", "$ecret"), ("password=a,b;c", "a,b;c"), ('api_key = "sk1"', "sk1"),
    ("a_key=1&password=x1", "x1"), ("q?monkey=1&token=abc&x=2", "abc"),
    ("token=f(x)&password=s3c", "s3c"), ("api_key=os.environ[k];secret=s3c", "s3c"),
    ("-----BEGIN RSA PRIVATE KEY-----\nb3Blbn no footer", "b3Blbn"), ("redis://:pw1@10.0.0.1:6379/0", "pw1"),
    ('curl -H "Authorization: Basic dXNlcjpwYXNz" https://x', "dXNlcjpwYXNz"),
    ("token = 'sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234567890'", "sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234567890"),
    ("API_KEY=sk-live-ABC123 email=x", "sk-live-ABC123"),
    ("auth: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc123DEFghi", "eyJhbGciOiJIUzI1NiJ9"),
    ('"private_key_id": "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b"', "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b"),
    ("password: hunter", "hunter"), ("secret: plainword", "plainword"), ("DB_PASS=hunter2", "hunter2"),
]
KEEP = ["just a normal note", "pw=a,b;c", "token = get_token()", 'password = os.environ["X"]', "self.token = token",
        "repo_key: 0a1b2c3d4e5f", "input_tokens: 5000", "bypass: true", "HEAD=0123456789abcdef", "10.0.0.1:6379",
        "DB_PASS=$DB_PASS", "password=${DB_PASSWORD}"]
CODE_KEEP = ["def login(password: str, token: str):", "  password: string;", '"password": password_hash,',
             "auth_token=self.token"]


@pytest.mark.parametrize("text,secret", GONE)
def test_the_kernels_secret_shapes_are_masked(text, secret):
    out = s(text)
    assert secret not in out and "<redacted:" in out, out


@pytest.mark.parametrize("text", KEEP)
def test_the_kernels_kept_texts_stay(text):
    assert s(text) == text


@pytest.mark.parametrize("text", CODE_KEEP)
def test_code_is_scrubbed_as_code(text):
    assert s(text, code=True) == text


def test_code_mode_still_masks_a_quoted_literal_and_long_userinfo_and_a_pem_whole():
    assert "abcdefghijk" not in s('api_key = "sk_live_abcdefghijk"', code=True)
    assert "pw" * 300 not in s("https://user:" + "pw" * 300 + "@host/x")
    pem = "a\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\nAAAAB3\n-----END OPENSSH PRIVATE KEY-----\nz"
    out = s(pem)
    assert out.startswith("a\n") and out.endswith("\nz") and "b3Blbn" not in out and "AAAAB3" not in out


def test_config_files_are_scrubbed_strictly_and_code_as_code():
    assert is_code_path("app/auth.py") and not is_code_path(".env") and not is_code_path("config.yaml")
    assert "hunter2" not in scrub_file_text("password: hunter2", "deploy/config.yaml")
    assert scrub_file_text("def f(password: str):", "app/auth.py") == "def f(password: str):"
    two = "=== app/auth.py (whole, 1 lines, as it is now) ===\ndef f(token: str): ...\n=== .env (2 lines) ===\nTOKEN=abc123"
    out = scrub_file_text(two)
    assert "def f(token: str)" in out and "abc123" not in out


def test_long_chains_of_pairs_and_hostile_input_stay_linear():
    assert s("monkey=1&" * 20000 + "password=x").endswith("password=<redacted:assigned-secret>")
    assert s("key=" * 20000).startswith("key=key=")
    for hostile in ["a." * 50000 + "x", "ab_" * 30000 + "=:", "x://" * 25000, "a:" * 50000 + "@", "pass=" * 20000,
                    "-----BEGIN PRIVATE KEY-----" * 5000, "authorization: " * 20000]:
        t = time.monotonic()
        s(hostile)
        assert time.monotonic() - t < 1.0, hostile[:12]


def test_a_text_is_masked_the_same_twice_and_empty_stays_empty():
    secret = "token = 'sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234567890'"
    assert s(secret) == s(secret) and "ABCDEFGHIJKLMNOPQRSTUVWX" not in s(secret)
    assert s("") == "" and s(None) == ""


@pytest.mark.parametrize("text,secret", [
    ("token={x};password=hunter", "hunter"),
    ("token=<tpl>&api_key=hunter2", "hunter2"),
    ("token=%(t)s,secret=plainword", "plainword"),
    ("token=$TOKEN;password=hunter", "hunter"),
    ("DB_PASS=db", "db"), ("API_KEY=string", "string"), ("SECRET=files", "files"),
])
def test_a_kept_value_never_hides_a_later_pair_and_a_type_word_is_no_shield_for_an_env_key(text, secret):
    """Security review 2026-12-05: a value judged not secret stops at , ; & so the next pair is read; a type word is
    kept only after ':' under a non-env key."""
    out = s(text)
    assert "<redacted:" in out and not out.endswith(secret) and f"={secret}" not in out, out


def test_code_mode_reads_the_pair_after_a_kept_code_value():
    out = s("token=self.token;api_key='sk1zz'", code=True)
    assert "sk1zz" not in out and out.startswith("token=self.token;")


@pytest.mark.parametrize("text", [
    "SECRET_NAME={x}|password=hunter", "token={x}+secret=hunter", "token={x}/api_key=hunter",
    "token=<t>:secret=hunter", "token={x})password=hunter", "token={x}secret=hunter", "MAX_TOKENS=<t>|token=hunter",
])
def test_a_pair_inside_a_kept_value_is_read_after_any_separator(text):
    """Security review of 6.18.0: a kept value (template, a setting about a secret) is read on from its next character,
    so a pair after | / + : ) or none is still masked."""
    out = s(text)
    assert "hunter" not in out and "<redacted:" in out, out


def test_a_secret_longer_than_the_scan_window_is_masked_to_its_end():
    from imperal_sdk.secret_mask import VALUE_SCAN_CHARS
    long = "A1b2" * (VALUE_SCAN_CHARS // 2)
    out = s(f"password={long} tail")
    assert long[-24:] not in out and long[:24] not in out and out.endswith(" tail")


def test_runs_of_kept_values_stay_linear():
    for hostile in ["SECRET_NAME={" * 20000, "token={x}" * 20000, "token=<" * 20000, "MAX_TOKENS=" * 20000]:
        t = time.monotonic()
        s(hostile)
        assert time.monotonic() - t < 1.0, hostile[:14]


@pytest.mark.parametrize("text,secret", [
    ("a.very.long.config.path.with.many.segments.here.and.more.db.password: Kq7L9xZ2mN8pQ4rT5vW", "Kq7L9xZ2mN8pQ4rT5vW"),
    ("x-" * 30 + "password=Kq7L9xZ2mN8pQ4rT5vW", "Kq7L9xZ2mN8pQ4rT5vW"),
    ("a.very.long.config.path.with.many.segments.here.and.more.db.password=hunter", "hunter"),
    ("SPRING.DATASOURCE.VERY.LONG.PREFIX.FOR.THE.TEST.ONLY.HERE.API_KEY = sk1zz", "sk1zz"),
])
def test_a_secret_name_after_a_long_dotted_or_hyphenated_prefix_is_still_read(text, secret):
    """Security review 2026-12-05: anchoring a key at the start of a name run must not let a prefix of more than 48
    characters hide the secret word."""
    out = s(text)
    assert secret not in out and "<redacted:" in out, out


def test_dots_and_hyphens_stay_linear():
    for hostile in ["a." * 50000 + "x", "a-" * 50000 + "x", "a.b-" * 25000 + "password=x" * 3]:
        t = time.monotonic()
        s(hostile)
        assert time.monotonic() - t < 1.0, hostile[:12]


@pytest.mark.parametrize("text,secret", [
    ("app.default_password=hunter", "hunter"),
    ("x.MAX_password=hunter", "hunter"),
    ("DEFAULT_PASSWORD=hunter", "hunter"),
    ("a_" * 30 + "password=hunter", "hunter"),
    ("password_" + "x" * 60 + "=hunter", "hunter"),
])
def test_exemptions_read_the_whole_name_and_no_prefix_or_suffix_hides_the_secret_word(text, secret):
    """Security review 2026-12-05: a match starting inside a name (after . _ -) is judged by the whole name; an
    underscore prefix or a long suffix never hides the secret word; DEFAULT_ is no exemption."""
    out = s(text)
    assert not out.endswith("=" + secret) and "<redacted:" in out, out


@pytest.mark.parametrize("text", ["MAX_TOKENS=5000", "MAX_PASSWORD_LENGTH=64", "MIN_PASSWORD_LEN=8"])
def test_a_measure_prefix_keeps_only_a_number(text):
    assert s(text) == text


def test_underscore_and_suffix_runs_stay_linear():
    for hostile in ["a_" * 50000 + "x", "password_" * 20000]:
        t = time.monotonic()
        s(hostile)
        assert time.monotonic() - t < 1.0, hostile[:12]


@pytest.mark.parametrize("text,secret", [
    ("MAX_X.password=123456", "123456"), ("MAX_X-password=123456", "123456"), ("NUM_A.token=482913", "482913"),
    ("x" * 120 + "_SECRET_NAME=hunter", "hunter"),
])
def test_an_exemption_is_read_from_the_secret_words_own_segment_and_fails_closed_past_the_walk_back(text, secret):
    """Security review 2026-12-05: a measure prefix in an EARLIER segment frees nothing; a name longer than the
    walk-back gets no exemption at all."""
    out = s(text)
    assert not out.endswith("=" + secret) and "<redacted:" in out, out


def test_settings_about_a_secret_in_their_own_segment_still_stay():
    for text in ("MAX_PASSWORD_LENGTH=64", "MIN_PASSWORD_LEN=8", "MAX_TOKENS=5000", "SECRET_NAME={x}", "a.SECRET_NAME=x",
                 "input_tokens: 5000"):
        assert s(text) == text, text
