"""Observable candidate-event screening and an independent-outcome design table.

This interface never classifies death or fits a survival/prediction model. It
reuses the existing source-bound independent fate-record validator. Null outcome
records remain null, including after dimming, tracking gaps or nuclear changes.
"""
from copy import deepcopy
import math

from .native_record import FIELDS, normalize_record
from .records import normalize_fate


OBSERVABLE_FEATURES = ('nuclear_area_px', 'raw488_focus_score', 'raw488_mean',
                       'raw488_contrast_range', 'raw488_nonzero_support_fraction',
                       'mask_fill_fraction')
PREDICTOR_FEATURES = tuple(dict.fromkeys((*FIELDS, *OBSERVABLE_FEATURES)))


def _need(condition, reason):
    if not condition:
        raise ValueError('PI fate interface: ' + reason)


def _number(value, name, *, nullable=True):
    _need((nullable and value is None) or type(value) in (int, float) and math.isfinite(value),
          'finite recorded number or explicit null required: ' + name)
    return value


def _native_map(native_rows, wanted):
    rows = {}
    if isinstance(native_rows, dict):
        _need(set(wanted) <= native_rows.keys(), 'requested native observation UID absent')
        iterator = (native_rows[uid] for uid in wanted)
    else:
        iterator = native_rows
    for row in iterator:
        uid = row.get('observation_uid')
        if uid not in wanted:
            continue
        normalize_record(row)
        _need(uid not in rows, 'duplicate requested native observation UID')
        rows[uid] = row
    _need(set(rows) == set(wanted), 'requested native observation UID absent')
    return rows


def iter_source_event_screens(source, graph, native_rows, *, policy):
    """One native traversal, then linear component screening for an ordinary worker.

    ``native_rows`` is the unchanged flat-row iterator from the completed native
    SQLite/JSONL index, e.g. core read_index_rows(source). Only 488-derived
    features and immutable bindings are retained in memory. The caller streams
    results to its own durable compressed tables; no job or output is created
    here. Every component, including singletons, receives a nullable fate state.
    """
    _need(graph.get('status') == 'COMPLETE_PROPOSAL_ACCOUNTING', 'completed source graph required')
    expected = source.get('expected_observation_count')
    _need(type(expected) is int and expected >= 0, 'recorded source observation count required')
    ownership, component_ids = {}, set()
    for component in graph['components']:
        _need(component['component_id'] not in component_ids, 'duplicate source component ID')
        component_ids.add(component['component_id'])
        for uid in component['observation_uids']:
            _need(uid not in ownership, 'observation aliases multiple components')
            ownership[uid] = component['component_id']
    _need(len(ownership) == expected, 'source graph does not cover the complete declared native roster')
    retained = {}
    fields = ('observation_uid', 'source_frame_uid', 'source_sha256', 'mask_array_sha256', 'frame_index',
              'detection_label', 'track_uid', 'well', *OBSERVABLE_FEATURES, 'flags', 'native_qc_flags',
              'detection_flags', 'technical_qc_status', 'touches_frame_boundary')
    iterator = native_rows.values() if isinstance(native_rows, dict) else native_rows
    for row in iterator:
        normalize_record(row)
        uid = row['observation_uid']
        _need(uid in ownership and uid not in retained, 'native UID absent/duplicated in source graph')
        _need(row['source_sha256'] == source['source_sha256'] and row.get('well') == source['well'],
              'native source/well differs from declared event-screen scope')
        retained[uid] = {key: row[key] for key in fields if key in row}
    _need(len(retained) == expected, 'source event-screen native traversal is incomplete')
    for component in graph['components']:
        result = screen_candidate_events(component, retained, policy=policy)
        result['source'] = {key: source.get(key) for key in ('file_id', 'well', 'source_sha256', 'current_version', 'index_path')}
        result['native_row_payload_traversals_for_screening'] = 1
        yield result


def validate_design_partitions(groupings, source_partitions, *, partition_unit):
    """Keep each known well and declared independent unit in one partition."""
    _need(partition_unit in {'well', 'culture_id', 'biological_replicate_id'}, 'unsupported partition unit')
    assignments = {}
    for source, grouping in groupings.items():
        split = source_partitions.get(source)
        _need(split in {None, 'development', 'evaluation'}, 'unsupported partition')
        keys = []
        if grouping.get('well') is not None:
            keys.append(('well', grouping.get('culture_id'), grouping['well']))
        if grouping.get(partition_unit) is not None:
            keys.append(('declared_unit', partition_unit, grouping[partition_unit]))
        for key in keys:
            _need(key not in assignments or assignments[key] == split,
                  'same well/independent unit crosses development/evaluation partitions')
            assignments[key] = split
    return True


