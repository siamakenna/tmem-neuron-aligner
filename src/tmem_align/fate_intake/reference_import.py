"""Pure, standard-library import contracts for later source-bound review.

This module checks supplied annotations; it creates no biological labels and
does not credential reviewers. The caller must verify immutable file-byte pins
before calling normalize_reference. scope_content_sha256 is a canonical JSON
content digest, deliberately separate from those file-byte SHA256 values.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
import re

FRAME_BINDING_FIELDS=('frame_id','source_id','source_sha256','source_frame_uid','frame_index','raw488_typed_array_sha256','mask_array_sha256')
COLLECTIONS=('sessions','coverage','instances','mask_reviews','identity_reviews','identity_coverage','landmarks')
ROLES={'FIT','EVALUATION'}


class ReferenceImportError(ValueError):
    def __init__(self,code,location,message):
        self.errors=[dict(code=code,location=location,message=message)]
        super().__init__(code+' at '+location+': '+message)


def _need(condition,code,where,message):
    if not condition:raise ReferenceImportError(code,where,message)


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def frame_binding(frame):return {k:frame[k]for k in FRAME_BINDING_FIELDS}


def _assert_row_binding(row,frame,where):
    for key in FRAME_BINDING_FIELDS:
        if key in row:_need(type(row[key])is type(frame[key]) and row[key]==frame[key],'FRAME_BINDING',where,'Row contradicts its immutable frame authority: '+key)


def blank_annotations(manifest):
    return dict(schema='tmem.reference_annotations.v1',scope_content_sha256=digest(manifest),
                frame_bindings=[frame_binding(f)for f in manifest['frames']],**{k:[]for k in COLLECTIONS})


def _identifier(value,where):
    _need(isinstance(value,str) and bool(value.strip()) and len(value)<=256,'INVALID_ID',where,'Nonempty explicit identifier required')
    return value


def _sha(value,where):
    _need(isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None,'INVALID_SHA256',where,'Exact lowercase SHA256 required')


def _pin(value,where):
    _need(isinstance(value,dict) and set(value)=={'path','sha256'} and isinstance(value['path'],str) and value['path'].startswith('/'),
          'INVALID_AUTHORITY_PIN',where,'Absolute file-byte pin required')
    _sha(value['sha256'],where)


def _integer(value,where,minimum=0):
    _need(type(value)is int and value>=minimum,'INVALID_INTEGER',where,'Exact nonboolean integer required')


def _unique(values,where):
    _need(isinstance(values,list),'INVALID_ROSTER',where,'Explicit list required')
    for v in values:_identifier(v,where)
    _need(len(values)==len(set(values)),'DUPLICATE_ID',where,'Repeated identifier')


def _stamp(value,where):
    try:stamp=datetime.fromisoformat(value)
    except (TypeError,ValueError):raise ReferenceImportError('INVALID_SESSION_TIME',where,'ISO8601 timestamp with timezone required')
    _need(stamp.tzinfo is not None,'INVALID_SESSION_TIME',where,'Timezone required')
    return stamp


def _scope(manifest):
    _need(manifest.get('schema')=='tmem.reference_scope.v1','SCHEMA','manifest','Explicit reference scope required')
    _identifier(manifest.get('scope_id'),'manifest.scope_id')
    _need(manifest.get('selection_role')in {'DIAGNOSTIC','EVALUATION'},'SELECTION_ROLE','manifest','Declare diagnostic versus evaluation sampling')
    authority=manifest.get('authority',{})
    _need(isinstance(authority,dict) and {'packet_result','provenance','saved_mask_roster'}<=set(authority),'MISSING_AUTHORITY','manifest.authority','Packet, provenance and saved-mask roster pins required')
    for key,value in authority.items():_pin(value,'manifest.authority.'+key)
    _need(isinstance(manifest.get('frames'),list) and bool(manifest['frames']),'EMPTY_SCOPE','manifest.frames','Declared frame ROIs required')
    frames={}
    for f in manifest['frames']:
        fid=_identifier(f.get('frame_id'),'manifest.frames')
        _need(fid not in frames,'DUPLICATE_ID',fid,'Frame ROI identifier repeated')
        _identifier(f.get('source_id'),fid);_integer(f.get('frame_index'),fid)
        for key in ['source_sha256','raw488_typed_array_sha256','mask_array_sha256']:_sha(f.get(key),fid+'.'+key)
        _need(isinstance(f.get('source_frame_uid'),str) and re.fullmatch('F[0-9a-f]{64}',f['source_frame_uid'])is not None,'FRAME_UID',fid,'Exact native source-frame UID required')
        _need(f.get('axes')=='YX' and f.get('coordinate_frame')=='raw','COORDINATE_FRAME',fid,'Only original native YX geometry is accepted')
        _need(f.get('evaluation_role')in ROLES,'EVALUATION_ROLE',fid,'Explicit FIT or EVALUATION role required')
        shape=f.get('image_shape_yx');bounds=f.get('roi_bounds_yxyx');origin=f.get('crop_origin_yx')
        _need(isinstance(shape,list) and len(shape)==2,'GEOMETRY',fid,'Native image shape YX required')
        for n in shape:_integer(n,fid,1)
        _need(isinstance(bounds,list) and len(bounds)==4 and all(type(v)is int for v in bounds) and bounds[0]<bounds[2] and bounds[1]<bounds[3],
              'GEOMETRY',fid,'Half-open native ROI bounds [y0,x0,y1,x1] required')
        _need(0<=bounds[0]<bounds[2]<=shape[0] and 0<=bounds[1]<bounds[3]<=shape[1],'GEOMETRY',fid,'Reference ROI must be inside the native array; outside-array padding is not reviewed absence')
        _need(isinstance(origin,list) and origin==bounds[:2] and all(type(v)is int for v in origin),'CROP_ORIGIN',fid,'Crop origin must exactly equal native ROI upper-left')
        _unique(f.get('observation_uids'),fid+'.observation_uids')
        stem=f['source_frame_uid']+':M'+f['mask_array_sha256']+':L'
        for uid in f['observation_uids']:
            _need(uid.startswith(stem) and re.fullmatch('[1-9][0-9]*',uid[len(stem):])is not None,'NATIVE_UID',fid,'Native UID must bind this source frame, typed mask and positive label')
        frames[fid]=f
    pairs={}
    _need(isinstance(manifest.get('pairs'),list),'PAIR_SCOPE','manifest.pairs','Explicit pair list required, including empty')
    for p in manifest['pairs']:
        pid=_identifier(p.get('pair_id'),'manifest.pairs')
        _need(pid not in pairs,'DUPLICATE_ID',pid,'Pair repeated')
        a=frames.get(p.get('from_frame_id'));b=frames.get(p.get('to_frame_id'))
        _need(a is not None and b is not None and a['frame_index']<b['frame_index'],'PAIR_SCOPE',pid,'Forward declared frame pair required')
        _need(a['source_id']==b['source_id'] and a['source_sha256']==b['source_sha256'],'CROSS_SOURCE_PAIR',pid,'Identity/landmark pairs must remain within one exact source')
        _need(type(p.get('identity_review_allowed'))is bool,'PAIR_ADMISSION',pid,'Explicit temporal-review admission required')
        pairs[pid]=p
    return frames,pairs


def _point(values,frame,space,where,edge=False):
    _need(isinstance(values,list) and len(values)==2 and all(type(v)in (int,float) and math.isfinite(v)for v in values),'GEOMETRY',where,'Two finite nonboolean YX values required')
    offset=frame['crop_origin_yx']if space=='CROP_YX'else [0,0]
    result=[v+o for v,o in zip(values,offset)];h,w=frame['image_shape_yx'];y0,x0,y1,x1=frame['roi_bounds_yxyx']
    inside=(0<=result[0]<=h and 0<=result[1]<=w and y0<=result[0]<=y1 and x0<=result[1]<=x1)if edge else (0<=result[0]<h and 0<=result[1]<w and y0<=result[0]<y1 and x0<=result[1]<x1)
    _need(inside,'OUTSIDE_NATIVE_ARRAY_OR_ROI',where,'No annotation may claim an outside-array padding pixel')
    return result


def _coordinates(row,where):
    _need(row.get('axes')=='YX' and row.get('coordinate_space')in {'NATIVE_YX','CROP_YX'} and type(row.get('transform_applications'))is int and row['transform_applications']==0,
          'DOUBLE_OR_WRONG_TRANSFORM',where,'Untransformed native or crop YX coordinates only')
    _need(not any(k in row for k in ['native_centroid_yx','native_bbox_yxyx','normalization_applied']),'DOUBLE_OR_WRONG_TRANSFORM',where,'Already normalized coordinates cannot be imported again')


def normalize_reference(manifest,annotations):
    """Validate a pinned scope and supplied rows; return new immutable JSON data.

    Raises ReferenceImportError with structured .errors on invalid contracts.
    Empty forms and incomplete coverage are UNEVALUATED/partial, never PASS.
    """
    manifest=deepcopy(manifest);annotations=deepcopy(annotations);frames,pairs=_scope(manifest)
    _need(annotations.get('schema')=='tmem.reference_annotations.v1','SCHEMA','annotations','Explicit source-bound annotation schema required')
    _need(annotations.get('scope_content_sha256')==digest(manifest),'STALE_SCOPE','annotations','Canonical scope content digest differs')
    bindings=annotations.get('frame_bindings')
    _need(isinstance(bindings,list) and len(bindings)==len(frames),'FRAME_BINDING','annotations.frame_bindings','Reassert every exact source/frame/raw488/mask binding')
    for b in bindings:
        _need(isinstance(b,dict) and set(b)==set(FRAME_BINDING_FIELDS),'FRAME_BINDING','annotations.frame_bindings','Exact frame-binding fields required')
        _integer(b['frame_index'],'annotations.frame_bindings')
    supplied={b.get('frame_id'):b for b in bindings if isinstance(b,dict)}
    _need(len(supplied)==len(bindings) and supplied=={fid:frame_binding(f)for fid,f in frames.items()},'FRAME_BINDING','annotations.frame_bindings','Stale, duplicate, missing or contradictory frame authority')
    for name in COLLECTIONS:_need(isinstance(annotations.get(name),list),'ANNOTATION_COLLECTION',name,'Explicit annotation list required, including empty')
    sessions={};locks={};eligible={}
    for row in annotations['sessions']:
        sid=_identifier(row.get('session_id'),'sessions');_need(sid not in sessions,'DUPLICATE_ID',sid,'Session repeated')
        _identifier(row.get('reviewer_id'),sid)
        _need(row.get('reviewer_kind')in {'HUMAN','AI_TECHNICAL_AGENT'} and row.get('qualification_status')in {'DECLARED_QUALIFIED','NOT_CONFIRMED'},'REVIEWER_PROVENANCE',sid,'Reviewer kind and declared qualification required')
        _need(isinstance(row.get('qualification_record'),str) and (row['qualification_status']!='DECLARED_QUALIFIED' or bool(row['qualification_record'].strip())),'REVIEWER_PROVENANCE',sid,'Declared qualification needs a human-supplied record')
        _need(type(row.get('elapsed_minutes'))in (int,float) and math.isfinite(row['elapsed_minutes']) and row['elapsed_minutes']>=0,'SESSION_TIME',sid,'Actual nonnegative elapsed minutes required')
        _need(row.get('raw488_first')is True and row.get('algorithm_suggestions_hidden')is True,'REVIEW_ORDER',sid,'Raw488-first and initially hidden algorithm suggestions must be explicit')
        _need(isinstance(row.get('stage_locks'),dict),'REVIEW_ORDER',sid,'Stage lock timestamps required')
        times={name:_stamp(value,sid+'.'+name)for name,value in row['stage_locks'].items()}
        _need(not set(times)-{'RAW','MASK','IDENTITY','LANDMARKS'},'REVIEW_ORDER',sid,'Unknown review stage')
        if 'MASK'in times:_need('RAW'in times and times['RAW']<=times['MASK'],'REVIEW_ORDER',sid,'Raw annotations must lock before masks')
        if 'IDENTITY'in times:_need('MASK'in times and times['MASK']<=times['IDENTITY'],'REVIEW_ORDER',sid,'Masks must lock before temporal identity')
        sessions[sid]=row;locks[sid]=times;eligible[sid]=row['reviewer_kind']=='HUMAN' and row['qualification_status']=='DECLARED_QUALIFIED'
    def session(row,stage,where):
        sid=row.get('session_id');_need(sid in sessions and stage in locks[sid],'SESSION_STAGE',where,'Documented reviewer/session and locked stage required');return sid
    family_roles={};point_roles={}
    def family(name,source_sha,role,where):
        _identifier(name,where);value=(source_sha,role)
        _need(name not in family_roles or family_roles[name]==value,'FIT_EVAL_FAMILY_LEAKAGE',where,'One reference/landmark family cannot cross source or FIT/EVALUATION roles')
        family_roles[name]=value
    def point_role(f,point,role,where):
        key=(f['source_sha256'],f['source_frame_uid'],tuple(point))
        _need(key not in point_roles or point_roles[key]==role,'FIT_EVAL_POINT_LEAKAGE',where,'The same source-bound point cannot fit and evaluate a transform')
        point_roles[key]=role
    instances={};native_for_ref={};asserted_anchors={};normalized_instances=[]
    for row in annotations['instances']:
        rid=_identifier(row.get('reference_id'),'instances');_need(rid not in instances,'DUPLICATE_ID',rid,'Reference instance ID repeated')
        f=frames.get(row.get('frame_id'));_need(f is not None,'FRAME_SCOPE',rid,'Declared frame ROI required');session(row,'RAW',rid)
        _assert_row_binding(row,f,rid)
        _need(row.get('disposition')in {'NUCLEUS','NON_NUCLEAR','UNCERTAIN'},'INSTANCE_LABEL',rid,'Explicit raw488 instance disposition required')
        _coordinates(row,rid);space=row['coordinate_space'];center=_point(row.get('centroid_yx'),f,space,rid)
        bbox=None;polygon=None
        if row.get('bbox_yxyx')is not None:
            b=row['bbox_yxyx'];_need(isinstance(b,list) and len(b)==4,'GEOMETRY',rid,'BBox is [y0,x0,y1,x1]')
            lo=_point(b[:2],f,space,rid,edge=True);hi=_point(b[2:],f,space,rid,edge=True);bbox=lo+hi
            _need(lo[0]<=center[0]<hi[0] and lo[1]<=center[1]<hi[1],'GEOMETRY',rid,'Reference centroid must lie inside its positive-area bbox')
        if row.get('polygon_yx')is not None:
            p=row['polygon_yx'];_need(isinstance(p,list) and len(p)>=3,'GEOMETRY',rid,'At least three polygon vertices required')
            polygon=[_point(v,f,space,rid,edge=True)for v in p];_need(len({tuple(v)for v in polygon})>=3,'GEOMETRY',rid,'Distinct polygon vertices required')
        family(row.get('family_id'),f['source_sha256'],f['evaluation_role'],rid);point_role(f,center,f['evaluation_role'],rid)
        normalized=dict(row,**{k:f[k]for k in FRAME_BINDING_FIELDS if k!='frame_id'},native_centroid_yx=center,native_bbox_yxyx=bbox,native_polygon_yx=polygon,
                        evaluation_role=f['evaluation_role'],observation_uids=[],normalization_applied='CROP_ORIGIN_ADDED_ONCE'if space=='CROP_YX'else'NATIVE_UNCHANGED')
        instances[rid]=normalized;native_for_ref[rid]=set();normalized_instances.append(normalized)
        if 'observation_uids'in row:asserted_anchors[rid]=row['observation_uids']
    masks=[];mask_ids=set();used_native=set();positive_association_refs=set();uncertain_association_refs=set()
    for row in annotations['mask_reviews']:
        mid=_identifier(row.get('mask_review_id'),'mask_reviews');_need(mid not in mask_ids,'DUPLICATE_ID',mid,'Mask review repeated');mask_ids.add(mid)
        f=frames.get(row.get('frame_id'));_need(f is not None,'FRAME_SCOPE',mid,'Declared frame required');session(row,'MASK',mid)
        _assert_row_binding(row,f,mid)
        uids=row.get('observation_uids');refs=row.get('reference_ids');_unique(uids,mid);_unique(refs,mid)
        _need(all(uid in f['observation_uids']for uid in uids),'CROSS_SOURCE_OR_MASK_UID',mid,'Native observation UID is outside this exact frame/mask ROI')
        _need(all(r in instances and instances[r]['frame_id']==f['frame_id']for r in refs),'REFERENCE_SCOPE',mid,'Mask association references another frame/source')
        _need(all((f['frame_id'],u)not in used_native for u in uids),'DUPLICATE_MASK_ASSIGNMENT',mid,'Classify each saved mask once; use an explicit MERGED group for multiple references')
        label=row.get('label');valid={'ONE_TO_ONE':len(uids)==len(refs)==1,'FRAGMENT_GROUP':len(uids)>=2 and len(refs)==1,'MERGED':len(uids)==1 and len(refs)>=2,
            'NON_NUCLEAR':len(uids)>=1 and all(instances[r]['disposition']=='NON_NUCLEAR'for r in refs),'UNCERTAIN':len(uids)>=1}
        _need(label in valid and valid[label],'MASK_LABEL',mid,'Explicit association cardinality/label required')
        if label in {'ONE_TO_ONE','FRAGMENT_GROUP','MERGED'}:_need(all(instances[r]['disposition']=='NUCLEUS'for r in refs),'MASK_LABEL',mid,'Positive mask associations require raw-reviewed nuclear references')
        if label in {'ONE_TO_ONE','FRAGMENT_GROUP','MERGED'}:positive_association_refs.update(refs)
        elif label=='UNCERTAIN':uncertain_association_refs.update(refs)
        used_native.update((f['frame_id'],u)for u in uids)
        for r in refs:native_for_ref[r].update(uids)
        masks.append(dict(row,source_sha256=f['source_sha256'],source_frame_uid=f['source_frame_uid'],mask_array_sha256=f['mask_array_sha256']))
    for rid,value in instances.items():
        if rid in asserted_anchors:
            asserted=asserted_anchors[rid];_unique(asserted,rid)
            _need(set(asserted)==native_for_ref[rid],'REFERENCE_MASK_GRAPH',rid,'Instance native anchors contradict the separate mask review')
        value['observation_uids']=sorted(native_for_ref[rid]);value['missed_detection']=None
    coverage=[];covered=set();ready_frames=[]
    for row in annotations['coverage']:
        fid=row.get('frame_id');_need(fid in frames and fid not in covered,'COVERAGE_SCOPE',str(fid),'Unique declared frame coverage required');covered.add(fid);sid=session(row,'RAW',str(fid))
        for key in ['raw_scope_complete','missed_nuclei_checked','mask_scope_complete']:_need(type(row.get(key))is bool,'COVERAGE_COMPLETENESS',fid,'Explicit coverage booleans required')
        if row['mask_scope_complete']:
            session(row,'MASK',fid);_need(row['raw_scope_complete'] and row['missed_nuclei_checked'],'COVERAGE_COMPLETENESS',fid,'Complete mask scope requires complete raw/missed-nucleus review')
            _need({u for f,u in used_native if f==fid}==set(frames[fid]['observation_uids']),'INCOMPLETE_MASK_ROSTER',fid,'Every saved native mask must be classified; retain false positives and uncertainty')
        coverage.append(row)
        qualified_rows=all(eligible[v['session_id']]for v in normalized_instances+masks if v['frame_id']==fid)
        if frames[fid]['evaluation_role']=='EVALUATION' and eligible[sid] and qualified_rows and all(row[k]for k in ['raw_scope_complete','missed_nuclei_checked','mask_scope_complete']):ready_frames.append(fid)
    complete_mask_frames={c['frame_id']for c in coverage if all(c[k]for k in ['raw_scope_complete','missed_nuclei_checked','mask_scope_complete'])}
    for rid,value in instances.items():
        if value['disposition']!='NUCLEUS' or rid in uncertain_association_refs:continue
        if rid in positive_association_refs:value['missed_detection']=False
        elif value['frame_id']in complete_mask_frames:value['missed_detection']=True
    identity=[];review_ids=set();edge_keys=set();accounted={};none_keys=set();match_keys=set()
    for row in annotations['identity_reviews']:
        iid=_identifier(row.get('review_id'),'identity_reviews');_need(iid not in review_ids,'DUPLICATE_ID',iid,'Identity review repeated');review_ids.add(iid);session(row,'IDENTITY',iid)
        p=pairs.get(row.get('pair_id'));_need(p is not None and p['identity_review_allowed']is True,'IDENTITY_NOT_ADMITTED',iid,'Temporal review requires this exact admitted pair')
        a,b=row.get('from_reference_id'),row.get('to_reference_id');label=row.get('label')
        _need(label in {'MATCH','NONMATCH','INDETERMINATE','NONE'},'IDENTITY_LABEL',iid,'Explicit correspondence label required')
        _need((a is not None or b is not None) and (a is None or a in instances and instances[a]['frame_id']==p['from_frame_id']) and
              (b is None or b in instances and instances[b]['frame_id']==p['to_frame_id']),'REFERENCE_SCOPE',iid,'Identity endpoints must bind their exact source frames')
        _need((a is not None and b is not None)if label in {'MATCH','NONMATCH'}else ((a is None)!=(b is None))if label=='NONE'else True,'IDENTITY_LABEL',iid,'MATCH/NONMATCH need both endpoints; NONE needs one absent endpoint')
        if label=='MATCH':
            _need(instances[a]['disposition']==instances[b]['disposition']=='NUCLEUS','IDENTITY_LABEL',iid,'MATCH requires raw-reviewed nuclear instances')
            _need(instances[a]['evaluation_role']==instances[b]['evaluation_role'],'FIT_EVAL_FAMILY_LEAKAGE',iid,'An explicit matched family cannot cross FIT/EVALUATION roles')
        key=(p['pair_id'],a,b);_need(key not in edge_keys,'DUPLICATE_IDENTITY_ASSIGNMENT',iid,'Duplicate or contradictory endpoint review');edge_keys.add(key)
        if label=='MATCH':match_keys.update((p['pair_id'],v)for v in (a,b))
        if label=='NONE':none_keys.add((p['pair_id'],a or b))
        if label in {'MATCH','NONE','INDETERMINATE'}:accounted.setdefault(p['pair_id'],set()).update(v for v in (a,b)if v is not None)
        identity.append(row)
    _need(not (match_keys&none_keys),'CONTRADICTORY_IDENTITY','identity_reviews','A reference cannot have both a match and explicit no-counterpart label')
    identity_coverage=[];pair_coverage=set();ready_pairs=[]
    for row in annotations['identity_coverage']:
        pid=row.get('pair_id');_need(pid in pairs and pid not in pair_coverage,'COVERAGE_SCOPE',str(pid),'Unique declared pair coverage required');pair_coverage.add(pid);sid=session(row,'IDENTITY',str(pid))
        _need(type(row.get('scope_complete'))is bool,'COVERAGE_COMPLETENESS',pid,'Explicit temporal coverage required')
        if row['scope_complete']:
            p=pairs[pid];_need(p['identity_review_allowed']is True,'IDENTITY_NOT_ADMITTED',pid,'Pair is diagnostic-only')
            required={r for r,v in instances.items()if v['frame_id']in [p['from_frame_id'],p['to_frame_id']] and v['disposition']=='NUCLEUS'}
            _need(required<=accounted.get(pid,set()),'INCOMPLETE_IDENTITY_SCOPE',pid,'Cover both sides with explicit MATCH, NONE or INDETERMINATE; absence is not a negative')
            qualified_rows=all(eligible[v['session_id']]for v in identity if v['pair_id']==pid)
            if eligible[sid] and qualified_rows and p['from_frame_id']in ready_frames and p['to_frame_id']in ready_frames:ready_pairs.append(pid)
        identity_coverage.append(row)
    landmarks=[];landmark_ids=set()
    for row in annotations['landmarks']:
        lid=_identifier(row.get('landmark_id'),'landmarks');_need(lid not in landmark_ids,'DUPLICATE_ID',lid,'Landmark repeated');landmark_ids.add(lid);session(row,'LANDMARKS',lid)
        p=pairs.get(row.get('pair_id'));_need(p is not None,'PAIR_SCOPE',lid,'Declared source pair required');_need(row.get('role')in ROLES,'EVALUATION_ROLE',lid,'Explicit FIT or EVALUATION landmark role required')
        _need(row.get('decision')in {'MATCH','NONMATCH','INDETERMINATE'} and type(row.get('uncertainty'))is bool,'LANDMARK_DECISION',lid,'Explicit MATCH/NONMATCH/INDETERMINATE decision and boolean uncertainty required')
        reference_eligible=row['decision']=='MATCH' and row['uncertainty']is False
        if reference_eligible:_need(row.get('from_yx')is not None and row.get('to_yx')is not None,'LANDMARK_COORDINATES',lid,'An eligible correspondence requires both source-bound endpoints')
        _coordinates(row,lid);a=frames[p['from_frame_id']];b=frames[p['to_frame_id']]
        left=_point(row['from_yx'],a,row['coordinate_space'],lid)if row.get('from_yx')is not None else None
        right=_point(row['to_yx'],b,row['coordinate_space'],lid)if row.get('to_yx')is not None else None
        family(row.get('family_id'),a['source_sha256'],row['role'],lid)
        if left is not None:point_role(a,left,row['role'],lid)
        if right is not None:point_role(b,right,row['role'],lid)
        refs=row.get('reference_ids',[]);_unique(refs,lid)
        _need(all(r in instances and instances[r]['frame_id']in [a['frame_id'],b['frame_id']] and instances[r]['evaluation_role']==row['role']for r in refs),'FIT_EVAL_FAMILY_LEAKAGE',lid,'Referenced instances must share landmark role and source pair')
        reasons=(['DECISION_'+row['decision']]if row['decision']!='MATCH'else[])+(['UNCERTAIN']if row['uncertainty']else[])
        landmarks.append(dict(row,reference_native_yx=left,moving_native_yx=right,from_native_yx=left,to_native_yx=right,source_sha256=a['source_sha256'],
                              reference_eligible=reference_eligible,reference_ineligibility_reasons=reasons))
    has_labels=any(annotations[k]for k in ['instances','mask_reviews','identity_reviews','landmarks'])
    result=dict(schema='tmem.normalized_reference.v1',status='REFERENCE_IMPORTED_FORMAT_CHECKED'if has_labels else'UNEVALUATED',manifest=manifest,
        scope_content_sha256=digest(manifest),sessions=list(sessions.values()),coverage=coverage,instances=normalized_instances,mask_reviews=masks,
        identity_reviews=identity,identity_coverage=identity_coverage,landmarks=landmarks,evaluation_ready=bool(ready_frames),
        stage_readiness=dict(complete_evaluation_frame_ids=ready_frames,complete_identity_pair_ids=ready_pairs),
        evaluation_blockers=[]if ready_frames else['NO_COMPLETE_QUALIFIED_EVALUATION_ROI'],
        audit_errors=[],counts=dict(raw_instances=len(instances),mask_reviews=len(masks),identity_reviews=len(identity),landmarks=len(landmarks)),
        qualified_reference_credential_status='DECLARED_ONLY_NOT_SOFTWARE_VERIFIED',qualified_credentials_verified=False,
        accuracy='NOT_COMPUTED',production_decisions_changed=False,software_generated_labels=False,
        limitations=['No pixel-overlap accuracy from centroid/association labels alone','Diagnostic/exposed sampling is not a population estimate','Missing links and NONE are not death labels'])
    result['normalized_content_sha256']=digest(result)
    return result
