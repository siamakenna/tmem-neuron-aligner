"""Validate supplied fate evidence; no endpoint/identity inference or analysis.

See FATE_RECORDS.md. The old 47-field draft is preserved, not silently imported.
An explicit reviewed identity scope and endpoint evidence are supplied inputs,
not conclusions generated here. Credentials and physical timing are not proved
by this tool. Blank/AI-only input remains UNEVALUATED. No red values are read.
"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import hashlib
import json
import math
import re

from .reference_import import FRAME_BINDING_FIELDS, _scope, digest

IDENTITY_STATES = {'UNREVIEWED', 'PROVISIONAL', 'UNRESOLVED',
                   'REVIEWED_RELIABLE_FOR_DEFINED_WINDOW'}
PROCESS_STATES = {'TECHNICAL_LOSS', 'OUT_OF_FIELD', 'TRACKING_UNRESOLVED',
                  'UNAVAILABLE', 'UNCERTAIN', 'END_OF_OBSERVATION'}


def need(condition, message):
    if not condition:
        raise ValueError('Fate records: ' + message)


def identifier(value):
    need(isinstance(value, str) and bool(value.strip()), 'nonempty explicit identifier required')
    return value


def stamp(value):
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise ValueError('Fate records: timezone-aware ISO timestamp required') from error
    need(result.utcoffset() is not None, 'timezone-aware ISO timestamp required')
    return result


def pins(values, required=False):
    need(isinstance(values, list) and (bool(values) or not required),
         'explicit evidence-pin list required')
    for value in values:
        need(isinstance(value, dict) and set(value) == {'path', 'sha256'} and
             isinstance(value['path'], str) and Path(value['path']).is_absolute() and
             isinstance(value['sha256'], str) and
             re.fullmatch('[0-9a-f]{64}', value['sha256']), 'absolute evidence byte pin required')
    return values


def exact_frame(row, frames):
    need(isinstance(row, dict) and row.get('frame_id') in frames, 'frame outside source scope')
    frame = frames[row['frame_id']]
    for key in FRAME_BINDING_FIELDS:
        need(type(row.get(key)) is type(frame[key]) and row[key] == frame[key],
             'source/frame/mask/raw binding differs: ' + key)
    uids = row.get('observation_uids')
    need(isinstance(uids, list) and all(isinstance(u, str) for u in uids) and
         len(uids) == len(set(uids)) and set(uids) <= set(frame['observation_uids']),
         'observation UID is duplicate or outside this exact native frame/mask')
    return frame


def blank_fate(scope):
    frames, _ = _scope(scope)
    sources = {f['source_id']: f['source_sha256'] for f in frames.values()}
    return dict(schema='tmem.fate_annotations.v1', scope_content_sha256=digest(scope),
        sessions=[], identity_groups=[], records=[],
        grouping={sid: dict(source_sha256=sha, well=None, culture_id=None,
                           biological_replicate_id=None) for sid, sha in sources.items()})


def timing_map(scope, timing, frames):
    if timing is None:
        return {}
    need(timing.get('schema') == 'tmem.verified_acquisition_times.v1' and
         timing.get('status') == 'VERIFIED_ACQUISITION_TIMES' and
         timing.get('scope_content_sha256') == digest(scope),
         'verified timing authority must bind the exact scope')
    pins(timing.get('evidence'), required=True)
    need(isinstance(timing.get('frames'), list) and timing['frames'], 'explicit timing-frame list required')
    result, order = {}, {}
    for row in timing['frames']:
        frame = exact_frame(row, frames)
        fid = frame['frame_id']
        need(fid not in result, 'duplicate timing frame')
        value = row.get('acquired_at'); parsed = stamp(value)
        result[fid] = value
        key = (frame['source_id'], frame['frame_index'])
        need(key not in order or order[key] == parsed, 'same source frame has conflicting times')
        order[key] = parsed
    for source in {k[0] for k in order}:
        values = [v for (sid, index), v in sorted(order.items()) if sid == source]
        need(all(a < b for a, b in zip(values, values[1:])),
             'verified acquisition times contradict frame order')
    return result


def normalize_fate(scope, annotations, timing_authority=None):
    """Pure metadata validation. Input declarations are preserved, never labels inferred."""
    frames, _ = _scope(scope)
    need(annotations.get('schema') == 'tmem.fate_annotations.v1' and
         annotations.get('scope_content_sha256') == digest(scope), 'stale/incorrect fate scope')
    for key in ['sessions', 'identity_groups', 'records']:
        need(isinstance(annotations.get(key), list), 'explicit fate collection required: ' + key)
    sources = {}
    for frame in frames.values():
        sid = frame['source_id']; sha = frame['source_sha256']
        need(sid not in sources or sources[sid] == sha, 'source ID aliases different source hashes')
        sources[sid] = sha
    grouping = annotations.get('grouping')
    need(isinstance(grouping, dict) and set(grouping) == set(sources),
         'explicit grouping for each source required, with null for unresolved fields')
    for sid, value in grouping.items():
        need(isinstance(value, dict) and value.get('source_sha256') == sources[sid],
             'grouping source differs')
        for key in ['well', 'culture_id', 'biological_replicate_id']:
            need(key in value and (value[key] is None or
                 isinstance(value[key], str) and bool(value[key].strip())),
                 'unknown grouping must remain null: ' + key)
    sessions, qualified = {}, {}
    for session in annotations['sessions']:
        sid = identifier(session.get('session_id'))
        need(sid not in sessions, 'duplicate session')
        identifier(session.get('reviewer_id'))
        need(session.get('reviewer_kind') in {'HUMAN', 'AI_TECHNICAL_AGENT'} and
             session.get('qualification_status') in {'DECLARED_QUALIFIED', 'NOT_CONFIRMED'} and
             isinstance(session.get('qualification_record'), str), 'explicit reviewer provenance required')
        if session['qualification_status'] == 'DECLARED_QUALIFIED':
            identifier(session['qualification_record'])
        elapsed = session.get('elapsed_minutes')
        need(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0,
             'explicit finite nonnegative review time required')
        need(stamp(session.get('reviewed_at')) <= stamp(session.get('locked_at')),
             'review lock precedes review')
        sessions[sid] = session
        qualified[sid] = (session['reviewer_kind'] == 'HUMAN' and
                          session['qualification_status'] == 'DECLARED_QUALIFIED')
    groups, observation_owners = {}, {}
    for group in annotations['identity_groups']:
        gid = identifier(group.get('identity_group_id'))
        need(gid not in groups and group.get('status') in IDENTITY_STATES,
             'duplicate identity group or unsupported identity state')
        sid = group.get('source_id')
        need(sid in sources and group.get('source_sha256') == sources[sid],
             'identity source differs')
        members = group.get('frames'); need(isinstance(members, list) and members,
                                           'explicit identity-window frame membership required')
        seen, indices = {}, []
        for row in members:
            frame = exact_frame(row, frames)
            need(frame['source_id'] == sid and frame['source_sha256'] == group['source_sha256'],
                 'cross-source identity window')
            fid = frame['frame_id']; need(fid not in seen, 'duplicate identity frame')
            seen[fid] = row; indices.append(frame['frame_index'])
            for uid in row['observation_uids']:
                need(uid not in observation_owners, 'same native observation aliases multiple identity groups')
                observation_owners[uid] = gid
        need(len(set(indices)) == len(indices) and indices == sorted(indices),
             'identity frame window must be explicit and ordered; no two ROI instances per visit')
        need(group.get('red_used_for_identity') is False, 'red must not define identity')
        pins(group.get('review_evidence'), group['status'] == 'REVIEWED_RELIABLE_FOR_DEFINED_WINDOW')
        if group['status'] == 'REVIEWED_RELIABLE_FOR_DEFINED_WINDOW':
            need(group.get('session_id') in sessions, 'reviewed identity needs its supplied session')
        groups[gid] = (group, seen)
    times = timing_map(scope, timing_authority, frames)
    if timing_authority is not None:
        for group, members in groups.values():
            if group['status'] == 'REVIEWED_RELIABLE_FOR_DEFINED_WINDOW':
                locked = stamp(sessions[group['session_id']]['locked_at'])
                need(all(stamp(times[fid]) <= locked for fid in members if fid in times),
                     'reviewed identity lock predates a verified acquisition in its window')
    output, seen_ids, seen_groups = [], set(), set()
    for record in annotations['records']:
        rid = identifier(record.get('record_id')); gid = record.get('identity_group_id')
        need(rid not in seen_ids and gid not in seen_groups and gid in groups,
             'duplicate/conflicting fate record or unknown identity group')
        seen_ids.add(rid); seen_groups.add(gid); group, members = groups[gid]
        for key in ['source_id', 'source_sha256']:
            need(key not in record or record[key] == group[key], 'record source contradicts identity scope')
        need(not any(k in record for k in ['event_observed', 'event_interval',
                 'frame_order_bounds', 'verified_acquisition_bounds']), 'do not import already-normalized fate')
        need(record.get('death_time_is_exact') is None or
             type(record['death_time_is_exact']) is bool and record['death_time_is_exact'] is False,
             'an observed visit interval is not an exact death time')
        state = record.get('fate_state'); review = record.get('review_status')
        need(review in {'UNREVIEWED', 'REVIEWED', 'ADJUDICATED'} and
             state in {None, 'OBSERVED_ALIVE', 'REVIEWED_DEATH', 'SUSPECTED_DEATH', 'UNKNOWN'},
             'explicit fate/review state required')
        if review == 'UNREVIEWED':
            need(state is None and record.get('session_id') is None and
                 record.get('last_live') is None and record.get('first_dead') is None,
                 'unreviewed records must not manufacture fate or endpoints')
        else:
            need(state is not None and record.get('session_id') in sessions,
                 'reviewed/unknown fate requires an actual supplied session')
        if review == 'ADJUDICATED':
            identifier(record.get('adjudication_reason'))
            pins([record.get('supersedes')], required=True)
        endpoints = {}
        for name in ['last_live', 'first_dead']:
            value = record.get(name)
            if value is None:
                endpoints[name] = None; continue
            frame = exact_frame(value, frames); fid = frame['frame_id']
            need(fid in members and set(value['observation_uids']) <= set(members[fid]['observation_uids']),
                 'endpoint outside the declared identity membership')
            pins(value.get('evidence'), required=True)
            endpoints[name] = frame['frame_index']
        lower, upper = endpoints['last_live'], endpoints['first_dead']
        need(lower is None or upper is None or lower < upper, 'reversed/equal life-death interval')
        process = record.get('observation_process'); need(isinstance(process, list),
                                                         'explicit observation-process list required')
        process_seen = set()
        for cause in process:
            fid, kind = cause.get('frame_id'), cause.get('state')
            need(fid in members and kind in PROCESS_STATES and (fid, kind) not in process_seen,
                 'duplicate/out-of-window observation-process record')
            process_seen.add((fid, kind)); identifier(cause.get('reason'))
            for key in FRAME_BINDING_FIELDS:
                need(key not in cause or type(cause[key]) is type(frames[fid][key]) and
                     cause[key] == frames[fid][key], 'process source/frame binding differs')
            pins(cause.get('evidence'), required=True)
            if kind == 'OUT_OF_FIELD':
                need(cause.get('field_scope') == 'FULL_ACQUISITION_FOV',
                     'view-crop departure is not evidence of leaving the acquisition field')
            if kind == 'END_OF_OBSERVATION':
                need(cause.get('followup_scope') == 'DECLARED_IDENTITY_WINDOW',
                     'declare observation-window end, not unsupported whole-experiment followup')
        censoring = record.get('censoring')
        need(censoring in {None, 'INTERVAL_EVENT', 'LEFT_CENSORED', 'RIGHT_CENSORED'},
             'unsupported censoring declaration')
        event = None
        need(state != 'OBSERVED_ALIVE' or upper is None, 'alive record contradicts a supplied death bound')
        definite = state == 'REVIEWED_DEATH' or censoring == 'RIGHT_CENSORED'
        if definite:
            need(review != 'UNREVIEWED' and qualified.get(record.get('session_id')) is True and
                 group['status'] == 'REVIEWED_RELIABLE_FOR_DEFINED_WINDOW' and
                 qualified.get(group.get('session_id')) is True,
                 'definite endpoint needs supplied qualified human and reviewed reliable identity')
            criteria = record.get('criteria'); need(isinstance(criteria, dict),
                                                    'explicit independent endpoint criteria required')
            identifier(criteria.get('criterion_id')); pins(criteria.get('approval'), required=True)
            need(criteria.get('red_is_sole_evidence') is False and
                 type(criteria.get('reporter_used_to_define_endpoint')) is bool and
                 type(criteria.get('reporter_is_predictor')) is bool and not
                 (criteria['reporter_used_to_define_endpoint'] and criteria['reporter_is_predictor']),
                 'red-only or circular reporter-defined endpoint is forbidden')
            for endpoint_name in ['last_live', 'first_dead']:
                if record.get(endpoint_name) is not None:
                    fid = record[endpoint_name]['frame_id']
                    need(not any(cause_frame == fid and kind in
                         {'TECHNICAL_LOSS', 'OUT_OF_FIELD', 'UNAVAILABLE', 'UNCERTAIN', 'TRACKING_UNRESOLVED'}
                         for cause_frame, kind in process_seen),
                         'unassessable frame cannot establish a definite ' + endpoint_name + ' bound')
            if state == 'REVIEWED_DEATH':
                need(upper is not None and censoring ==
                     ('LEFT_CENSORED' if lower is None else 'INTERVAL_EVENT'),
                     'reviewed death needs a first-dead bound and explicit interval/left censoring')
                event = True
            else:
                need(state == 'OBSERVED_ALIVE' and lower is not None and upper is None,
                     'right censoring needs reviewed last-live, not unknown fate or absent death')
                identifier(record.get('censor_reason'))
                need(any(frames[fid]['frame_index'] >= lower and kind != 'UNCERTAIN'
                         for fid, kind in process_seen),
                     'right censoring requires explicit subsequent followup/loss context')
                event = False
        else:
            need(censoring is None, 'unresolved fate must not become a censored zero/event')
        basis = record.get('time_basis')
        need(basis in {'FRAME_INDEX', 'VERIFIED_ACQUISITION_TIME'}, 'explicit time basis required')
        native_times = None
        if basis == 'VERIFIED_ACQUISITION_TIME':
            needed = [record[name]['frame_id'] for name in endpoints if record.get(name) is not None]
            need(timing_authority is not None and all(fid in times for fid in needed),
                 'verified time basis lacks bound source-frame clock evidence')
            if definite:
                locked = stamp(sessions[record['session_id']]['locked_at'])
                need(all(stamp(times[fid]) <= locked for fid in needed),
                     'definite endpoint review lock predates its verified acquisition')
            native_times = {name: times[record[name]['frame_id']] if record.get(name) else None
                            for name in endpoints}
        row = deepcopy(record)
        row.update(source_id=group['source_id'], source_sha256=group['source_sha256'],
            grouping=deepcopy(grouping[group['source_id']]), event_observed=event,
            frame_order_bounds=dict(last_live=lower, first_dead=upper),
            event_interval=None if event is not True else dict(lower=lower, upper=upper,
                lower_open=True, upper_closed=True, exact_event_time=False),
            verified_acquisition_bounds=native_times,
            identity_evidence_status=group['status'])
        output.append(row)
    any_review = any(r['review_status'] != 'UNREVIEWED' and
                     qualified.get(r.get('session_id')) is True for r in output)
    return dict(schema='tmem.normalized_fate_records.v1',
        status='SUPPLIED_FATE_RECORDS_FORMAT_CHECKED' if any_review else 'UNEVALUATED',
        scope_content_sha256=digest(scope), records=output, record_count=len(output),
        input_annotations=deepcopy(annotations), timing_authority=deepcopy(timing_authority),
        labels_created=False, identities_inferred=False, new_accepted_identities=0,
        credential_verification='DECLARED_ONLY_NOT_SOFTWARE_VERIFIED',
        biological_fate_validation='NOT_PERFORMED_BY_SOFTWARE', accuracy=None,
        survival_or_association_analysis_performed=False, analysis_ready=False,
        analysis_limit='No statistical model; independent outcomes, design and replication need separate validation')


def read_bytes_pin(pin):
    pins([pin]); path = Path(pin['path'])
    need(path.stat().st_size <= 8*1024**2, 'only bounded metadata receipts accepted')
    data = path.read_bytes()
    need(len(data) <= 8*1024**2 and hashlib.sha256(data).hexdigest() == pin['sha256'], 'changed input bytes')
    return data


def read_pin(pin):
    data = read_bytes_pin(pin)
    def unique(items):
        result = {}
        for key, value in items:
            need(key not in result, 'duplicate JSON key'); result[key] = value
        return result
    return json.loads(data, object_pairs_hook=unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
