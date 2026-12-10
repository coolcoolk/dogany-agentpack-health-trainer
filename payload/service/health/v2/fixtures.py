"""Shared C00-C21 loader. Loading a specification never means acceptance passed."""
import hashlib
import json
from pathlib import Path
from .schema import *

OPERATIONS = {
    "text": obj({"text": STR}),
    "tap": obj({"action": STR, "value": JSON}),
    "advance": obj({"ms": INT}),
    "retry": obj({"command_id": STR}),
    "fault": obj({"stage": STR, "mode": STR}),
    "checkpoint": obj({"case_id": {"type": "string", "pattern": r"C\d{2}"}, "name": STR}),
    "arrange": obj({"name": STR, "parameters": mapping(JSON)}),
}
STEP = {"oneOf": [obj({"op": enum(name), "args": args}) for name, args in OPERATIONS.items()]}


class Scenario(Contract):
    SCHEMA = obj({"schema": enum(2), "case_id": {"type": "string", "pattern": r"C\d{2}"},
                  "title": STR, "source": STR, "fixture": enum("F14"),
                  "inputs_from_design": STR, "expected_from_design": STR,
                  "global_assertions": enum("G"), "lanes": mapping(array(STEP, 1)),
                  "expected_values": mapping(JSON), "dependencies": array(STR),
                  "implementation_status": enum("NOT_IMPLEMENTED")})

    @classmethod
    def check(cls, value):
        if not value["lanes"]:
            raise ValidationError("scenario has no input lane")


def fixture_root():
    # Repo convenience only. Installed harnesses pass their fixture directory.
    return Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "v2"


def load_scenarios(root=None):
    root = Path(root) if root else fixture_root()
    cases = [Scenario.from_json(p.read_text()) for p in sorted(root.glob("C[0-9][0-9].json"))]
    expected = [f"C{i:02}" for i in range(22)]
    if [c["case_id"] for c in cases] != expected:
        raise ValidationError("fixture inventory must contain exactly C00-C21")
    for case in cases:
        for steps in case["lanes"].values():
            for step in steps:
                if step["op"] == "checkpoint" and step["args"]["case_id"] not in expected:
                    raise ValidationError("unknown checkpoint case")
    return cases


def require_archival_prep(root=None):
    """Execution preflight, separate from specification loading. Never invent row 8."""
    root = Path(root) if root else fixture_root()
    manifest = json.loads((root / "F14.json").read_text())
    reference = manifest["archival_prep"]
    if not reference["path"] or not reference["sha256"]:
        raise ValidationError("MISSING_EVIDENCE: hashed eight-row archival prep export")
    path = (root / reference["path"]).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValidationError("archive path escapes fixtures")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != reference["sha256"]:
        raise ValidationError("archival prep digest mismatch")
    rows = json.loads(payload)
    shape = obj({"id": POS, "drill_code": STR, "target_unit": UNIT, "dose": POS, "order": INT, "recorded_at": STR})
    validate(array(shape, 8), rows)
    if len(rows) != 8 or len({r["drill_code"] for r in rows}) != 8 or len({r["id"] for r in rows}) != 8 or [r["order"] for r in rows] != list(range(8)):
        raise ValidationError("archive requires eight unique ordered drill rows")
    return rows


def skeleton_results(root=None):
    return [{"case_id": case["case_id"], "status": "NOT_IMPLEMENTED",
             "reason": "WP1-WP4 installed-route runner required", "dependencies": case["dependencies"]}
            for case in load_scenarios(root)]
