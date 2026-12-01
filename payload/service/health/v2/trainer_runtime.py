"""WP2: local preparation and receipt-bound speech; no DB writes or transport.

The trusted kit reader supplies a consistent (CommitReceipt, PreparedNext) pair.
PreparedNext is also the frozen projection carrier: its scalar facts come from
LOG, while this builder replaces its derived dependencies, candidates and slots.
No prescription, plate calculation, load option or evidence is inferred here.
"""
from .presentation_copy import copy_text

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import string

from .commands import CommandEnvelope, CommitReceipt
from .schema import ValidationError
from .trainer import PreparedNext, Template, TrainerDecision, TypedSlot, validate_decision
from .transport import TrainerApproval

VARIANT_SEMANTICS = {
    "deadlift.conventional": ("barbell", 1, "total", "bilateral"),
    "goblet.two_hand": ("dumbbell", 1, "total", "bilateral"),
    "leg_extension.bilateral": ("machine", 1, "total", "bilateral"),
    "wall_calf": ("bodyweight", 0, "total", "unilateral"),
}
TEMPLATE_REFS = {
    "trainer.next_total": {"lift": "LiftName", "ordinal": "SetOrdinal", "load": "Load", "reps": "Reps"},
    "trainer.next_per_hand": {"lift": "LiftName", "ordinal": "SetOrdinal", "load": "Load", "reps": "Reps"},
    "trainer.next_assistance": {"lift": "LiftName", "ordinal": "SetOrdinal", "load": "Load", "reps": "Reps"},
    "trainer.next_unloaded": {"lift": "LiftName", "ordinal": "SetOrdinal", "reps": "Reps"},
    "trainer.next_seconds": {"lift": "LiftName", "duration": "NextDuration"},
    "trainer.next_breaths": {"lift": "LiftName", "count": "Count"},
    "trainer.next_steps": {"lift": "LiftName", "count": "Count"},
    "trainer.rest_elapsed": {"elapsed": "RestElapsed"},
    "trainer.plates": {"delta": "PlateDeltaPerSide", "total": "PlateTotalPerSide"},
    "trainer.last_effort": {"load": "LastLoad", "reps": "LastReps", "rir": "RIR"},
    "trainer.rir_question": {}, "trainer.preparing": {}, "trainer.encourage": {},
}
CUE_REFS = {
    "leg_extension.bilateral.full": {"hold": "TopHold"},
    "leg_extension.bilateral.tip_a": {"hold": "TopHold"},
}


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()
    return "sha256:" + hashlib.sha256(data).hexdigest()


def load_templates(path=None):
    """Load copy without promoting proposed text to human-approved text."""
    path = Path(path) if path else Path(__file__).with_name("trainer_copy.ko.json")
    result = {}
    for value in json.loads(path.read_text()):
        template = Template(value)
        if template["id"] in result:
            raise ValidationError("duplicate template ID")
        # No Python formatting language, attribute traversal or conversions.
        for _, field, spec, conversion in string.Formatter().parse(template["copy"]):
            if field is not None and (not field.isidentifier() or spec or conversion):
                raise ValidationError("only plain named placeholders are allowed")
        result[template["id"]] = template
    return result


def bind_receipt(prepared, receipt):
    p, r = PreparedNext(dict(prepared)), CommitReceipt(dict(receipt))
    for left, right in (("session_id", "session_id"), ("base_revision", "revision"),
                        ("receipt_id", "receipt_id"), ("view_digest", "view_digest")):
        if p[left] != r[right]:
            raise ValidationError("snapshot receipt mismatch: " + left)
    if r["delivery_state"] == "superseded":
        raise ValidationError("superseded receipt")
    return p, r


