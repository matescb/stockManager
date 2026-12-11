"""Pydantic shapes for the EDA API.

Every input schema keeps `model_config = ConfigDict(extra="forbid")` —
pinned by `tests/test_eda.py::test_patch_rejects_unknown_field` and
`::test_part_eda_rejects_unknown_field` (`tests/test_extra_forbid.py`
is a hand-maintained list that does NOT cover this router).

Upload metadata (`name`, `category_id`) arrives as multipart form
fields rather than through a body schema, so those routes validate
their own two parameters inline; everything else goes through a model
here.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "EDA_NAME_MAX",
    "LCSC_ID_PATTERN",
    "EdaImportRowOut",
    "EdaImportSkipOut",
    "EdaLibraryImportOut",
    "LcscFetchIn",
    "PartEdaImportOut",
    "EdaSymbolPatch",
    "EdaSymbolOut",
    "EdaFootprintPatch",
    "EdaFootprintOut",
    "EdaDatafilePatch",
    "EdaDatafileOut",
    "EdaFootprintModelIn",
    "EdaFootprintModelOut",
    "PartEdaIn",
    "PartEdaOut",
]

# Matches `String(200)` on the `name` columns — the KiCad entry name.
EDA_NAME_MAX = 200

EdaName = Annotated[str, Field(min_length=1, max_length=EDA_NAME_MAX)]

# A KiCad footprint-chooser filter glob, e.g. "R_0402_*". Same shape the
# categories schema uses, and the two are merged at serve time in phase 5.
FootprintFilter = Annotated[str, Field(min_length=1, max_length=100)]


class EdaSymbolPatch(BaseModel):
    """Rename / re-file a hosted symbol.

    The file itself is immutable — it's content-addressed, so "editing"
    one means uploading the new bytes. Only the metadata moves.
    """

    model_config = ConfigDict(extra="forbid")

    name: EdaName | None = None
    category_id: UUID | None = None


class EdaSymbolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    sha256: str
    size_bytes: int
    source: str
    category_id: UUID | None
    archived_at: datetime | None
    #: True only on an upload answered with an EXISTING entry whose geometry
    #: signature (+ 3D model reference, + class when known) equals the
    #: upload's — nothing was created (`geometry_dedupe.find_twin`).
    found_existing: bool = False


class EdaFootprintPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: EdaName | None = None
    category_id: UUID | None = None


class EdaFootprintOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    sha256: str
    size_bytes: int
    source: str
    category_id: UUID | None
    archived_at: datetime | None
    #: True only on an upload answered with an EXISTING entry whose geometry
    #: signature (+ 3D model reference, + class when known) equals the
    #: upload's — nothing was created (`geometry_dedupe.find_twin`).
    found_existing: bool = False


class EdaDatafilePatch(BaseModel):
    """Rename a data file. `kind` is derived from the uploaded filename
    and never changes — a STEP file cannot become a SPICE model."""

    model_config = ConfigDict(extra="forbid")

    name: EdaName | None = None


class EdaDatafileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: str
    name: str
    sha256: str
    size_bytes: int
    source: str
    archived_at: datetime | None


class EdaFootprintModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    datafile_id: UUID
    # Bounded so an out-of-range int can't blow past Postgres INTEGER and
    # surface as a 500 (house convention: every int input carries bounds).
    position: int = Field(default=0, ge=0, le=1_000_000)


class EdaFootprintModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    datafile_id: UUID
    position: int
    placement: dict | None = None


class PartEdaIn(BaseModel):
    """The body of `PUT /api/parts/{part_id}/eda`.

    A full replacement, not a merge: every field is optional, and one
    the caller omits is written as its default (null, or false/true for
    the exclude flags). That is what PUT means, it's what the CAD tab
    sends — the whole form on every save — and it's the only reading
    under which "clear the symbol" is expressible at all.

    `symbol_id` and `symbol_ref_external` are mutually exclusive (as are
    the footprint pair); sending both is a 422 `eda.ref_conflict` rather
    than a silent precedence rule. See `PartEda`'s docstring for what
    the two mean.
    """

    model_config = ConfigDict(extra="forbid")

    symbol_id: UUID | None = None
    symbol_ref_external: str | None = Field(default=None, max_length=200)
    footprint_id: UUID | None = None
    footprint_ref_external: str | None = Field(default=None, max_length=200)
    spice_datafile_id: UUID | None = None

    value: str | None = Field(default=None, max_length=120)
    keywords: str | None = Field(default=None, max_length=300)
    # Capped so one row can't push an unbounded array into Postgres.
    footprint_filters: list[FootprintFilter] | None = Field(default=None, max_length=50)

    exclude_from_bom: bool = False
    exclude_from_board: bool = False
    exclude_from_sim: bool = True

    sim_device: str | None = Field(default=None, max_length=60)
    sim_pins: str | None = Field(default=None, max_length=300)
    sim_params: str | None = Field(default=None, max_length=500)

    # Why this part takes its own symbol / footprint although its
    # parametric category supplies one (`domain/eda/cad_enforcement.py`).
    # Required only when the payload puts something NEW into a governed
    # slot; audited as `part_eda.cad_override`. Not stored on the row.
    override_reason: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------------
# Imports — vendor zips and LCSC
# ---------------------------------------------------------------------

# An LCSC part number: a capital C and up to ten digits. Anchored so a
# path fragment or a URL can't ride in on it.
LCSC_ID_PATTERN = r"^C\d{1,10}$"


class EdaImportRowOut(BaseModel):
    """One library row an import touched.

    `created` is false when the row already held these exact bytes —
    the store is content-addressed, so a re-import reuses rather than
    duplicating, and the UI says so rather than claiming a new file.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    created: bool
    kind: str | None = None


