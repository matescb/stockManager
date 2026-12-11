from __future__ import annotations

import urllib.parse
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: str = "dev"
    # DATABASE_URL may be supplied directly (dev / CI / test) or assembled
    # at runtime from the discrete POSTGRES_* parts below (prod compose).
    # The model_validator handles the assembly; if DATABASE_URL is given
    # explicitly it wins unchanged — backward-compat with every existing
    # TEST_DATABASE_URL caller and with docker-compose.yml (dev).
    DATABASE_URL: str = ""

    # Discrete Postgres connection parts.  Used by docker-compose.prod.yml
    # instead of interpolating the password directly into DATABASE_URL,
    # which would cause the password to appear verbatim in
    # `docker inspect` output (INFRA2-005).
    POSTGRES_USER: str = ""
    POSTGRES_PASSWORD: str = ""
    POSTGRES_DB: str = ""
    POSTGRES_HOST: str = "db"
    POSTGRES_PORT: str = "5432"
    SESSION_SECRET: str = "dev-secret-change-me"
    PASSWORD_PEPPER: str = ""
    # Deployment-specific additions to the local weak-password blocklist.
    # Comma-separated in env, e.g. "stockmanager,customer-brand,internal-code".
    EXTRA_WEAK_PASSWORDS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    SESSION_COOKIE_NAME: str = "stockmgr_session"
    SESSION_LIFETIME_DAYS: int = 30
    # Sliding-expiry idle window. A session idle longer than this is
    # rejected even when the absolute lifetime has not elapsed.
    SESSION_IDLE_HOURS: int = Field(default=24, gt=0)
    # Workspace invitations expire after this many days. Operators may
    # tune this without a release; restart the backend for the env
    # override to be picked up by the cached Settings instance.
    INVITATION_TTL_DAYS: int = Field(default=14, gt=0)
    # Cadence (seconds) of the backend-cron-sessions expired-session
    # purge job. DB-007 / issue #98. Knob exists so tests can shorten
    # it; ops should not need to touch it. 0 disables the periodic task
    # entirely (the migration's index still exists, so a one-off SQL
    # still benefits).
    SESSION_PURGE_INTERVAL_SECONDS: int = Field(default=3600, ge=0)
    # Cadence (seconds) of the password-reset token purge worker. 0
    # disables the periodic password-reset purge.
    PASSWORD_RESET_PURGE_INTERVAL_SECONDS: int = Field(default=3600, ge=0)
    UPLOAD_DIR: str = "/data/uploads"
    # Per-upload size cap. nginx (in web container) and Apache (in front)
    # both cap at 25 MiB, but FastAPI must enforce its own cap so a
    # direct hit on the backend port — or any future change to those
    # proxy limits — doesn't let a single request consume unbounded
    # memory. 10 MiB is plenty for part photos and most datasheets;
    # bigger PDFs that fail with 413 are the operator's signal to
    # compress or to bump this number.
    MAX_UPLOAD_BYTES: int = 10 * 1024 * 1024
    # Maximum size of a single Sentry envelope forwarded through
    # /api/sentry-tunnel, in bytes. Default 200 KiB. Real envelopes from
    # the React SDK are typically <50 KiB; this caps abuse without
    # truncating legitimate replays. The route is unauthenticated by
    # design (Sentry SDKs don't carry a session), so without this cap
    # the tunnel is an open ingress that anyone on the internet can
    # use to pump arbitrary bytes through this worker.
    SENTRY_TUNNEL_MAX_BYTES: int = 200 * 1024
    # Fernet key (urlsafe-base64-encoded 32 bytes) for encrypting
    # workspace-level secrets at rest: parts_provider_api_key,
    # parts_provider_api_secret, scanner_license_key.
    #
    # In prod the model validator below rejects an empty value — a
    # missing key fails the import loud rather than silently encrypting
    # under a fallback. In dev `app/core/secrets.py` generates a
    # per-process ephemeral key, so local runs work without a `.env`.
    #
    # Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    WORKSPACE_SECRETS_KEY: str = ""
    CORS_ORIGINS: str = "http://localhost:5173"
    # Sentry. Empty string → SDK is not initialised (no events sent, no
    # network egress, no performance overhead). Populate in .env.prod
    # only — leaving it unset in dev keeps local error stacks clean.
    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float | None = None
    # Email / SMTP for the email-verification flow (SEC2-014).
    # In dev (APP_ENV != "prod") the mail backend writes to stdout so the
    # verification link surfaces in container logs without an SMTP server.
    # In prod the model_validator below rejects any of SMTP_HOST / SMTP_USER /
    # SMTP_PASSWORD / MAIL_FROM / APP_BASE_URL being empty (or APP_BASE_URL
    # being the dev default), so a misconfigured deploy fails fast at boot
    # instead of silently falling through to the stdout backend and writing
    # the verification link to container logs (issue #281).
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    MAIL_FROM: str = "noreply@stockmanager.local"
    # Public-facing base URL for generating verification links.
    # In dev the default mirrors the Vite dev server; the prod validator
    # rejects this default (links must be on the public hostname).
    APP_BASE_URL: str = "http://localhost:5173"
    # Enable the two-step email-verification flow on signup (SEC2-014).
    # Defaults to True in prod, False elsewhere so the test suite can
    # use the old immediate-signup path without mocking mail.
    # Set SIGNUP_REQUIRE_EMAIL_VERIFICATION=true in .env.dev to opt in.
    SIGNUP_REQUIRE_EMAIL_VERIFICATION: bool = False
    # Release identifier — set to the git SHA at deploy time by compose.
    # Sentry groups issues per release and auto-resolves when a fixed
    # release ships.
    SENTRY_RELEASE: str = ""
    # Frontend DSN. Vite consumes it at build time; the backend reads it
    # only to allow-list the /api/sentry-tunnel forwarder against
    # exactly one Sentry project (the React one) instead of any
    # ingest.sentry.io URL the client cares to put in an envelope.
    VITE_SENTRY_DSN: str = ""

    # Mount the MCP server at /mcp (ADR-0030). On by default: the surface
    # is unreachable without a live personal access token, so an idle
    # mount costs nothing. Set MCP_ENABLED=false to take the endpoint off
    # the network entirely — it then 404s like any unrouted path, which
    # is the kill switch to reach for if an agent integration ever needs
    # to be stopped without a redeploy of the whole app.
    MCP_ENABLED: bool = True
    # The MCP `fetch_lcsc` tool, off by default. It drives EasyEDA's
    # endpoints, and EasyEDA's terms forbid access "by any robot, spider,
    # scraper ... or other automated means" without written permission.
    # The owner has parked agent use until that is settled; the tool stays
    # listed and refuses with `eda.lcsc_disabled`. The REST route behind
    # the UI button (an owner's own click) does not read this flag.
    MCP_FETCH_LCSC_ENABLED: bool = False

    # ---- Distributor quota for agent-path provider calls (SM-005) ----------
    # Only the agent tools (`catalog_lookup`) are paced and refused against
    # these; the UI, scan import and the `provider-refresh` job are not.
    # Minimum gap between two live calls to one provider from one
    # workspace. DigiKey suspends an application for ten minutes when a
    # per-second threshold is exceeded. A call sooner than this is refused
    # with `provider.pacing` and `retry_after_ms` (never slept on).
    PROVIDER_AGENT_MIN_SPACING_SECONDS: float = Field(default=1.0, ge=0, le=10)
    # Calls kept back from the day's allowance for the owner's own work.
    # Below this many remaining, agent tools refuse with
    # `provider.quota_reserve_reached`.
    PROVIDER_AGENT_QUOTA_RESERVE: int = Field(default=200, ge=0)
    # Published (DigiKey Product Information) or reported (Mouser, not
    # verified) daily allowance. Used only when no `X-RateLimit-Remaining`
    # header has been seen today: remaining = limit - calls counted here.
    PROVIDER_DAILY_LIMIT_DIGIKEY: int = Field(default=1000, ge=0)
    PROVIDER_DAILY_LIMIT_MOUSER: int = Field(default=1000, ge=0)

    # Base URL of the `kicad-render` sidecar (see render/). The CAD tab's
    # 2D symbol/footprint previews POST stored entries there to be drawn by
    # kicad-cli and cached as SVG (domain/eda/render.py). If the sidecar is
    # unreachable the previews degrade to a 503 "preview unavailable" — the
    # app never fails on a missing render service. The dev/prod compose
    # files point this at the internal service name.
    EDA_RENDER_URL: str = "http://kicad-render:8080"

    # cab SQUIX label printer (JScript over raw TCP:9100). PRINT_HOST empty is
    # the safe default for dev / CI / test: it means *no print sink*, so the
    # print service fails closed (raises PrinterUnreachable) instead of silently
    # "succeeding" — the reconciliation path is exercised deterministically. Set
    # PRINT_HOST to the printer's LAN/VPN address to enable real printing. See
    # app/domain/printing/print_service.py.
    PRINT_HOST: str = ""
    PRINT_PORT: int = 9100
    # Which workspaces may use that ONE physical printer: comma-separated
    # workspace UUIDs, or "*" for every workspace. Empty (the default) means
    # none. Signup is open and every signup owns a personal workspace, so a
    # role check alone would hand the operator's printer and label rolls to
    # anyone on the internet; every route that queues or sends a print job
    # and the print-dispatch sweep check this list
    # (``print_service.printing_allowed``). "*" is for dev and tests only.
    PRINT_WORKSPACE_IDS: str = ""

    # ---- Local datasheet store (ADR-0033) --------------------------------
    # Minimum gap, in seconds, between two outbound asset fetches aimed at
    # the SAME hostname. The datasheet backfill sweeps a few hundred URLs
    # concentrated on a few dozen vendor domains; without this it would
    # issue every request for one vendor back to back.
    #
    # Applies ONLY to the backfill's unrestricted path. It is a blocking
    # sleep, so it must never reach a request handler — bulk-import-from-scan
    # pulls up to 50 images from one provider CDN inside a single 60s
    # request. `assets.fetch_asset` gates it on `unrestricted`.
    #
    # 0 disables the throttle (used by tests — never set it to 0 in prod).
    ASSET_FETCH_MIN_HOST_INTERVAL_SECONDS: float = Field(default=2.0, ge=0)
    # User-Agent for outbound asset fetches. Empty means "derive one from
    # APP_BASE_URL" (see the validator below) — an operator only sets this to
    # override the default.
    #
    # Sending NO User-Agent is what broke the first production backfill:
    # httpx identifies as `python-httpx/<version>`, and Akamai-fronted vendor
    # origins answer that with 403. Measured on assets.nexperia.com: the exact
    # same pinned request returns 403 with no UA and 200 application/pdf with
    # one. The default follows the crawler convention
    # `Mozilla/5.0 (compatible; <name>/<version>; +<contact url>)` — honest
    # about what we are, contactable, and shaped the way WAF rulesets expect.
    # Do not put a fake browser UA here: it misrepresents the client, and the
    # measurements showed it buys nothing the compatible form doesn't.
    ASSET_FETCH_USER_AGENT: str = ""
    # Parts processed per backfill run.
    # Cadence (seconds) of the backend-cron-datasheets backfill job.
    # 0 disables the job entirely, which is how an operator turns local
    # datasheet storage off without a redeploy of anything else.
    DATASHEET_BACKFILL_INTERVAL_SECONDS: int = Field(default=3600, ge=0)
    # Bounded so one run always finishes inside the sidecar's `timeout 600`.
    # Worst case per candidate is resolution + the 2s host throttle + the 45s
    # wall-clock fetch budget (`assets._MAX_WALL_CLOCK_SEC`), call it ~50s;
    # 10 x 50 = 500s. Raising this means a run can be killed mid-sweep —
    # survivable since the job commits per candidate, but it wastes the
    # in-flight fetch.
    DATASHEET_BACKFILL_BATCH_SIZE: int = Field(default=10, ge=1, le=200)
    # After this many failed attempts a (part, url) pair is left alone
    # until its URL changes — a permanently dead vendor link must not be
    # retried forever.
    DATASHEET_BACKFILL_MAX_ATTEMPTS: int = Field(default=5, ge=1)
    # Cooldown before a failed (part, url) pair is retried. A vendor 404
    # today is very likely a 404 in an hour; a day is the honest cadence.
    DATASHEET_BACKFILL_RETRY_AFTER_SECONDS: int = Field(default=86400, ge=0)
    # Part documents (application notes, PCNs, agent-queued PDFs — ADR-0036)
    # fetched per run, AFTER the datasheet half and inside the same run
    # budget (`documents.RUN_BUDGET_SECONDS`), so the two halves together
    # still finish inside the sidecar's `timeout 600`. 0 turns the document
    # half off and leaves datasheets on. Attempts and cooldown are shared
    # with the datasheet settings above.
    DOCUMENT_BACKFILL_BATCH_SIZE: int = Field(default=10, ge=0, le=200)
    # Agent-queued documents still waiting (queued or retrying) per
    # workspace. `request_part_document` refuses past it, so a runaway agent
    # cannot fill the queue faster than the hourly sweep drains it.
    DOCUMENT_REQUEST_PENDING_CAP: int = Field(default=200, ge=1)

    @field_validator("SENTRY_TRACES_SAMPLE_RATE", mode="before")
    @classmethod
    def _blank_sentry_traces_rate_to_none(cls, value):
        if value == "":
            return None
        return value

    @field_validator(
        "SESSION_PURGE_INTERVAL_SECONDS",
        "PASSWORD_RESET_PURGE_INTERVAL_SECONDS",
        "DATASHEET_BACKFILL_INTERVAL_SECONDS",
        mode="before",
    )
    @classmethod
    def _blank_purge_interval_to_default(cls, value, info: ValidationInfo):
        if value == "":
            return cls.model_fields[info.field_name].default
        return value

    @model_validator(mode="after")
    def _default_asset_user_agent(self) -> "Settings":
        """Derive the outbound User-Agent from APP_BASE_URL when unset.

        Keeping the contact URL tied to APP_BASE_URL means the UA stays
        truthful across deployments without anyone remembering to update a
        second setting.
        """
        if not self.ASSET_FETCH_USER_AGENT:
            self.ASSET_FETCH_USER_AGENT = (
                "Mozilla/5.0 (compatible; stockmanager-datasheet-fetcher/1.0; "
                f"+{self.APP_BASE_URL})"
            )
        return self

    @field_validator("PRINT_WORKSPACE_IDS")
    @classmethod
    def _print_workspace_ids(cls, v: str) -> str:
        """Fail at startup on a malformed allow-list rather than silently
        locking the printer (or worse, reading a typo as "*")."""
        value = (v or "").strip()
        if value in ("", "*"):
            return value
        for token in value.split(","):
            UUID(token.strip())  # ValueError -> settings validation error
        return value

    @field_validator("EXTRA_WEAK_PASSWORDS", mode="before")
    @classmethod
    def _split_extra_weak_passwords(cls, value):
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @model_validator(mode="after")
    def _assemble_database_url(self) -> "Settings":
        """Assemble DATABASE_URL from POSTGRES_* parts when not supplied.

        This lets docker-compose.prod.yml pass discrete credentials instead
        of interpolating the password into a single URL variable — which
        would expose it verbatim in `docker inspect` output (INFRA2-005).

        If DATABASE_URL is provided explicitly (dev .env, CI TEST_DATABASE_URL,
        docker-compose.yml) it wins unchanged.  The assembled form uses
        urllib.parse.quote to percent-encode special characters in the
        password (e.g. @, :, /).
        """
        if not self.DATABASE_URL:
            if not all([self.POSTGRES_USER, self.POSTGRES_PASSWORD, self.POSTGRES_DB]):
                # Fall back to the dev default so unit tests that don't set
                # any DB env at all still get a usable URL.
                self.DATABASE_URL = (
                    "postgresql+psycopg://stockmgr:stockmgr@db:5432/stockmgr"
                )
            else:
                encoded_pw = urllib.parse.quote(self.POSTGRES_PASSWORD, safe="")
                self.DATABASE_URL = (
                    f"postgresql+psycopg://{self.POSTGRES_USER}:{encoded_pw}"
                    f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
                )
        return self

    @model_validator(mode="after")
    def _default_email_verification_in_prod(self) -> "Settings":
        """Force SIGNUP_REQUIRE_EMAIL_VERIFICATION=True in prod even if the
        operator forgets to set it, so the security feature is always on
        in production (SEC2-014)."""
        if self.APP_ENV == "prod":
            self.SIGNUP_REQUIRE_EMAIL_VERIFICATION = True
        return self

    @model_validator(mode="after")
    def _require_workspace_secrets_key_in_prod(self) -> "Settings":
        # The 2026-04-30 review (Sec HIGH-9) and the 2026-05-01 v2
        # teardown (INFRA2-004 / SEC2-002) both turn on this exact gap:
        # a prod deploy that forgets `WORKSPACE_SECRETS_KEY` would
        # encrypt every workspace's third-party credentials under the
        # process's fallback key — useless. Failing closed at import is
        # the only way to surface the misconfig before data is written.
        if self.APP_ENV == "prod" and not self.WORKSPACE_SECRETS_KEY:
            raise ValueError(
                "WORKSPACE_SECRETS_KEY is required when APP_ENV=prod. "
                "Generate one with: "
                'python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )
        return self

    @model_validator(mode="after")
    def _require_password_pepper_in_prod(self) -> "Settings":
        if self.APP_ENV == "prod" and not self.PASSWORD_PEPPER:
            raise ValueError(
                "PASSWORD_PEPPER is required when APP_ENV=prod. Generate a high-entropy "
                "secret and escrow it alongside SESSION_SECRET."
            )
        return self

    @model_validator(mode="after")
    def _require_smtp_in_prod(self) -> "Settings":
        # Issue #281: in prod the email-verification flow is forced on
        # (see _default_email_verification_in_prod above), but if any of
        # the SMTP creds are missing the mail backend silently fell
        # through to stdout, leaking the verification link into
        # `docker compose logs backend`. Fail closed at import so a
        # misconfigured deploy never gets the chance to mint a single
        # token. The error message lists the missing variable names only
        # — never the values — so it is safe to paste into a bug report.
        if self.APP_ENV == "prod":
            missing: list[str] = []
            for name in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM"):
                if not getattr(self, name):
                    missing.append(name)
            if not self.APP_BASE_URL or self.APP_BASE_URL == "http://localhost:5173":
                missing.append("APP_BASE_URL")
            if missing:
                raise ValueError(
                    "Email verification is mandatory when APP_ENV=prod, but the "
                    "following required variables are missing or set to a dev "
                    f"default: {', '.join(missing)}. Set them in .env.prod "
                    "before deploying — see deploy/.env.prod.example."
                )
        return self

    @model_validator(mode="after")
    def _require_sentry_traces_rate_in_prod(self) -> "Settings":
        if self.APP_ENV == "prod" and self.SENTRY_TRACES_SAMPLE_RATE is None:
            raise ValueError(
                "SENTRY_TRACES_SAMPLE_RATE is required when APP_ENV=prod. "
                "Set an explicit low production rate, e.g. 0.05."
            )
        if self.SENTRY_TRACES_SAMPLE_RATE is not None and not (
            0.0 <= self.SENTRY_TRACES_SAMPLE_RATE <= 1.0
        ):
            raise ValueError("SENTRY_TRACES_SAMPLE_RATE must be between 0.0 and 1.0.")
        return self


@lru_cache
def settings() -> Settings:
    return Settings()