def build_prepared(receipt, snapshot, templates):
    """Pure builder from a LOG projection, with stable semantic dependencies.

    cue_index is the kit's performed-step count for this lift, never an edit or
    model-call count. Approved tip IDs are sorted before rotating by that index.
    A catalog/implement change is part of the prescription dependency so that a
    same-load substitution cannot reuse old approved language.
    """
    p, _ = bind_receipt(snapshot, receipt)
    value = p.to_dict()
    rx, catalog, equipment = p["next"], p["catalog"], p["equipment"]
    if rx and (catalog is None or equipment is None):
        raise ValidationError("next step requires resolved catalog and equipment")
    if rx and (catalog["review_status"] != "approved" or
               rx["lift_label"] != catalog["display_name"]):
        raise ValidationError("next label must be the approved catalog display name")
    if catalog and catalog["variant_id"] in VARIANT_SEMANTICS:
        semantics = tuple(catalog[k] for k in ("implement_kind", "implement_count", "load_basis", "laterality"))
        if semantics != VARIANT_SEMANTICS[catalog["variant_id"]]:
            raise ValidationError("catalog violates variant implement semantics")
        if catalog["variant_id"] == "goblet.two_hand" and catalog["grip"] != "two_hand":
            raise ValidationError("goblet requires a two-hand grip")
    deps = value["dependencies"]
    deps.update(next_row_id=rx["row_id"] if rx else None,
                variant_id=rx["variant_id"] if rx else None,
                prescription_digest=digest({"next": rx, "equipment": equipment,
                    "catalog": catalog, "loads": p["available_loads_g"],
                    "plates": [p["plate_total_per_side_g"], p["plate_delta_per_side_g"]],
                    "lifts": p["lifts"], "evidence": p["evidence"],
                    "policy_provenance": p["policy_provenance"]}),
                actual_effort_digest=digest(p["last_effort"]))
    value["dependency_digest"] = digest(deps)
    cadence = "full" if deps["cue_index"] == 0 else "tip"
    value["cue_cadence"] = cadence
    candidates = sorted(key for key, raw in templates.items()
                        if (t := Template(dict(raw)))["id"] == key
                        and t["kind"] == "cue" and t["review_status"] == "approved"
                        and t["catalog_version"] == deps["catalog_version"]
                        and t["cadence"] == cadence
                        and rx and rx["variant_id"] in t["variant_ids"])
    value["cue_candidates"] = ([candidates[(deps["cue_index"] - 1) % len(candidates)]]
                               if candidates and cadence == "tip" else candidates)
    slots = {}

    def slot(ref, kind, data):
        if data is not None:
            slots[ref] = TypedSlot({"type": kind, "value": data,
                                   "receipt_id": p["receipt_id"]}).to_dict()

    if rx:
        slot("LiftName", "LiftName", rx["lift_label"])
        slot("SetOrdinal", "SetOrdinal", rx["set_ordinal"])
        slot("Load", "Load", rx["load_g"])
        slot("Reps", "Reps", rx["target_reps"])
        slot("Duration", "Duration", rx["target_rest_ms"])
        # Pinned catalog fact, never a literal from the trainer or a rest dose.
        slot("TopHold", "Duration", catalog.get("top_hold_ms"))
        if rx["target_unit"] == "seconds":
            slot("NextDuration", "Duration", rx["target_count"] * 1000)
        elif rx["target_unit"] in ("breaths", "steps"):
            slot("Count", "Count", {"value": rx["target_count"], "unit": rx["target_unit"]})
        slot("PlateTotalPerSide", "PlateTotalPerSide", p["plate_total_per_side_g"])
        slot("PlateDeltaPerSide", "PlateDeltaPerSide", p["plate_delta_per_side_g"])
    # The clock owner supplies this receipt fact, including at early/rest-end
    # release. Never infer it from the target/deadline or the trainer's clock.
    slot("RestElapsed", "Duration", p["rest"]["elapsed_ms"])
    effort = p["last_effort"]
    if effort:
        slot("LastLoad", "Load", effort["load_g"])
        slot("LastReps", "Reps", effort["actual_reps"])
        if effort["rir"] is not None:
            slot("RIR", "RIR", {"value": effort["rir"],
                                  "is_lower_bound": effort["rir_is_lower_bound"]})
    # Preserve only explicitly scoped, supported evidence, never arbitrary prose.
    for evidence in p["evidence"]:
        if (evidence["kind"], evidence["value"], evidence["scope"]) == ("symptoms", "no issues", "entry"):
            slot("Evidence." + evidence["id"], "EvidenceClaim", {
                "evidence_id": evidence["id"], "scope": "entry",
                "observed_at": evidence["observed_at"], "claim_key": "entry_no_issues"})
    value["slots"] = slots
    return PreparedNext(value)


class PreparedNextBuilder:
    def __init__(self, read_snapshot, templates):
        self.read_snapshot = read_snapshot
        self.templates = templates

    def prepare_next(self, session_id, revision):
        # One reader invocation; the reader owns the consistent read transaction.
        receipt, snapshot = self.read_snapshot(session_id, revision)
        p = build_prepared(receipt, snapshot, self.templates)
        if (p["session_id"], p["base_revision"]) != (session_id, revision):
            raise ValidationError("reader returned another session/revision")
        return p


