"""Verify saved native frame authority and bound review files from metadata."""

import csv
import hashlib
import json
from pathlib import Path

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as s:
        for part in iter(lambda:s.read(1024*1024),b''):h.update(part)
    return h.hexdigest()


def bounded(pin,maximum=64*1024**2):
    p=Path(pin['path'])
    if not p.is_absolute()or p.stat().st_size>maximum or sha(p)!=pin['sha256']:raise ValueError('Missing, oversized or changed input: '+str(p))
    return p.resolve(strict=True)


def rows(path):
    with Path(path).open(newline='')as f:return list(csv.DictReader(f))


def verify_authority(m):
    """Reconcile actual packet metadata with pinned original native receipts."""
    a=m['authority']
    for v in a.values():bounded(v)
    packet=json.loads(Path(a['packet_result']['path']).read_text());native=json.loads(Path(a['native_run_result']['path']).read_text())
    pp=Path(a['packet_result']['path']).resolve().parent
    proof=native.get('source_verification',{})
    if packet.get('status')!='COMPLETE_STATIC_BINDING_DIAGNOSTIC'or native.get('status')!='COMPLETED_NATIVE_UNVALIDATED'or proof.get('unchanged')is not True or proof.get('before_sha256')!=native['source_sha256']or proof.get('after_sha256')!=native['source_sha256']:raise ValueError('Completed source-preserving packet/native receipts required')
    for key in ['provenance','saved_mask_roster']:
        p=Path(a[key]['path']).resolve();rel=str(p.relative_to(pp))
        if packet['artifacts'].get(rel)!=a[key]['sha256']:raise ValueError('Packet result does not bind '+key)
    provenance={(r['case_id'],int(r['frame_index'])):r for r in rows(a['provenance']['path'])}
    roster=rows(a['saved_mask_roster']['path']);by_frame={f['frame_index']:f for f in native['frames']}
    for f in m['frames']:
        p=provenance[(f['case_id'],f['frame_index'])];n=by_frame[f['frame_index']]
        if n.get('processing_status')!='PROCESSED_NATIVE_UNVALIDATED'or n.get('acquisition_status')!='ACQUIRED'or native['source_sha256']!=f['source_sha256']or any(f[k]!=n[k]for k in ['frame_index','source_frame_uid','mask_array_sha256','raw488_typed_array_sha256','image_shape_yx']):raise ValueError('Reference scope differs from native frame authority')
        if p['source_sha256']!=f['source_sha256']or p['source_frame_uid']!=f['source_frame_uid']or p['mask_array_sha256']!=f['mask_array_sha256']or json.loads(p['native_selection'])!={'T':f['frame_index']}or p['registered_pixels'].lower()!='false'or int(p['registration_applications'])!=0:raise ValueError('Packet source/selector/transform differs')
        y0,y1,x0,x1=json.loads(p['native_bounds_y0_y1_x0_x1'])
        if f['roi_bounds_yxyx']!=[y0,x0,y1,x1]or f['crop_origin_yx']!=[y0,x0]or json.loads(p['native_to_crop_offset_yx'])!=[-y0,-x0]:raise ValueError('Native/crop origin or axis convention differs')
        for view in ['raw488','mask488']:
            image=Path(a['provenance']['path']).parent/'images'/(f['case_id']+'_T'+str(f['frame_index'])+'_'+view+'.png')
            relative=str(image.resolve().relative_to(pp))
            if sha(image)!=packet['artifacts'].get(relative):raise ValueError('Existing review image changed')
        expected=[r['observation_uid']for r in roster if r['case_id']==f['case_id']and int(r['frame_index'])==f['frame_index']]
        if len(expected)!=len(set(expected))or sorted(expected)!=sorted(f['observation_uids']):raise ValueError('Complete saved-mask ROI roster differs')
    return {'status':'VERIFIED_SOURCE_BOUND_METADATA','frames':len(m['frames']),'source_sha256':native['source_sha256'],'actual_pixel_replay':False,'anatomical_validity':'NOT_ESTABLISHED'}
