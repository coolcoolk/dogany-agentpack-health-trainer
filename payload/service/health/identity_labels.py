"""Pack-side label hook for frozen v2 and kit-owned renderers.

Callers supply the catalog pinned to EACH snapshot, never today's catalog.
The hook does not register facts, approve copy, or write kit state. Catalog
proposals go through the existing authenticated installer/registration seat.
"""
from execution_identity import from_v2
from exercise_identity import resolve
import ui_labels


def catalog_entry(name, *, catalog_version, cue_version, review_status='proposed', execution=None):
    """Compose an existing frozen CatalogEntry; proposed stays proposed."""
    from exercise_catalog import CATALOG, CLOSE_GAPS, cached_identity
    from v2.policy import CatalogEntry
    parts = ui_labels.exercise_parts(name, execution=execution)
    identity = parts['identity']
    record = CATALOG.get(identity['key']) or CLOSE_GAPS.get(identity['key']) or cached_identity(name) or {}
    equipment = identity['equipment']
    kind = equipment if equipment in ('barbell','dumbbell','machine','bodyweight','band','kettlebell') else (
        'machine' if equipment in ('cable','smith_machine','bodyweight_assist','v_squat_machine') else 'other')
    if identity['load_form'] in ('bodyweight','bodyweight_plus'):
        kind = 'bodyweight'
    basis = 'assistance' if identity['load_form'] == 'assist' else identity['load_basis']
    value = dict(exercise_id=identity['key'], variant_id=identity['variant_id'],
        movement=identity['movement_key'], grip=identity.get('grip') or 'not_applicable',
        implement_kind=kind, implement_count=identity['implement_count'], load_basis=basis,
        laterality=identity['laterality'], compatible_machine_capabilities=identity.get('machine_compatibility',[]),
        cue_version=cue_version, catalog_version=catalog_version, review_status=review_status,
        multi_joint=record.get('rep_class') == 'compound',
        free_weight=kind in ('barbell','dumbbell','kettlebell'), display_name=parts['name'])
    return CatalogEntry(value).to_dict()


class SnapshotLabels:
    """Typed label adapter; missing historical facts fail explicitly.

    `catalogs` is keyed by (catalog_version, variant_id). The supplied records
    must be the authenticated pinned history export. No current-state lookup.
    """
    def __init__(self, catalogs):
        self.catalogs = {(c['catalog_version'],c['variant_id']): dict(c) for c in catalogs}
        if len(self.catalogs) != len(catalogs):
            raise ValueError('duplicate pinned catalog')

    def parts(self, snapshot, amount):
        catalog = self.catalogs[(snapshot['catalog_version'],snapshot['variant_id'])]
        identity = from_v2(catalog, snapshot)
        return dict(name=ui_labels.exercise_laterality_name(
                        catalog['display_name'], identity.get('laterality')),
                    load=ui_labels.exercise_load(identity, amount), identity=identity)

    def _snapshot(self, state, snapshot_id):
        found = [s for s in state['equipment'] if s['id'] == snapshot_id]
        if len(found) != 1:
            raise ValueError('one pinned equipment snapshot required')
        return found[0]

    def set_parts(self, row, state, amount):
        return self.parts(self._snapshot(state,row['equipment_snapshot_id']),amount)

    def lift_name(self, lift, state):
        return self.parts(self._snapshot(state,lift['implement_resolution_id']),None)['name']

    def slot_text(self, slot, prepared):
        if slot['type'] == 'LiftName':
            # The builder already binds this literal to the approved catalog.
            if slot['value'] != prepared['catalog']['display_name']:
                raise ValueError('LiftName disagrees with pinned catalog')
            return ui_labels.exercise_laterality_name(
                slot['value'], prepared['catalog'].get('laterality'))
        if slot['type'] == 'Load':
            return self.parts(prepared['equipment'],slot['value']/1000)['load']
        return None