def _checked_decision(decision, prepared, templates):
    d = validate_decision(decision, prepared, templates)
    # This implementation deliberately has no free-prose publication path.
    # Encouragement is an ordinary reviewed template with zero slots.
    p = PreparedNext(dict(prepared))
    cues = [s for s in d["speech"] if "cue_id" in s]
    if p["next"] and len(cues) != 1:
        raise ValidationError("each prepared step requires exactly one full cue or tip")
    if not p["next"] and cues:
        raise ValidationError("no next step for a cue")
    if d["release"] == "rest_end" and p["phase"] not in ("rest", "ready"):
        raise ValidationError("rest release outside rest/ready")
    template_ids = []
    for segment in d["speech"]:
        if "cue_id" in segment:
            if {k: v["ref"] for k, v in segment["slots"].items()} != CUE_REFS.get(segment["cue_id"], {}):
                raise ValidationError("cue semantic slot source mismatch")
        if "template_id" not in segment:
            continue
        key = segment["template_id"]
        template_ids.append(key)
        if key == "trainer.entry_evidence":
            if not segment["slots"]["evidence"]["ref"].startswith("Evidence."):
                raise ValidationError("entry claim requires scoped evidence slot")
        elif key not in TEMPLATE_REFS or {k: v["ref"] for k, v in segment["slots"].items()} != TEMPLATE_REFS[key]:
            raise ValidationError("template semantic slot source mismatch")
    if len(template_ids) != len(set(template_ids)):
        raise ValidationError("duplicate trainer instruction")
    if p["next"]:
        rx = p["next"]
        if rx["target_unit"] == "reps":
            expected = "trainer.next_" + (p["catalog"]["load_basis"] if rx["load_g"] is not None else "unloaded")
        elif rx["target_unit"] == "seconds":
            expected = "trainer.next_seconds"
        else:
            expected = "trainer.next_" + rx["target_unit"]
        next_ids = [key for key in template_ids if key.startswith("trainer.next_")]
        if next_ids != [expected]:
            raise ValidationError("next instruction must match canonical dose and load basis")
    return d


def scripted_decision(prepared, operation=None):
    """Deterministic trainer replay / preapproval proposal, never auto-approval."""
    p = PreparedNext(dict(prepared))
    rx = p["next"]
    speech = []
    if rx:
        if not p["cue_candidates"]:
            raise ValidationError("PREPARATION_PENDING: reviewed variant cue required")
        speech.append({"mode": "template", "cue_id": p["cue_candidates"][0],
                       "catalog_version": p["dependencies"]["catalog_version"],
                       "slots": {name: {"type": "Duration", "ref": ref}
                                 for name, ref in CUE_REFS.get(p["cue_candidates"][0], {}).items()}})
        basis = p["catalog"]["load_basis"]
        if rx["target_unit"] == "reps":
            template = "trainer.next_" + (basis if rx["load_g"] is not None else "unloaded")
            refs = {"lift": ("LiftName", "LiftName"), "ordinal": ("SetOrdinal", "SetOrdinal"),
                    "reps": ("Reps", "Reps")}
            if rx["load_g"] is not None:
                refs["load"] = ("Load", "Load")
        elif rx["target_unit"] == "seconds":
            template = "trainer.next_seconds"
            refs = {"lift": ("LiftName", "LiftName"), "duration": ("Duration", "NextDuration")}
        else:
            template = "trainer.next_" + rx["target_unit"]
            refs = {"lift": ("LiftName", "LiftName"), "count": ("Count", "Count")}
        speech.append({"mode": "template", "template_id": template,
                       "slots": {k: {"type": t, "ref": ref} for k, (t, ref) in refs.items()}})
    else:
        # No completion/symptom claim inferred from absence of a next row.
        speech.append({"mode": "template", "template_id": "trainer.preparing", "slots": {}})
    return TrainerDecision({"schema": 2, **{k: p[k] for k in (
        "session_id", "base_revision", "view_digest", "dependency_digest")},
        "decision": operation or {"op": "keep"}, "speech": speech,
        "encouragement_id": None, "release": "rest_end" if p["phase"] == "rest" else "immediate"})


def decide_once(prepared, model, templates):
    """One call outside the tap/DB transaction; no retry or prose fallback.

    model receives defensive wire data and the strict output schema. Timeout and
    scheduling belong to the caller; any exception leaves preparation pending.
    """
    p = PreparedNext(dict(prepared))
    output = model(p.to_dict(), json.loads(json.dumps(TrainerDecision.SCHEMA)))
    d = TrainerDecision.from_json(output) if isinstance(output, str) else TrainerDecision(dict(output))
    return _checked_decision(d, p, templates)