class EdaImportSkipOut(BaseModel):
    """A member the importer deliberately did not take, and why."""

    model_config = ConfigDict(from_attributes=True)

    filename: str
    reason: str


class PartEdaImportOut(BaseModel):
    """The result of a part-bound import — zip or LCSC."""

    vendor: str
    symbol: EdaImportRowOut | None
    footprint: EdaImportRowOut | None
    datafiles: list[EdaImportRowOut]
    part_eda_updated: bool
    skipped: list[EdaImportSkipOut]
    # Parametric-category enforcement (`domain/eda/cad_enforcement.py`):
    # the slots whose vendor file was stored but NOT attached because the
    # category supplies them, and the slots attached anyway under an
    # `override_reason`.
    inherited: list[str] = Field(default_factory=list)
    overridden: list[str] = Field(default_factory=list)
    # Where KiCad now resolves each slot from, after the import — the
    # `GET /api/parts/{id}/eda` vocabulary (`cad_defaults.SOURCES`).
    symbol_source: str | None = None
    symbol_ref_resolved: str | None = None
    footprint_source: str | None = None
    footprint_ref_resolved: str | None = None


class EdaLibraryImportOut(BaseModel):
    """The result of a library-level import — no part wiring."""

    vendor: str
    created: int
    reused: int
    symbols: list[EdaImportRowOut]
    footprints: list[EdaImportRowOut]
    datafiles: list[EdaImportRowOut]
    skipped: list[EdaImportSkipOut]


class LcscFetchIn(BaseModel):
    """The body of `POST /api/parts/{part_id}/eda/fetch-lcsc`."""

    model_config = ConfigDict(extra="forbid")

    lcsc_id: str = Field(pattern=LCSC_ID_PATTERN, max_length=11)
    # Same meaning as the zip importer's form flag: fill empty slots only
    # unless the caller asks for a replacement.
    overwrite: bool = False
    # Attach the fetched symbol / footprint even where the part's
    # parametric category supplies it (`domain/eda/cad_enforcement.py`).
    override_reason: str | None = Field(default=None, max_length=500)


class PartEdaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    part_id: UUID
    symbol_id: UUID | None
    symbol_ref_external: str | None
    footprint_id: UUID | None
    footprint_ref_external: str | None
    spice_datafile_id: UUID | None
    value: str | None
    keywords: str | None
    footprint_filters: list[str] | None
    exclude_from_bom: bool
    exclude_from_board: bool
    exclude_from_sim: bool
    sim_device: str | None
    sim_pins: str | None
    sim_params: str | None
    # SM-009, additive: the structured SPICE binding — the same object MCP
    # `get_part_eda` reports (`spice_binding_read.binding_payload`), always
    # present with a `state` on a configured part. Filled by the route.
    spice_binding: dict[str, Any] | None = None
    # edaflow SM-019, additive: the hosted footprint's outline size,
    # `{w, h, source}` in mm (`source`: `courtyard` | `pads`), and the URL
    # of its `.kicad_mod`. Null when the footprint is not hosted here (none,
    # or a `footprint_ref_external`) or its file cannot be read. Filled by
    # the route.
    courtyard_mm: dict[str, Any] | None = None
    footprint_file_url: str | None = None
    # SM-020 part 2, additive: every SPICE model of the part — the default
    # (`spice_datafile_id`) first, then the attached ones — with `origin`,
    # `conditions {dc_v, temp_c}`, `note`, `is_default`, `file_url`.
    spice_models: list[dict[str, Any]] = Field(default_factory=list)
    # Parametric CAD phase 1, additive: where each KiCad slot resolves
    # from — `part_external` | `part` | `category` | `package_map` |
    # `category_text` | `none` — and the ref the HTTP library emits for it
    # (`cad_defaults.resolution_payload`, ADR-0037). Filled by the route.
    symbol_source: str = "none"
    symbol_ref_resolved: str | None = None
    footprint_source: str = "none"
    footprint_ref_resolved: str | None = None
    package_code: str | None = None