def screen_candidate_events(component, native_rows, *, policy):
    """Screen declared 488-derived changes for review; return no fate labels.

    Rules have an explicit feature, absolute_change_at_least and/or
    relative_change_at_least. No scientific threshold is supplied by default.
    Comparisons require adjacent observed visits and the same source identity;
    neither a missing UID nor 561 brightness can trigger a putative death.
    """
    _need(isinstance(policy.get('policy_id'), str) and policy['policy_id'], 'versioned screening policy required')
    rules = policy.get('rules')
    _need(isinstance(rules, list), 'explicit rule list required; [] means not configured')
    for rule in rules:
        _need(rule.get('feature') in OBSERVABLE_FEATURES, 'screening uses only declared available 488/nuclear features')
        keys = set(rule) - {'feature'}
        _need(keys and keys <= {'absolute_change_at_least', 'relative_change_at_least'}, 'explicit supported screening change rule required')
        for key in keys:
            _need(_number(rule[key], key, nullable=False) >= 0, 'nonnegative declared screening threshold required')
    slots = component.get('slots')
    _need(isinstance(slots, list) and slots and [s['frame_index'] for s in slots] == list(range(len(slots))),
          'complete ordered visit roster, including unobserved slots, required')
    wanted = [slot['observation_uid'] for slot in slots if slot.get('observation_uid') is not None]
    _need(wanted == component.get('observation_uids') and len(wanted) == len(set(wanted)), 'component membership/slots differ')
    rows = _native_map(native_rows, wanted)
    source_sha = {row['source_sha256'] for row in rows.values()}
    _need(len(source_sha) <= 1, 'candidate cannot cross received sources')
    observations, changes, events = [], [], []
    previous = None
    for slot in slots:
        frame, uid = slot['frame_index'], slot.get('observation_uid')
        row = rows.get(uid)
        if row is None:
            _need(slot.get('status') != 'OBSERVED', 'observed slot cannot invent a missing native UID')
            acquisition = slot.get('acquisition_status', 'UNKNOWN')
            observations.append({'frame_index': frame, 'observation_uid': None,
                'observability': 'NO_OBSERVED_CANDIDATE_UID' if acquisition == 'ACQUIRED' else
                                 'UNKNOWN_ACQUISITION' if acquisition == 'UNKNOWN' else 'UNAVAILABLE_ACQUISITION',
                'acquisition_status': acquisition, 'candidate_slot_status': slot.get('status'),
                'event_observed': None, 'fate_state': None, 'censoring': None})
            previous = None
            continue
        _need(row['frame_index'] == frame and slot.get('status') == 'OBSERVED', 'native/component frame differs')
        features = {field: _number(row.get(field), field) for field in OBSERVABLE_FEATURES}
        flags = {field: deepcopy(row.get(field)) for field in ('flags', 'native_qc_flags', 'detection_flags',
                 'technical_qc_status', 'touches_frame_boundary', 'mask_fill_fraction')}
        observations.append({'frame_index': frame, 'observation_uid': uid,
            'source_frame_uid': row['source_frame_uid'], 'mask_array_sha256': row['mask_array_sha256'],
            'observability': 'NUCLEAR_FEATURES_PRESENT_IDENTITY_AND_FATE_UNREVIEWED' if any(v is not None for v in features.values())
                             else 'UNASSESSABLE_NO_RECORDED_NUCLEAR_FEATURES',
            'features': features, 'native_qc': flags, 'event_observed': None, 'fate_state': None, 'censoring': None})
        if previous is not None:
            earlier_frame, earlier_uid, earlier_features = previous
            deltas, triggered = {}, []
            for feature in OBSERVABLE_FEATURES:
                a, b = earlier_features[feature], features[feature]
                delta = None if a is None or b is None else b - a
                relative = None if delta is None or a == 0 else delta / abs(a)
                deltas[feature] = {'signed_change': delta, 'relative_change': relative,
                                   'zero_previous_denominator': a == 0 if a is not None else None}
            for rule in rules:
                values = deltas[rule['feature']]
                for threshold, metric in (('absolute_change_at_least', 'signed_change'),
                                          ('relative_change_at_least', 'relative_change')):
                    if threshold in rule and values[metric] is not None and abs(values[metric]) >= rule[threshold]:
                        triggered.append({'feature': rule['feature'], 'rule': threshold, 'threshold': rule[threshold],
                                          'observed_signed_change': values[metric]})
            change = {'from_frame': earlier_frame, 'to_frame': frame, 'from_uid': earlier_uid, 'to_uid': uid,
                      'changes': deltas, 'triggered_rules': triggered, 'identity_status': 'AUTOMATED_PROPOSAL_UNVALIDATED'}
            changes.append(change)
            if triggered:
                events.append({'component_id': component['component_id'], 'source_sha256': row['source_sha256'],
                    'candidate_event': 'OBSERVED_NUCLEAR_FEATURE_CHANGE_REVIEW_CANDIDATE',
                    'frame_order_interval': {'lower': earlier_frame, 'upper': frame, 'exact_event_time': False},
                    'evidence_observation_uids': [earlier_uid, uid], 'triggered_rules': triggered,
                    'review_status': 'UNREVIEWED', 'event_observed': None, 'fate_state': None,
                    'censoring': None, 'soma_neurite_membrane_evidence': 'NOT_AVAILABLE_FROM_THIS_INTERFACE'})
        previous = (frame, uid, features)
    return {'schema': 'tmem.observable_candidate_events.v1', 'policy': deepcopy(policy),
            'component_id': component['component_id'], 'source_sha256': next(iter(source_sha), None),
            'status': 'SCREENED_NUCLEAR_FEATURES_ONLY' if rules else 'NO_SCREENING_RULES_CONFIGURED',
            'observation_process': observations, 'adjacent_observed_changes': changes, 'candidate_events': events,
            'biological_fate': 'UNASSESSABLE_WITHOUT_INDEPENDENT_ASSAY_SUPPORTED_REVIEW',
            'event_observed': None, 'reporter_used_to_define_outcome': False,
            'labels_created': False, 'native_measurements_modified': False,
            'limitations': ['Nuclear-feature change is a review candidate, never a death label.',
                           'No soma, membrane or neurite integrity is inferred.',
                           'No comparison crosses an unobserved candidate slot.']}