def approval_command(decision, prepared, templates, command_id):
    d = _checked_decision(decision, prepared, templates)
    return CommandEnvelope({"schema": 2, "session_id": d["session_id"],
        "command_id": command_id, "actor": "trainer", "event_type": "approve_step",
        "expected_revision": d["base_revision"], "args": {"decision": d.to_dict()},
        "source_ref": {"kind": "trainer", "ref": command_id}})


def _approval(decision, prepared, templates, approval_id):
    p = PreparedNext(dict(prepared))
    d = decision.to_dict() if isinstance(decision, TrainerDecision) else dict(decision)
    d.update({k: p[k] for k in ("session_id", "base_revision", "view_digest", "dependency_digest")})
    d = _checked_decision(d, p, templates)
    return TrainerApproval({"id": approval_id, **{k: p[k] for k in (
        "session_id", "base_revision", "view_digest", "dependency_digest", "policy_bundle_id")},
        "decision": d.to_dict(), "cue_ast": d["speech"],
        "catalog_version": p["dependencies"]["catalog_version"],
        "expires_epoch": p["dependencies"]["session_epoch"],
        "status": "prepared" if p["phase"] == "rest" else "bound"})


def bind_committed(command, before, receipt, after, templates, approval_id):
    """Called with the trusted writer's result; never publish proposed numbers.

    Kit must validate and store this bound approval within approve_step's atomic
    transaction. This pure function performs no transaction or persistence.
    """
    c = CommandEnvelope(dict(command))
    if c["event_type"] != "approve_step":
        raise ValidationError("approval command required")
    d = _checked_decision(c["args"]["decision"], before, templates)
    p, r = bind_receipt(after, receipt)
    if (r["session_id"] != c["session_id"] or r["command_id"] != c["command_id"] or
            r["revision"] != c["expected_revision"] + 1 or r["commit_state"] != "committed"):
        raise ValidationError("approval receipt does not commit this command")
    # Speech AST is unchanged. Only references bind to resulting canonical slots.
    return _approval(d, p, templates, approval_id)


def rebind_rest_end(approval, before, receipt, after, templates, approval_id):
    """Silent revision rebind; compare semantic bytes, not just supplied hashes."""
    a = TrainerApproval(dict(approval))
    old = PreparedNext(dict(before))
    new, r = bind_receipt(after, receipt)
    _validate_approval(a, old, templates)
    if (a["status"] != "prepared" or a["decision"]["release"] != "rest_end" or
            old["phase"] != "rest" or new["phase"] != "ready" or
            old["rest_deadline_at"] is None or
            r["commit_state"] != "committed" or new["rest_deadline_at"] is not None or
            new["base_revision"] != old["base_revision"] + 1 or
            a["id"] == approval_id):
        raise ValidationError("not a rest-end approval transition")
    if (new["session_id"] != old["session_id"] or
            new["dependencies"] != old["dependencies"] or
            new["dependency_digest"] != old["dependency_digest"]):
        raise ValidationError("prepared dependencies changed")
    # Rebuild both to detect forged/stale digests and every semantic fact used.
    for p in (old, new):
        expected = _semantic_check(p, templates)
        if expected["dependencies"] != p["dependencies"]:
            raise ValidationError("invalid dependency projection")
    return _approval(a["decision"], new, templates, approval_id)


def _semantic_check(prepared, templates):
    p = PreparedNext(dict(prepared))
    receipt = {"schema": 2, "session_id": p["session_id"], "command_id": "projection-check",
        "receipt_id": p["receipt_id"], "revision": p["base_revision"],
        "view_digest": p["view_digest"], "affected_row_ids": [], "outbox_id": None,
        "delivery_state": "ready", "commit_state": "no_state_change"}
    expected = build_prepared(receipt, p, templates)
    for key in ("dependencies", "dependency_digest", "slots", "cue_candidates", "cue_cadence"):
        if p[key] != expected[key]:
            raise ValidationError("invalid prepared projection: " + key)
    return expected


def _validate_approval(approval, prepared, templates):
    a, p = TrainerApproval(dict(approval)), _semantic_check(prepared, templates)
    if a["status"] not in ("bound", "prepared"):
        raise ValidationError("inactive trainer approval")
    for key in ("session_id", "base_revision", "view_digest", "dependency_digest", "policy_bundle_id"):
        if a[key] != p[key]:
            raise ValidationError("approval binding mismatch: " + key)
    if (a["expires_epoch"] != p["dependencies"]["session_epoch"] or
            a["catalog_version"] != p["dependencies"]["catalog_version"]):
        raise ValidationError("approval epoch/catalog mismatch")
    _checked_decision(a["decision"], p, templates)
    return a, p


