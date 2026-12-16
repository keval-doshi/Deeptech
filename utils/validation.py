"""Small, explicit server-side validators for form and JSON input."""
import re
import unicodedata
from datetime import date
from urllib.parse import urlsplit

# Local part: no leading, trailing or doubled dots. Domain: dot-separated
# labels that don't start or end with a hyphen (rejects a..b@x.com, x@-x.com).
EMAIL_RE = re.compile(r"^(?!\.)(?!.*\.\.)[A-Za-z0-9._%+-]+(?<!\.)@"
                      r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}$")
HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$", re.IGNORECASE)
OTHER_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)  # javascript:, data:, ftp: ...
URL_RE = re.compile(r"^https?://[^\s/$.?#][^\s]*$", re.IGNORECASE)
LINKEDIN_RE = re.compile(r"^https://([a-z]{2,3}\.)?linkedin\.com/", re.IGNORECASE)


class ValidationError(ValueError):
    def __init__(self, errors):
        super().__init__("Invalid input")
        self.errors = errors  # {field: message}


class Validator:
    """Collects errors across fields so forms can show them all at once."""

    def __init__(self, data):
        self.data = data or {}
        self.errors = {}
        self.clean = {}

    def _raw(self, field):
        value = self.data.get(field)
        if isinstance(value, str):
            value = value.strip()
        return value

    def text(self, field, label, required=True, min_len=0, max_len=255, multiline=False):
        value = self._raw(field)
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            self.clean[field] = "" if not required else None
            return self
        if not isinstance(value, str):
            self.errors[field] = f"{label} must be text."
            return self
        if not multiline:
            value = " ".join(value.split())
        if len(value) < min_len:
            self.errors[field] = f"{label} must be at least {min_len} characters."
        elif len(value) > max_len:
            self.errors[field] = f"{label} must be at most {max_len} characters."
        self.clean[field] = value
        return self

    def email(self, field, label="Email", required=True):
        self.text(field, label, required=required, max_len=254)  # the longest valid address
        value = self.clean.get(field)
        if value and field not in self.errors:
            if not EMAIL_RE.match(value):
                self.errors[field] = "Enter a valid email address."
            self.clean[field] = value.lower()
        return self

    def url(self, field, label, required=False, linkedin=False):
        self.text(field, label, required=required, max_len=255)
        value = self.clean.get(field)
        if value and field not in self.errors:
            lowered = value.lower()
            if not lowered.startswith(("http://", "https://")):
                if OTHER_SCHEME_RE.match(value):  # never turn "javascript:..." into "https://javascript:..."
                    self.errors[field] = f"Enter a valid {label.lower()} URL starting with https://."
                    return self
                value = "https://" + value
            elif linkedin and lowered.startswith("http://"):
                value = "https://" + value[len("http://"):]  # LinkedIn is https-only
            if not URL_RE.match(value) or not _valid_host(value):
                self.errors[field] = f"Enter a valid {label.lower()} URL."
            elif linkedin and not LINKEDIN_RE.match(value):
                self.errors[field] = "Enter a linkedin.com profile URL."
            self.clean[field] = value
        return self

    def integer(self, field, label, required=False, min_value=None, max_value=None):
        value = self._raw(field)
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            self.clean[field] = None
            return self
        text = str(value).replace(",", "")
        # ASCII digits only: int() would also accept other scripts' digits.
        if isinstance(value, bool) or not re.fullmatch(r"-?[0-9]+", text):
            self.errors[field] = f"{label} must be a whole number."
            return self
        number = int(text)
        if min_value is not None and number < min_value:
            self.errors[field] = f"{label} must be at least {min_value:,}."
        elif max_value is not None and number > max_value:
            self.errors[field] = f"{label} must be at most {max_value:,}."
        self.clean[field] = number
        return self

    def choice(self, field, label, choices, required=True):
        value = self._raw(field)
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)  # JSON clients send ids as numbers; choices are strings
        if value in (None, ""):
            if required:
                self.errors[field] = f"Select a {label.lower()}."
            self.clean[field] = None
            return self
        if value not in choices:
            self.errors[field] = f"Select a valid {label.lower()}."
        self.clean[field] = value
        return self

    def boolean(self, field):
        value = self.data.get(field)
        if isinstance(value, str):
            value = value.strip().lower()
        self.clean[field] = value in (True, "true", "on", "1", 1, "yes")
        return self

    def password(self, field="password", confirm_field=None):
        value = self.data.get(field) or ""
        if len(value) < 10:
            self.errors[field] = "Use at least 10 characters."
        elif len(value) > 128:
            self.errors[field] = "Use at most 128 characters."
        elif not value.strip():
            self.errors[field] = "A password can't be only spaces."
        elif not any(c.isalpha() for c in value) or not any(not c.isalpha() and not c.isspace() for c in value):
            self.errors[field] = "Mix letters with numbers or symbols."
        if confirm_field and value != (self.data.get(confirm_field) or ""):
            self.errors[confirm_field] = "Passwords do not match."
        self.clean[field] = value
        return self

    def check(self):
        if self.errors:
            raise ValidationError(self.errors)
        return self.clean


def _valid_host(url):
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises ValueError for a non-numeric port)
    except ValueError:
        return False
    return bool(parts.hostname and HOST_RE.match(parts.hostname))


MAX_DB_INT = 2**31 - 1  # largest id / page number the database integer columns hold


def to_int(value, default=None, max_value=MAX_DB_INT):
    """A non-negative ASCII whole number no larger than max_value, else default.

    Safer than int(): "²".isdigit() is True yet int("²") raises, and an
    out-of-range number makes PostgreSQL fail the whole query.
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if 0 <= value <= max_value else default
    text = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9]{1,18}", text):
        return default
    number = int(text)
    return number if number <= max_value else default


def year_bounds():
    return 1950, date.today().year


def slugify(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return value[:80] or "startup"


def like_escape(term):
    """Escape LIKE wildcards in user search input."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