def prepare_temporal_analysis(scope, annotations, native_rows, *, design, timing_authority=None):
    """Build a leakage-checked earlier-feature table; do not fit a model.

    Input outcomes pass the existing independent identity/fate validator first.
    The landmark and lag use visit order, not invented physical time. Absolute
    time analyses need their separate verified clock/design. Experimental units
    and missing assignments are carried forward; unresolved outcomes are null.
    """
    _need(design.get('schema') == 'tmem.temporal_prediction_design.v1' and
          isinstance(design.get('design_id'), str) and design['design_id'], 'versioned temporal design required')
    _need(design.get('time_basis') == 'FRAME_INDEX', 'this interface implements visit-order features only; no unverified physical time')
    landmark, lag = design.get('landmark_frame_index'), design.get('minimum_lag_frames')
    _need(type(landmark) is int and type(lag) is int and 0 <= lag <= landmark, 'nonnegative declared landmark/lag required')
    features = design.get('features')
    _need(isinstance(features, list) and features and len(features) == len(set(features))
          and all(field in PREDICTOR_FEATURES for field in features), 'declared available earlier predictor fields required')
    unit = design.get('partition_unit')
    _need(unit in {'well', 'culture_id', 'biological_replicate_id'}, 'declared experimental partition unit required')
    partitions = design.get('source_partitions')
    _need(isinstance(partitions, dict) and all(value in {'development', 'evaluation'} for value in partitions.values()),
          'explicit development/evaluation source partitions required')
    minimum_units = design.get('minimum_independent_units')
    _need(type(minimum_units) is int and minimum_units >= 2, 'explicit minimum independent-unit requirement needed; no power claim implied')
    normalized = normalize_fate(scope, annotations, timing_authority)
    _need(set(partitions) <= set(annotations['grouping']), 'partition names include a source outside the reference scope')
    validate_design_partitions(annotations['grouping'], partitions, partition_unit=unit)
    groups = {row['identity_group_id']: row for row in annotations['identity_groups']}
    frame_scope = {row['frame_id']: row for row in scope['frames']}
    wanted = {uid for group in groups.values() for frame in group['frames']
              if frame['frame_index'] <= landmark-lag for uid in frame['observation_uids']}
    native = _native_map(native_rows, wanted)
    records, assignments, independent_units = [], {}, set()
    for row in normalized['records']:
        uses_reporter = any(field in FIELDS and not field.endswith('_area_px') for field in features)
        if uses_reporter and row['event_observed'] is not None:
            _need(row.get('criteria', {}).get('reporter_used_to_define_endpoint') is False,
                  'reporter-defined endpoint cannot be analyzed using reporter predictors')
        group = groups[row['identity_group_id']]
        source, grouping = row['source_id'], row['grouping']
        split, unit_value = partitions.get(source), grouping.get(unit)
        reasons = []
        if unit_value is None: reasons.append('UNASSIGNED_EXPERIMENTAL_UNIT')
        else:
            independent_units.add(unit_value)
            _need(unit_value not in assignments or assignments[unit_value] == split,
                  'same independent unit crosses development/evaluation partitions')
            assignments[unit_value] = split
        if split is None: reasons.append('UNASSIGNED_PARTITION')
        for key in ('well', 'culture_id', 'biological_replicate_id'):
            if grouping.get(key) is None: reasons.append('UNASSIGNED_' + key.upper())
        eligible = [frame for frame in group['frames'] if frame['frame_index'] <= landmark-lag and frame['observation_uids']]
        feature_row, feature_frame = None, None
        if not eligible: reasons.append('NO_PRE_LANDMARK_OBSERVATION')
        else:
            latest = max(eligible, key=lambda frame: frame['frame_index'])
            if len(latest['observation_uids']) != 1: reasons.append('MULTIPLE_NATIVE_INSTANCES_AT_FEATURE_VISIT')
            else:
                uid = latest['observation_uids'][0]
                feature_row, feature_frame = native[uid], latest['frame_index']
                authority = frame_scope[latest['frame_id']]
                _need(feature_row['source_sha256'] == authority['source_sha256']
                      and feature_row['source_frame_uid'] == authority['source_frame_uid']
                      and feature_row['frame_index'] == authority['frame_index']
                      and feature_row['mask_array_sha256'] == authority['mask_array_sha256'], 'predictor/reference immutable binding differs')
                if grouping.get('well') is not None and feature_row.get('well') is not None:
                    _need(grouping['well'] == feature_row['well'], 'predictor/reference well assignment differs')
        if row['event_observed'] is None: reasons.append('INDEPENDENT_OUTCOME_UNRESOLVED')
        lower, upper = row['frame_order_bounds']['last_live'], row['frame_order_bounds']['first_dead']
        if row['event_observed'] is True:
            if lower is None: reasons.append('LEFT_CENSORED_NO_PRE_EVENT_RISK_SET')
            elif lower < landmark or upper <= landmark: reasons.append('EVENT_INTERVAL_NOT_AFTER_LANDMARK')
        elif row['event_observed'] is False and (lower is None or lower <= landmark):
            reasons.append('NO_POST_LANDMARK_REVIEWED_FOLLOWUP')
        values = {field: None if feature_row is None else _number(feature_row.get(field), field) for field in features}
        if any(value is None for value in values.values()): reasons.append('MISSING_PREDICTOR_VALUES_NO_IMPUTATION')
        records.append({'record_id': row['record_id'], 'identity_group_id': row['identity_group_id'],
            'source_id': source, 'source_sha256': row['source_sha256'], 'grouping': deepcopy(grouping),
            'split': split, 'landmark_frame_index': landmark, 'feature_cutoff_frame_index': landmark-lag,
            'feature_observation_uid': None if feature_row is None else feature_row['observation_uid'],
            'feature_frame_index': feature_frame, 'features': values, 'event_observed': row['event_observed'],
            'frame_order_bounds': deepcopy(row['frame_order_bounds']), 'event_interval': deepcopy(row['event_interval']),
            'time_basis': 'FRAME_INDEX_NOT_ELAPSED_SURVIVAL_TIME', 'readiness_reasons': sorted(set(reasons))})
    outcomes = sum(row['event_observed'] is not None for row in records)
    reasons = []
    if not outcomes: reasons.append('NO_INDEPENDENT_OUTCOMES')
    if len(independent_units) < minimum_units: reasons.append('INSUFFICIENT_DECLARED_INDEPENDENT_UNITS')
    if {row['split'] for row in records} != {'development', 'evaluation'}: reasons.append('NO_SEPARATE_DEVELOPMENT_EVALUATION_PARTITIONS')
    if any(row['readiness_reasons'] for row in records): reasons.append('RECORD_READINESS_REQUIREMENTS_UNMET')
    return {'schema': 'tmem.temporal_predictor_table.v1', 'design': deepcopy(design), 'records': records,
        'status': 'UNEVALUATED_NO_INDEPENDENT_OUTCOMES' if not outcomes else 'FEATURE_DESIGN_TABLE_PREPARED_MODEL_UNEVALUATED',
        'generated_reference_fixture_only': scope.get('synthetic_fixture') is True,
        'independent_outcome_records': outcomes, 'independent_unit_count': len(independent_units),
        'technical_design_requirements_met': not reasons, 'readiness_reasons': reasons,
        'native_measurements_modified': False, 'labels_created': False,
        'model_fitted': False, 'mortality_rate': None, 'survival_curve': None, 'hazard_model': None,
        'prediction_accuracy': None, 'biological_performance': 'UNEVALUATED',
        'reference_validation': {'status': normalized['status'],
            'credential_verification': normalized['credential_verification'],
            'biological_fate_validation': normalized['biological_fate_validation']},
        'limitations': ['Technical table readiness does not establish statistical adequacy or biological validity.',
                       'No intensity cutoff is fitted and no reporter feature defines the endpoint.',
                       'Unknown outcomes are not censored zeros; missing predictors are not imputed.']}
