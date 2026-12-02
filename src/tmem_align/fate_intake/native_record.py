"""Canonical native record identifiers and quantitative columns."""

FIELDS = (
    'nuclear_area_px', 'perinuclear_area_px', 'background',
    'nuclear_raw_mean', 'nuclear_raw_sum', 'nuclear_corrected_mean', 'nuclear_corrected_sum',
    'perinuclear_raw_mean', 'perinuclear_raw_sum', 'perinuclear_corrected_mean', 'perinuclear_corrected_sum',
)


class NativeIntegrityError(ValueError):
    """Corrupted or inconsistent native bindings stop this source's scope."""

def _require(condition, message):
    if not condition:
        raise NativeIntegrityError(message)

def _hex(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)

def normalize_record(row):
    """Return the original flat native record; do not rename IDs or values."""
    _require(isinstance(row, dict) and 'native_record' not in row, 'Expected flat native index row')
    for key in ('observation_uid', 'source_frame_uid', 'source_sha256', 'mask_array_sha256', 'track_uid'):
        _require(isinstance(row.get(key), str) and bool(row[key]), 'Missing native ' + key)
    _require(_hex(row['source_sha256']) and _hex(row['mask_array_sha256']), 'Malformed native digest binding')
    _require(type(row.get('frame_index')) is int, 'Native frame index must retain integer type')
    label = row.get('detection_label')
    _require(type(label) is int and label > 0, 'Invalid native detection label')
    expected = row['source_frame_uid'] + ':M' + row['mask_array_sha256'] + ':L' + str(label)
    _require(row['observation_uid'] == expected, 'Observation UID/frame/mask/label binding differs')
    return row
