"""Does a part name carry a project role? One detector for every caller.

A library part is reused across projects, so its `name` describes the
part, never what it does on one board (plan "parametric CAD", phase 4b;
`docs/domain/parts.md#naming-convention`). Prod had 53 parts named
like `1M 1% - Return-node bias and servo sense`. Two callers ask the
same question and must get the same answer:

* the `part-rename --strip-role` job (`services/part_role_strip.py`),
  which renames a `role` and only LISTS a `review`;
* the create / update enforcement (`services/part_name_policy.py`),
  which refuses a `role` with 422 `part.name_has_role`.

**Conservative by construction.** A false `role` renames a part in bulk
or refuses a legitimate name; a false `clean` leaves one prose name for
the next run. So a rule only says `role` when the name has an IDENTITY
HEAD — the MPN, or a run of spec tokens holding a value (`1M 1%`,
`100 nF 50V X7R`) — and something role-shaped after it. The same shape
without a head is `review`. Hyphenated MPNs never split: the separator
is a dash with whitespace on BOTH sides, and an MPN has no spaces.

The rules, in the order they are tried:

* `separator` — `<head> - <role>` (hyphen, en or em dash). A tail made
  only of specs or generic words (`USB-C receptacle - 16 pin`) is not a
  role.
* `net_name` — `VCC_3V3`, `/RESET`, `Net-(…)`: role behind a head,
  review without one (`C_0402 100nF`). A rail like `+5V` is review
  (`7805 +5V regulator` is a generic description).
* `designator` — `R12`, `C3`, `U1`, `TP4`, never the first token (a
  value in R-notation, `R10 1% 2512`, starts a name) and never a
  dielectric (`C0G`, `X7R`). Role behind a head; review without one
  (`Arduino Uno R3`, `Wemos D1 mini`). Three digits is review (`D882`
  is a transistor).

Every pattern is linear in its input and a token longer than
`_MAX_TOKEN` is never matched at all: this runs on the request path of
part create/update, on a single-worker server.
* `for_project` — `… for <something>`.
* `text_after_specs` / `role_word` — words after the head. Behind a spec
  head anything non-generic is at least review and a known role word
  (`decoupling`, `pull-up`, `feedback`, …) is role. Behind an MPN the
  text is presumed a generic function (`TPS61022RWUR boost converter`)
  unless it holds one of the unambiguous role words.

Pure: no database, no I/O. `tests/test_name_roles.py` is the table.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "RoleFinding",
    "Verdict",
    "detect_role",
    "generic_mpn_name",
]

Verdict = Literal["clean", "role", "review"]

_SEPARATOR = re.compile(r"\s+[-–—]\s+")
_FOR = re.compile(r"(?<![\w-])for\s+\S", re.IGNORECASE)
_SPLIT = re.compile(r"[\s,;()]+")

_NUMBER = re.compile(r"^\d+(?:[.,]\d+)?$")
# A value with an electrical unit, in any of the spellings prod uses:
# `100nF`, `50V`, `275VAC`, `1MΩ`, `1%`, `±1%`, `4k7`, `1M`, `10K`,
# `4R7`, `2u2`, `100n`, `1/16W`.
_VALUE = re.compile(
    r"^[±~]?\d+(?:[.,]\d+)?(?:"
    r"[pnuµμmkKMG]?(?:F|H|Ω|[Oo]hms?|V|VAC|VDC|A|W|Hz)"
    r"|%"
    r"|[kKMR]\d*"
    r"|[pnuµμ]\d*"
    r")$"
    r"|^\d+/\d+W$"
)
_UNIT = re.compile(
    r"^(?:[pnuµμmkKMG]?(?:F|H|Ω|[Oo]hms?|V|VAC|VDC|A|W|Hz)|%|ppm(?:/°?C)?)$"
)
# Specs that describe without being a value: packages, dielectrics,
# dimensions, counts.
_OTHER_SPEC = re.compile(
    r"^(?:01005|0201|0402|0603|0805|1008|1206|1210|1806|1812|2010|2220|2512"
    r"|\d{4}Metric"
    r"|(?:SOT|SOD|SOIC|SOP|SSOP|TSSOP|MSOP|VSSOP|QFN|VQFN|WQFN|DFN|QFP|LQFP"
    r"|TQFP|BGA|TO|DO|SMA|SMB|SMC|SC|DPAK|D2PAK|SON|WSON|DIP|PDIP|SIP)"
    # One way to split the suffix, so no backtracking blow-up: a run
    # glued to the family, then dash-led runs. `(?:-?[0-9A-Z]+)*` split
    # a 40-character run 2^40 ways (ReDoS on a part name).
    r"[0-9A-Z]*(?:-[0-9A-Z]+)*"
    r"|X5R|X6S|X7R|X7S|X7T|X8R|Y5V|Z5U|C0G|COG|NP0|U2J"
    r"|\d+(?:[.,]\d+)?mm|\d+x\d+|[±]?\d+ppm(?:/°?C)?|mm"
    r")$"
)
_DIELECTRICS = frozenset(
    {"X5R", "X6S", "X7R", "X7S", "X7T", "X8R", "Y5V", "Z5U", "C0G", "COG", "NP0", "U2J"}
)
# A schematic reference designator. X/Y are left out on purpose: `X2`
# and `Y1` are capacitor safety classes as often as they are crystals.
_DESIGNATOR = re.compile(
    r"^(?:R|C|L|U|D|Q|J|P|K|F|T|SW|TP|FB|LED|IC|RN|JP|BT|VR|RV)(\d{1,3})[A-Z]?$"
)
_DESIGNATOR_RANGE = re.compile(r"^([A-Z]{1,3}\d{1,3})-([A-Z]{1,3}\d{1,3})$")
_NET = re.compile(r"^(?:[A-Z][A-Z0-9]*_[A-Z0-9_]+|/[A-Za-z][\w/]*|Net-\(.*)$")
_RAIL = re.compile(r"^\+\d+(?:[.,]\d+)?V\d*$")
_R_NOTATION = re.compile(r"^R0?\d+$")
# The class letter a canonical name starts with (`R 10 kΩ 1% 0603`).
_CLASS_LETTERS = frozenset({"R", "C", "L", "D", "Q", "FB", "Y"})
# No spec, designator or net is this long; a longer token is never
# matched against the patterns above, which bounds their work on any
# input (`_NAME_MAX` is 300).
_MAX_TOKEN = 40

# Words that describe WHAT a part is, never what it does on a board.
_GENERIC_WORDS = frozenset(
    """
    smd smt tht ceramic film thick thin mlcc resistor resistors capacitor
    capacitors inductor inductors ferrite bead beads shielded unshielded
    automotive aec-q200 aec-q101 aec-q100 polymer electrolytic tantalum low
    esr high power precision general purpose array network chip red green
    blue yellow white amber orange female male right angle vertical
    horizontal straight through hole surface mount x pin pins way position
    positions pos row rows pitch npn pnp n-channel p-channel nch pch
    schottky zener tvs esd led diode diodes transistor mosfet crystal
    oscillator fuse ptc header socket connector jumper switch button
    tactile relay screw nut standoff spacer washer terminal block battery
    holder receptacle plug dual single quad mlcc metal glass current
    """.split()
)
# Role words behind a spec head: a passive's value followed by one of
# these is its job on a board.
_ROLE_WORDS = frozenset(
    """
    decoupling decouple decoupl bypass bulk bias biasing pull-up pullup
    pull-down pulldown feedback fb divider sense sensing snubber
    termination terminator ref filter timing gate load limit limiting
    servo return-node boot reset enable compensation comp soft-start
    """.split()
)
# The subset unambiguous enough to flag behind an MPN, where the text is
# otherwise presumed a generic function (`ferrite bead EMI filter`).
_STRICT_ROLE_WORDS = frozenset(
    """
    decoupling decouple bypass bias biasing pull-up pullup pull-down
    pulldown feedback snubber termination
    """.split()
)


@dataclass(frozen=True)
class RoleFinding:
    """What `detect_role` decided about one name.

    `role` is the text a rename moves to the part's notes; `head` is
    what is left of the name once it is gone (the MPN, the MPN plus a
    generic function, or a spec run — which is never a name by itself).
    """

    verdict: Verdict = "clean"
    rule: str = ""
    role: str = ""
    head: str = ""

    @property
    def is_role(self) -> bool:
        return self.verdict == "role"


_CLEAN = RoleFinding()


def detect_role(name: str | None, mpn: str | None = None) -> RoleFinding:
    """Classify `name` (the part's `mpn` sharpens the answer)."""
    text = (name or "").strip()
    part_number = (mpn or "").strip()
    if not text or (part_number and text.casefold() == part_number.casefold()):
        return _CLEAN

    separated = _by_separator(text, part_number)
    if separated is not None:
        return separated

    mpn_head = _starts_with_mpn(text, part_number)
    if mpn_head:
        head_end = len(part_number)
        spec_head = False
    else:
        head_end = _spec_run_end(text)
        spec_head = head_end > 0
    has_head = mpn_head or spec_head
    tail = text[head_end:].strip() if has_head else text
    head = text[:head_end].strip() if has_head else ""

    for check in (_by_net, _by_designator):
        finding = check(tail, part_number, has_head=has_head, head=head)
        if finding is not None:
            return finding

    finding = _by_for(text, tail, head, mpn_head=mpn_head, spec_head=spec_head)
    if finding is not None:
        return finding
    if spec_head and tail:
        return _words_after_specs(tail, head)
    if mpn_head and tail and _words(tail) & _STRICT_ROLE_WORDS:
        return RoleFinding("role", "role_word", tail, head)
    return _CLEAN


def generic_mpn_name(finding: RoleFinding, mpn: str | None) -> str | None:
    """The MPN, plus the generic function the name already carried.

    `AMS1117-3.3 LDO for servo board` → `AMS1117-3.3 LDO`. The head is
    kept only when it starts with the MPN and is itself clean; a spec
    head (`1M 1%`) is not a name, so it yields the bare MPN. None when
    there is no MPN to name the part by.
    """
    part_number = (mpn or "").strip()
    if not part_number:
        return None
    head = finding.head.strip()
    if (
        head
        and _starts_with_mpn(head, part_number)
        and detect_role(head, part_number).verdict == "clean"
    ):
        return head
    return part_number


def _by_separator(text: str, mpn: str) -> RoleFinding | None:
    match = _SEPARATOR.search(text)
    if match is None:
        return None
    head, tail = text[: match.start()].strip(), text[match.end() :].strip()
    if not tail or _all_descriptive(_tokens(tail)):
        return None
    if _starts_with_mpn(head, mpn) or _is_spec_head(head):
        return RoleFinding("role", "separator", tail, head)
    return RoleFinding("review", "separator", tail, head)


def _by_net(tail: str, mpn: str, *, has_head: bool, head: str) -> RoleFinding | None:
    tokens = [
        t for t in _tokens(tail) if t.casefold() != mpn.casefold() and len(t) <= _MAX_TOKEN
    ]
    nets = [t for t in tokens if _NET.match(t)]
    if nets:
        # Without an identity head the shape is not enough (`C_0402
        # 100nF` is a footprint name, not a net): review, never role.
        verdict: Verdict = "role" if has_head else "review"
        return RoleFinding(verdict, "net_name", tail if has_head else " ".join(nets), head)
    rails = [t for t in tokens if _RAIL.match(t)]
    if rails:
        return RoleFinding("review", "net_name", tail if has_head else " ".join(rails), head)
    return None


def _by_designator(
    tail: str, mpn: str, *, has_head: bool, head: str
) -> RoleFinding | None:
    tokens = _tokens(tail)
    # Without a head the first token starts the name, and a name may
    # start with an R-notation value (`R10 1% 2512`).
    candidates = tokens if has_head else tokens[1:]
    found: list[str] = []
    long_form = False
    for token in candidates:
        if token.casefold() == mpn.casefold() or len(token) > _MAX_TOKEN:
            continue
        for piece in _designator_pieces(token):
            match = _DESIGNATOR.match(piece)
            if match and piece not in _DIELECTRICS:
                found.append(token)
                long_form = long_form or len(match.group(1)) == 3
                break
    if not found:
        return None
    role = tail if has_head else " ".join(found)
    # Without an identity head a designator shape is a board revision or
    # a model name as often as a designator (`Arduino Uno R3`, `Wemos
    # D1 mini`): review, never role.
    verdict: Verdict = "review" if long_form or not has_head else "role"
    return RoleFinding(verdict, "designator", role, head)


def _by_for(
    text: str, tail: str, head: str, *, mpn_head: bool, spec_head: bool
) -> RoleFinding | None:
    match = _FOR.search(tail)
    if match is None:
        return None
    if spec_head:
        return RoleFinding("role", "for_project", tail, head)
    start = text.find(tail) + match.start()
    before, role = text[:start].strip(), text[start:].strip()
    return RoleFinding("role" if mpn_head else "review", "for_project", role, before)


def _words_after_specs(tail: str, head: str) -> RoleFinding:
    if _words(tail) & _ROLE_WORDS:
        return RoleFinding("role", "text_after_specs", tail, head)
    return RoleFinding("review", "text_after_specs", tail, head)


def _starts_with_mpn(text: str, mpn: str) -> bool:
    if not mpn or not text.casefold().startswith(mpn.casefold()):
        return False
    return len(text) == len(mpn) or text[len(mpn)].isspace()


def _spec_run_end(text: str) -> int:
    """End offset of the leading spec run, or 0 when it holds no value."""
    end = 0
    has_value = False
    for index, match in enumerate(re.finditer(r"[^\s,;()]+", text)):
        token = match.group(0)
        if index == 0 and (token in _CLASS_LETTERS or _R_NOTATION.match(token)):
            has_value = has_value or bool(_R_NOTATION.match(token))
            end = match.end()
            continue
        if not _is_descriptive(token):
            break
        has_value = has_value or bool(_VALUE.match(token)) or bool(_UNIT.match(token))
        end = match.end()
    return end if has_value else 0


def _is_spec_head(head: str) -> bool:
    return bool(head) and _spec_run_end(head) == len(head.rstrip())


def _is_descriptive(token: str) -> bool:
    if len(token) > _MAX_TOKEN:
        return False
    return bool(
        _NUMBER.match(token)
        or _VALUE.match(token)
        or _UNIT.match(token)
        or _OTHER_SPEC.match(token)
        or token.casefold() in _GENERIC_WORDS
    )


def _all_descriptive(tokens: list[str]) -> bool:
    return all(_is_descriptive(token) for token in tokens)


def _designator_pieces(token: str) -> list[str]:
    range_match = _DESIGNATOR_RANGE.match(token)
    if range_match:
        return [range_match.group(1), range_match.group(2)]
    return token.split("/")


def _tokens(text: str) -> list[str]:
    return [t.strip(".:") for t in _SPLIT.split(text) if t.strip(".:")]


def _words(text: str) -> set[str]:
    return {token.casefold() for token in _tokens(text)}
