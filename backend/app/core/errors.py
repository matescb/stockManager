"""Standardised error-raising helper for the API layer.

Every error response in this app flows through
`app.core.responses.http_exception_handler`, which spreads the
`HTTPException(detail=...)` dict onto the top-level response so the
frontend can read structured fields (e.g. `existing_id` on a 409). The
historical mix of `detail="string"` and `detail={dict}` callsites makes
the response shape inconsistent — code that expects `body.existing_id`
breaks against routes that returned a bare string.

`raise_http(status, code, message=None, **fields)` always raises
`HTTPException(detail={"code", "message", **fields})`, giving the
frontend a stable machine-readable `code` to switch on, and a
human-readable `message` orthogonal to the response category derived
from the status code.

This module is being adopted incrementally — see issue #125 and the
plan attached to it. PR1 covers auth + workspaces + invitations +
sentry_tunnel; PR2 the domain services; PR3 the CRUD routes.

Canonical status codes used by this app
---------------------------------------
- 401 — unauthenticated (no/expired session)
- 403 — forbidden (authenticated but lacks the role for this resource;
        only after resource existence has been confirmed — see
        `app.api._helpers.require_resource_access`)
- 404 — not-found OR cross-workspace. NEVER 403 for cross-workspace —
        that would leak existence to a foreign-id probe
        (workspace-isolation invariant).
- 409 — conflict (MPN dup, over-receive, version conflict, …)
- 422 — validation. Pydantic auto-generates these via
        `validation_exception_handler`; a manual 422 is rare.
- 400 — malformed-request shape that Pydantic didn't catch (e.g. a
        free-form string field that fails a domain-specific rule).
- 5xx — never raised manually.
"""
from __future__ import annotations

from typing import Any, NoReturn

from fastapi import HTTPException

# Default human-readable messages keyed by status code. Used when the
# caller passes `message=None` so a route only has to pick a `code`.
_DEFAULT_MESSAGES: dict[int, str] = {
    400: "bad request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not found",
    409: "conflict",
    413: "payload too large",
    422: "validation failed",
}


def raise_http(
    status_code: int,
    code: str,
    message: str | None = None,
    **fields: Any,
) -> NoReturn:
    """Raise an `HTTPException` with a structured dict-form `detail`.

    The `detail` is always a dict containing at minimum `code` and
    `message`. Any additional keyword arguments are spread into the
    detail dict and surface on the top-level response (alongside the
    `data: null` and `status: {category, message}` envelope), so the
    frontend can read e.g. `body.existing_id` directly.

    `code` is a stable machine-readable string the frontend can switch
    on (`"workspace.not_found"`, `"part.mpn_conflict"`, …). It is
    orthogonal to the response category, which is derived from
    `status_code` by `responses._category_for_status`.
    """
    detail: dict[str, Any] = {
        "code": code,
        "message": message or _DEFAULT_MESSAGES.get(status_code, ""),
    }
    for k, v in fields.items():
        if k in detail:
            # Refuse to silently overwrite the canonical keys.
            raise ValueError(f"reserved field name: {k}")
        detail[k] = v
    raise HTTPException(status_code=status_code, detail=detail)