@dataclass(frozen=True)
class SpeechPart:
    text: str
    template_id: str
    slot_ref: str = None
    slot_type: str = None
    receipt_id: str = None


@dataclass(frozen=True)
class CompiledSpeech:
    text: str
    parts: tuple
    approval_id: str
    receipt_id: str
    revision: int


def _decimal(value, scale):
    return format(Decimal(value) / Decimal(scale), "f").rstrip("0").rstrip(".") if value % scale else str(value // scale)


def _format_slot(slot):
    slot = TypedSlot(dict(slot))
    kind, value = slot["type"], slot["value"]
    if kind in ("Load", "PlateTotalPerSide"):
        return _decimal(value, 1000) + "kg"
    if kind == "PlateDeltaPerSide":
        if value == 0:
            return copy_text('plate_keep')
        suffix = copy_text('plate_add' if value > 0 else 'plate_remove')
        return _decimal(abs(value), 1000) + suffix
    if kind == "Duration":
        return _decimal(value, 1000) + copy_text('seconds')
    if kind == "Count":
        key = {"breaths": "count_breaths", "steps": "steps"}[value["unit"]]
        return str(value["value"]) + copy_text(key)
    if kind == "RIR":
        return str(value["value"]) + ("+" if value["is_lower_bound"] else "")
    if kind == "EvidenceClaim":
        if value["claim_key"] != "entry_no_issues" or value["scope"] != "entry":
            raise ValidationError("unsupported evidence copy")
        return copy_text('entry_no_issues')
    return str(value)


def compile_speech(approval, receipt, prepared, templates, *, labels=None):
    """Publisher consumes only this result; every numeric part has slot lineage."""
    p, r = bind_receipt(prepared, receipt)
    a, p = _validate_approval(approval, p, templates)
    if a["status"] != "bound":
        raise ValidationError("prepared approval has not been released")
    if a["decision"]["release"] == "rest_end" and p["phase"] != "ready":
        raise ValidationError("rest-end speech requires a committed ready phase")
    parts = []
    for segment in a["cue_ast"]:
        key = segment.get("template_id", segment.get("cue_id"))
        template = Template(dict(templates[key]))
        if parts:
            parts.append(SpeechPart("\n", key))
        for literal, field, spec, conversion in string.Formatter().parse(template["copy"]):
            if spec or conversion or (field is not None and not field.isidentifier()):
                raise ValidationError("unsafe template formatting")
            if literal:
                parts.append(SpeechPart(literal, key))
            if field is not None:
                ref = segment["slots"][field]["ref"]
                slot = p["slots"][ref]
                text = labels.slot_text(slot,p) if labels else None
                parts.append(SpeechPart(text if text is not None else _format_slot(slot), key, ref,
                                        slot["type"], slot["receipt_id"]))
    return CompiledSpeech("".join(part.text for part in parts), tuple(parts),
                          a["id"], r["receipt_id"], r["revision"])


# /2 projection preserves the kit's committed scalar and program facts. The
# existing compiler still supplies typed slots and reviewed cue candidates.
PRESERVATION_REQUIRED_FEATURES = frozenset(('slot_program/1', 'ordered_blocks/1',
    'prescription_hook/1', 'typed_doses/1', 'history_bindings/1',
    'verified_equipment/1', 'source_ranges/1', 'maintenance_hold/1',
    'v1_progression/1', 'v1_ramps/1', 'laterality/1', 'open_until_rir/1'))
# Source arithmetic, transactional topology and history are covered by the
# companion kit contract and installed scratch preservation gate.
PROGRAM_FEATURES = PRESERVATION_REQUIRED_FEATURES
PROGRAM_COMMAND_VERSION = 1
PROGRAM_PROJECTION_VERSION = 1


def build_prepared_program(receipt, snapshot, templates, program):
    from copy import deepcopy
    if program.get('schema') != 'program_projection/1':
        raise ValidationError('unsupported program projection')
    if sorted(r['set_id'] for r in program['rows']) != sorted(snapshot['row_ids']):
        raise ValidationError('program projection must cover every committed row')
    compiled = build_prepared(receipt, snapshot, templates)
    result = deepcopy(snapshot)
    for key in ('dependencies', 'dependency_digest', 'slots', 'cue_candidates', 'cue_cadence'):
        result[key] = compiled[key]
    result['program'] = deepcopy(program)
    return result