class ErrorCodes:
    """Stable string constants for the `code` field.

    Frontend code can switch on these without depending on humanly-
    written `message` strings. Group-prefixed (`<area>.<reason>`) so the
    namespace stays organised as more codes are added.

    Add new codes here as you migrate callsites. Do not rename existing
    ones — once shipped, they're part of the FE contract.
    """

    # Auth / session
    AUTH_INVALID_CREDENTIALS = "auth.invalid_credentials"
    AUTH_EMAIL_TAKEN = "auth.email_taken"
    AUTH_WEAK_PASSWORD = "auth.weak_password"
    AUTH_ACCOUNT_LOCKED = "auth.account_locked"
    AUTH_VERIFICATION_PENDING = "auth.verification_pending"
    AUTH_VERIFICATION_INVALID = "auth.verification_invalid"
    AUTH_VERIFICATION_EXPIRED = "auth.verification_expired"
    AUTH_RESET_INVALID = "auth.reset_invalid"
    AUTH_RESET_EXPIRED = "auth.reset_expired"
    AUTH_RESET_USED = "auth.reset_used"

    # Workspace / membership
    WORKSPACE_NOT_FOUND = "workspace.not_found"
    WORKSPACE_OWNER_CAP = "workspace.owned_cap_reached"
    WORKSPACE_MEMBER_NOT_FOUND = "workspace.member_not_found"
    WORKSPACE_OWNER_ONLY = "workspace.owner_only"
    WORKSPACE_LAST_OWNER = "workspace.last_owner"
    WORKSPACE_SELF_REMOVE = "workspace.self_remove"
    WORKSPACE_ISOLATION = "workspace.isolation"
    # Refusing to write the PRIMARY provider's credentials into the
    # secondary table — that's `PATCH /api/workspaces/current`. Two
    # stores holding a key for the same provider is the two-writer trap:
    # clearing one reports success while the other keeps working.
    WORKSPACE_PROVIDER_IS_PRIMARY = "workspace.provider_is_primary"

    # Invitations
    INVITATION_NOT_FOUND = "invitation.not_found"
    INVITATION_ALREADY_MEMBER = "invitation.already_member"
    INVITATION_NOT_PENDING = "invitation.not_pending"
    INVITATION_EMAIL_MISMATCH = "invitation.email_mismatch"
    INVITATION_EXPIRED = "invitation.expired"

    # Sentry tunnel
    SENTRY_TUNNEL_TOO_LARGE = "sentry_tunnel.too_large"
    SENTRY_TUNNEL_EMPTY = "sentry_tunnel.empty"
    SENTRY_TUNNEL_MALFORMED_HEADER = "sentry_tunnel.malformed_header"
    SENTRY_TUNNEL_MISSING_DSN = "sentry_tunnel.missing_dsn"
    SENTRY_TUNNEL_DSN_MISMATCH = "sentry_tunnel.dsn_mismatch"

    # Auth / session — deps.py
    AUTH_NOT_AUTHENTICATED = "auth.not_authenticated"
    AUTH_INVALID_SESSION = "auth.invalid_session"
    AUTH_SESSION_EXPIRED = "auth.session_expired"
    AUTH_SESSION_IDLE_TIMEOUT = "auth.session_idle_timeout"
    AUTH_USER_MISSING = "auth.user_missing"

    # API tokens (PATs) — deps.py + routes/tokens.py.
    # AUTH_INVALID_TOKEN is deliberately the ONLY code for every token
    # failure (malformed, unknown, wrong secret, revoked, expired, owner
    # lost membership). Splitting it would hand an attacker an oracle
    # telling them which half of a guess was right.
    AUTH_INVALID_TOKEN = "auth.invalid_token"
    AUTH_TOKEN_READ_ONLY = "auth.token_read_only"
    AUTH_TOKEN_WORKSPACE_MISMATCH = "auth.token_workspace_mismatch"
    AUTH_TOKEN_NO_TOKEN_MANAGEMENT = "auth.token_no_token_management"
    # A `station`-scoped token outside its allow-list (ADR-0038).
    AUTH_TOKEN_SCOPE = "auth.token_scope"

    # Generic resource lookup — _helpers.py / require_resource_access.
    # Prefer a domain-specific 404 code where one exists (e.g.
    # WORKSPACE_NOT_FOUND); use this on the polymorphic helpers where
    # the model is generic over workspace-owned types.
    RESOURCE_NOT_FOUND = "resource.not_found"
    RESOURCE_UNKNOWN_OBJECT_TYPE = "resource.unknown_object_type"
    RESOURCE_INSUFFICIENT_ROLE = "resource.insufficient_role"

    # Object codes (`/api/codes`).
    # CODE_NOT_FOUND covers unknown, malformed and foreign-workspace codes
    # alike — one code for all three, so a scan cannot be used to tell
    # "this code exists in someone else's workspace" from "this code
    # does not exist".
    CODE_NOT_FOUND = "code.not_found"
    CODE_MINT_EXHAUSTED = "code.mint_exhausted"
    # A blank code is assigned once. Assigning one that already names an
    # object (including a lost race with a concurrent assign) is a 409.
    CODE_ALREADY_ASSIGNED = "code.already_assigned"
    # One code per object, forever: the object already carries a code; the
    # body names it (`existing_code`).
    CODE_ENTITY_HAS_CODE = "code.entity_has_code"
    # No blank-sticker batch with this id in the workspace (foreign ids too).
    CODE_BATCH_NOT_FOUND = "code.batch_not_found"

    # Label templates (`/api/label-templates`).
    LABEL_TEMPLATE_NOT_FOUND = "label_template.not_found"
    LABEL_TEMPLATE_INVALID = "label_template.invalid"
    # The label printer could not be reached, or rejected the job. A 409,
    # not a 5xx: the `print_jobs` row survives in state `failed` for the
    # operator to inspect and retry, so this is a conflict with the state of
    # the world rather than a server fault.
    PRINTER_UNREACHABLE = "printer.unreachable"
    # This workspace is not on the PRINT_WORKSPACE_IDS allow-list for the
    # shared physical printer (403), or already has too many rows waiting
    # in the print queue (409).
    PRINTING_NOT_ENABLED = "printing.not_enabled"
    PRINTING_QUEUE_FULL = "printing.queue_full"

    # Global framework errors.
    RATE_LIMITED = "rate_limited"

    # Sourcing router.
    SOURCING_WORKSPACE_NOT_CONFIGURED = "sourcing.workspace_not_configured"
    SOURCING_BUDGET_EXHAUSTED = "sourcing.budget_exhausted"
    SOURCING_PROVIDER_AUTH_FAILED = "sourcing.provider_auth_failed"
    SOURCING_PROVIDER_RATE_LIMITED = "sourcing.provider_rate_limited"
    SOURCING_PROVIDER_TIMEOUT = "sourcing.provider_timeout"
    SOURCING_PROVIDER_UNAVAILABLE = "sourcing.provider_unavailable"
    SOURCING_PLAN_EXPIRED = "sourcing.plan_expired"
    SOURCING_PART_MISSING_MPN = "sourcing.part_missing_mpn"
    SOURCING_PLAN_STALE = "sourcing.plan_stale"
    SOURCING_CURRENCY_MISMATCH = "sourcing.currency_mismatch"
    SOURCING_OVERRIDE_INVALID = "sourcing.override_invalid"
    SOURCING_TOO_MANY_DISTRIBUTORS = "sourcing.too_many_distributors"
    SOURCING_INVALID_REQUEST = "sourcing.invalid_request"
    SOURCING_INVALID_COUNTRY_CODE = "invalid_country_code"
    SOURCING_INVALID_CURRENCY_CODE = "invalid_currency_code"
    SOURCING_GENERIC = "sourcing.error"

    # Stock router.
    STOCK_INVALID_CURRENCY = "stock.invalid_currency"
    STOCK_BAG_SIGNATURE_MISMATCH = "stock.bag_signature_mismatch"
    STOCK_CONSTRAINT_VIOLATION = "stock.constraint_violation"
    STOCK_OPERATION_ERROR = "stock.operation_error"
    STOCK_INSUFFICIENT = "stock.insufficient"

    # Workspace dependency-injection edge cases (deps.py).
    # WORKSPACE_NONE: caller has no active membership in any workspace
    # at all — distinct from WORKSPACE_NOT_FOUND, which is "this id
    # doesn't resolve to one of your workspaces".
    WORKSPACE_NONE = "workspace.none"

    # User-domain delete guard. Historical un-namespaced code; the FE
    # / tests already depend on this exact string, so it is preserved.
    USER_OWNS_WORKSPACES = "owns_workspaces"

    # BOM importer (domain/projects/bom_import.py).
    BOM_TOO_LARGE = "bom.too_large"
    BOM_TOO_MANY_ROWS = "bom.too_many_rows"
    # DB-005 / migration 0032 — fractional BOM quantity rejected.
    BOM_FRACTIONAL_QUANTITY = "bom.fractional_quantity"
    # BOM sync (domain/projects/bom_sync.py, SM-011).
    BOM_SYNC_UNKEYED_ROW = "bom.sync_unkeyed_row"
    BOM_SYNC_DUPLICATE_LINE = "bom.sync_duplicate_line"
    BOM_SYNC_INVALID_ROW = "bom.sync_invalid_row"

    # Lots router.
    LOT_NOT_FOUND = "lot.not_found"
    LOT_INVALID_EXPIRATION_DATE = "lot.invalid_expiration_date"
    LOT_MOVE_STOCK_ERROR = "lot.move_stock_error"
    LOT_ADJUST_STOCK_ERROR = "lot.adjust_stock_error"

    # Storage router.
    STORAGE_NOT_FOUND = "storage.not_found"
    STORAGE_HAS_STOCK = "storage.has_stock"
    STORAGE_CONSTRAINT_VIOLATION = "storage.constraint_violation"
    STORAGE_ARCHIVED = "storage.archived"

    # Units + places (ADR-0038).
    PLACE_NOT_FOUND = "place.not_found"
    PLACE_NAME_TAKEN = "place.name_taken"
    PLACE_INVALID_PARENT = "place.invalid_parent"
    UNIT_NOT_FOUND = "unit.not_found"
    UNIT_INVALID = "unit.invalid"
    UNIT_CONFLICT = "unit.conflict"
    UNIT_CYCLE = "unit.containment_cycle"
    UNIT_IDENTIFIER_TAKEN = "unit.identifier_taken"
    UNIT_CODE_TAKEN = "unit.code_taken"
    UNIT_CODE_UNKNOWN = "unit.code_unknown"
    UNIT_STOCK_RULE = "unit.stock_rule"
    UNIT_SECRET_NOT_FOUND = "unit_secret.not_found"
    UNIT_SECRET_INVALID = "unit_secret.invalid"
    UNIT_SECRET_TOO_LARGE = "unit_secret.too_large"
    UNIT_SECRET_RECIPIENTS = "unit_secret.recipients"
    SECRET_RECIPIENT_NOT_FOUND = "secret_recipient.not_found"
    SECRET_RECIPIENT_INVALID = "secret_recipient.invalid"
    SECRET_RECIPIENT_TAKEN = "secret_recipient.taken"
    UNIT_ABCL_SNAPSHOT_NOT_FOUND = "unit.abcl_snapshot_not_found"
    UNIT_INTAKE_EXCEEDS_LOT = "unit.intake_exceeds_lot"

    # Box intake / audit (storage_scan router, phase 15).
    BOX_SCAN_NO_PART = "box_scan.no_part"
    BOX_SCAN_PART_NOT_FOUND = "box_scan.part_not_found"
    # A scanned sticker code that names something other than a bag (a
    # part's or a box's code) cannot be a bag identity.
    BOX_SCAN_CODE_NOT_BAG = "box_scan.code_not_bag"

    # Attachments router.
    ATTACHMENT_NOT_FOUND = "attachment.not_found"
    ATTACHMENT_TOO_LARGE = "attachment.too_large"
    ATTACHMENT_EMPTY = "attachment.empty"
    ATTACHMENT_UNSUPPORTED_TYPE = "attachment.unsupported_type"
    ATTACHMENT_CONTENT_TYPE_MISMATCH = "attachment.content_type_mismatch"

    # Part documents (SM-016, ADR-0036): the `request_part_document` and
    # `list_part_documents` MCP tools. Queuing never fetches; the cron does.
    DOCUMENT_INVALID_URL = "document.invalid_url"
    DOCUMENT_INVALID_KIND = "document.invalid_kind"
    DOCUMENT_INVALID_TITLE = "document.invalid_title"
    # The workspace already has DOCUMENT_REQUEST_PENDING_CAP agent-queued
    # documents waiting for the hourly sweep.
    DOCUMENT_QUEUE_FULL = "document.queue_full"

    # Parts shared helpers.
    PART_NOT_FOUND = "part.not_found"
    PART_HAS_RESERVED_STOCK = "part.has_reserved_stock"
    PART_MPN_CONFLICT = "part.mpn_conflict"
    PART_NAME_OR_MPN_REQUIRED = "part.name_or_mpn_required"
    # A created or renamed part's name carries a project role (" - …",
    # "for <project>", a designator, a net). `parts/name_roles.py`.
    PART_NAME_HAS_ROLE = "part.name_has_role"
    # A field failed `PartIn`/`PartPatch` validation somewhere that
    # builds the model by hand rather than letting FastAPI do it — the
    # MCP `create_part` tool. FastAPI answers its own 422 for the
    # routes, so no route raises this.
    PART_INVALID_FIELD = "part.invalid_field"
    PART_LINKED_PROVIDER_OWNED_FIELD = "part.linked_provider_owned_field"
    PART_NOT_META = "part.not_meta"
    PART_META_SELF_MEMBER = "part.meta_self_member"
    PART_META_MEMBER_META = "part.meta_member_meta"
    PART_PROVIDER_NOT_CONFIGURED = "part.provider_not_configured"
    PART_PROVIDER_MISSING_MPN = "part.provider_missing_mpn"
    # A provider name `make_provider` doesn't know. Distinct from
    # NOT_CONFIGURED, which means "known provider, no credentials".
    PART_PROVIDER_UNKNOWN = "part.provider_unknown"
    PART_PROVIDER_LINK_NOT_FOUND = "part.provider_link_not_found"
    # Refusing to unlink the primary through the secondary-link route —
    # that's `PATCH /api/parts/{id}` with unlink_provider=true.
    PART_PROVIDER_LINK_IS_PRIMARY = "part.provider_link_is_primary"
    # `?stored_answer=true` and this workspace holds no cached lookup answer
    # for the part's MPN from that provider (expired after 24 h, or the
    # process restarted). Nothing was called; a plain refresh would.
    PART_PROVIDER_NO_STORED_ANSWER = "part.provider_no_stored_answer"
    # Create with an MPN no configured distributor sells under that exact
    # MPN. The owner keeps only parts he can buy (`link_on_create`).
    PART_NOT_AVAILABLE_FROM_PROVIDERS = "part.not_available_from_providers"
    PART_ASSET_NOT_FOUND = "part.asset_not_found"
    PART_ASSET_INVALID_FILENAME = "part.asset_invalid_filename"
    # Replace-in-projects: source and replacement resolve to the same part.
    PART_REPLACE_SAME_TARGET = "part.replace_same_target"
    # A create violated one or more `when=create` rules of the workspace
    # part policy. The 422 carries the structured `missing` list.
    PART_POLICY_VIOLATION = "part.policy_violation"
    # Substitute links (SM-012, domain/parts/services/substitutes.py).
    PART_SUBSTITUTE_NOT_FOUND = "part.substitute_not_found"
    PART_SUBSTITUTE_INVALID = "part.substitute_invalid"
    # `PUT /api/part-policy` refused a rule the vocabulary allows but the
    # workspace cannot honour (asset field at create, foreign category).
    PART_POLICY_INVALID_RULE = "part_policy.invalid_rule"

    # Activity cursor parsing.
    ACTIVITY_INVALID_CURSOR = "activity.invalid_cursor"

    # Orders router.
    ORDER_NOT_FOUND = "order.not_found"
    ORDER_QUANTITY_ORDERED_BELOW_RECEIVED = "order.quantity_ordered_below_received"
    ORDER_DELETE_RECEIVED_ENTRY = "order.delete_received_entry"
    ORDER_RECEIVE_ERROR = "order.receive_error"

    # Builds router.
    BUILD_NOT_FOUND = "build.not_found"
    BUILD_READ_ONLY = "build.read_only"
    BUILD_CONSUME_ERROR = "build.consume_error"
    # Multi-stage builds (Track B2).
    BUILD_STAGE_NOT_FOUND = "build_stage.not_found"
    BUILD_STAGE_ERROR = "build_stage.error"
    BUILD_HAS_STAGES = "build.has_stages"
    # Kitting (Track B3).
    BUILD_KIT_ERROR = "build.kit_error"

    # Projects router.
    PROJECT_NOT_FOUND = "project.not_found"

    # BOM presets router.
    BOM_PRESET_NOT_FOUND = "bom_preset.not_found"

    # Categories router.
    CATEGORY_NOT_FOUND = "category.not_found"
    CATEGORY_NAME_CONFLICT = "category.name_conflict"
    CATEGORY_SLUG_CONFLICT = "category.slug_conflict"
    CATEGORY_ARCHIVED = "category.archived"
    CATEGORY_FIELD_NOT_NULLABLE = "category.field_not_nullable"
    CATEGORY_PARENT_CYCLE = "category.parent_cycle"
    CATEGORY_TOO_DEEP = "category.too_deep"
    # Per-category parts-list spec columns (`list_columns` / `list_sort`,
    # and the `spec_columns=` / `sort=spec:…` query params on GET /parts).
    # The detail carries the offending `key` so the client can name it.
    CATEGORY_UNKNOWN_SPEC_KEY = "category.unknown_spec_key"
    CATEGORY_TOO_MANY_SPEC_COLUMNS = "category.too_many_spec_columns"
    # Per-category package -> footprint map (alembic 0093,
    # `domain/categories/cad.py`). `package_invalid` is a key that
    # normalises to nothing usable or carries a list separator.
    CATEGORY_PACKAGE_INVALID = "category.package_invalid"
    CATEGORY_PACKAGE_FOOTPRINT_NOT_FOUND = "category.package_footprint_not_found"

    # EDA router (symbols / footprints / 3D + SPICE data files / part_eda).
    EDA_SYMBOL_NOT_FOUND = "eda_symbol.not_found"
    EDA_FOOTPRINT_NOT_FOUND = "eda_footprint.not_found"
    EDA_DATAFILE_NOT_FOUND = "eda_datafile.not_found"
    EDA_NAME_CONFLICT = "eda.name_conflict"
    EDA_FIELD_NOT_NULLABLE = "eda.field_not_nullable"
    # Upload-lane validation (domain/eda/storage.py).
    EDA_INVALID_FILE = "eda.invalid_file"
    EDA_FILE_TOO_LARGE = "eda.file_too_large"
    EDA_UNSUPPORTED_KIND = "eda.unsupported_kind"
    EDA_EMPTY_FILE = "eda.empty_file"
    EDA_MULTIPLE_SYMBOLS = "eda.multiple_symbols"
    # Vendor-zip / LCSC import lane (domain/eda/{vendor_zip,lcsc}.py).
    EDA_INVALID_ARCHIVE = "eda.invalid_archive"
    EDA_ARCHIVE_TOO_LARGE = "eda.archive_too_large"
    EDA_LEGACY_FORMAT = "eda.legacy_format"
    EDA_MULTIPLE_FOOTPRINTS = "eda.multiple_footprints"
    EDA_NO_ENTRIES = "eda.no_entries"
    EDA_LCSC_NOT_FOUND = "eda.lcsc_not_found"
    EDA_LCSC_UNAVAILABLE = "eda.lcsc_unavailable"
    # The MCP `fetch_lcsc` tool while `MCP_FETCH_LCSC_ENABLED` is false
    # (the default): EasyEDA's terms forbid automated access, so agents
    # do not call it until the owner says otherwise. The REST route —
    # an owner's own click — is unaffected.
    EDA_LCSC_DISABLED = "eda.lcsc_disabled"
    # part_eda config.
    EDA_REF_CONFLICT = "eda.ref_conflict"
    EDA_ARCHIVED = "eda.archived"
    # A per-part symbol/footprint on a part whose parametric category
    # supplies that slot, sent without `override_reason`
    # (`domain/eda/cad_enforcement.py`).
    EDA_OVERRIDE_REASON_REQUIRED = "eda.override_reason_required"
    # File serving.
    EDA_FILE_NOT_FOUND = "eda.file_not_found"
    EDA_INVALID_FILENAME = "eda.invalid_filename"
    # 2D preview documents (domain/eda/preview.py). Only ever raised when
    # a stored blob is missing or unparseable, which the content-addressed
    # append-only store makes a "can't happen" — hence 503, not 4xx.
    EDA_PREVIEW_UNAVAILABLE = "eda.preview_unavailable"
    # Structured SPICE binding (SM-009, domain/eda/spice_binding.py).
    EDA_SPICE_MODEL_MISSING = "eda.spice_model_missing"
    EDA_SPICE_NO_MODEL = "eda.spice_no_model"
    EDA_SPICE_SUBCKT_AMBIGUOUS = "eda.spice_subckt_ambiguous"
    EDA_SPICE_SUBCKT_UNKNOWN = "eda.spice_subckt_unknown"
    EDA_SPICE_NOT_CHECKABLE = "eda.spice_model_not_checkable"
    EDA_SPICE_SYMBOL_PINS_UNKNOWN = "eda.spice_symbol_pins_unknown"
    EDA_SPICE_SYMBOL_PINS_CONFLICT = "eda.spice_symbol_pins_conflict"
    EDA_SPICE_PIN_UNMAPPED = "eda.spice_pin_unmapped"
    EDA_SPICE_PIN_UNKNOWN = "eda.spice_pin_unknown"
    EDA_SPICE_PORT_UNKNOWN = "eda.spice_port_unknown"
    EDA_SPICE_PORT_DUPLICATE = "eda.spice_port_duplicate"
    EDA_SPICE_PORT_COUNT_MISMATCH = "eda.spice_port_count_mismatch"
    EDA_SPICE_SIM_PINS_TOO_LONG = "eda.spice_sim_pins_too_long"
    EDA_SPICE_KIND_CONFLICT = "eda.spice_kind_conflict"
    EDA_SPICE_NOT_APPLICABLE = "eda.spice_not_applicable"
    EDA_SPICE_FIELD_TOO_LONG = "eda.spice_field_too_long"
    EDA_SPICE_EXPORT_SCHEMA_UNSUPPORTED = "eda.spice_export_schema_unsupported"
    # Several SPICE models per part (SM-020 part 2, migration 0091).
    EDA_SPICE_MODEL_INVALID = "eda.spice_model_invalid"
    EDA_SPICE_MODEL_NOT_ATTACHED = "eda.spice_model_not_attached"
    EDA_SPICE_FALLBACK_TOKEN_UNKNOWN = "eda.spice_fallback_token_unknown"
    EDA_SPICE_NATIVE_INVALID = "eda.spice_native_invalid"
    # EDA asset metadata + review (SM-010, domain/eda/asset_metadata.py).
    EDA_ASSET_METADATA_INVALID = "eda.asset_metadata_invalid"
    EDA_ASSET_NOT_ATTACHED = "eda.asset_not_attached"
    EDA_ASSET_CHANGED = "eda.asset_changed"
    # Review fields are written only from an admin/owner browser session;
    # every API token (MCP or REST) and every lesser role gets this.
    EDA_REVIEW_REQUIRES_OWNER = "eda.review_requires_owner"
    # Pin/pad finding acceptance (SM-008b).
    EDA_PIN_PAD_NOT_CHECKABLE = "eda.pin_pad_not_checkable"
    EDA_PIN_PAD_FINDING_NOT_FOUND = "eda.pin_pad_finding_not_found"
    EDA_PIN_PAD_NOTE_REQUIRED = "eda.pin_pad_note_required"
    EDA_PIN_PAD_ACCEPTANCE_NOT_FOUND = "eda.pin_pad_acceptance_not_found"
    # DELETE …/pin-pad/accept with one of the two file hashes but not both.
    EDA_PIN_PAD_HASH_PAIR = "eda.pin_pad_hash_pair"

    # Reports router.
    REPORT_PROJECT_NOT_FOUND = "report.project_not_found"

    # Catalog router.
    CATALOG_NOT_FOUND = "catalog.not_found"

    # KiCad HTTP-library router. The ONLY code it raises: every failure
    # on that surface — bad token, unknown category, ineligible part —
    # is the same 404, so nothing there is an oracle.
    KICAD_NOT_FOUND = "kicad.not_found"

    # The one exception to that rule, on the PCM surface: reaching it
    # needs a valid read-only token, so it reveals nothing a caller
    # didn't already have. It means the package could not be built.
    KICAD_PACKAGE_UNAVAILABLE = "kicad.package_unavailable"

    # Custom fields router.
    CUSTOM_FIELD_RESERVED_KEY = "custom_field.reserved_key"
    CUSTOM_FIELD_NOT_OVERRIDE = "custom_field.not_override"
    # Raised by the bulk spec writer on the MCP surface, which accepts a
    # whole dict in one call and so has caps the single-row REST route
    # never needed.
    CUSTOM_FIELD_TOO_MANY = "custom_field.too_many"
    CUSTOM_FIELD_TOO_LONG = "custom_field.too_long"
    # Leading or trailing whitespace on a key. Its own code because it is
    # the one that closes the reserved-key bypass: the reserved and
    # namespaced checks compare the key exactly, so `"image_url "` was
    # neither, and a model that gets told "too long" for a stray space
    # will retry with the same space.
    CUSTOM_FIELD_KEY_WHITESPACE = "custom_field.key_whitespace"

    # Legacy parts-provider lookup route.
    PROVIDER_UPSTREAM_ERROR = "provider.upstream_error"
    # Agent-path provider calls (`catalog_lookup`, SM-005;
    # `domain/parts/services/provider_quota.py`). The reserve is the part
    # of the day's distributor allowance kept back for the owner's own UI,
    # scan import and the `provider-refresh` job; only agent tools are
    # refused when it is reached. `suspended` is DigiKey's ten-minute
    # burst suspension (HTTP 403) — never reported as "no match".
    PROVIDER_QUOTA_RESERVE_REACHED = "provider.quota_reserve_reached"
    PROVIDER_SUSPENDED = "provider.suspended"
    # Too soon after this workspace's previous call to the same provider
    # (`PROVIDER_AGENT_MIN_SPACING_SECONDS`); carries `retry_after_ms`.
    PROVIDER_PACING = "provider.pacing"
    # `catalog_search` (SM-002). `unsupported_filter`: a filter the named
    # provider cannot apply (Mouser has keyword search only) — refused rather
    # than silently dropped, so a result never looks narrower than it is.
    # `invalid_filter`: arguments that cannot form a valid search at all
    # (no keywords, parametric filters without a category).
    PROVIDER_UNSUPPORTED_FILTER = "provider.unsupported_filter"
    PROVIDER_INVALID_FILTER = "provider.invalid_filter"

    # MCP surface (ADR-0030). Raised only by the runtime assertion in
    # `app/mcp/principal.py::unit_of_work`: a tool declared read-only
    # changed the database, so its transaction was discarded. It is a
    # server bug, not a caller mistake, and the code says so — an agent
    # that sees it must not retry.
    MCP_UNDECLARED_WRITE = "mcp.undeclared_write"
    # `export_parts` was handed a cursor it did not mint: tampered, from
    # another listing, or not a cursor at all. Start again without one.
    MCP_INVALID_CURSOR = "mcp.invalid_cursor"
