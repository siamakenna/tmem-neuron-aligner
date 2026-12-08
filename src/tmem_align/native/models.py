"""Small shared records; all spatial coordinates use pixel (row, column) order."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class NuclearMaskBinding:
    """Array integrity/coordinates, not source admission or nuclear accuracy.

    Hashes include dtype and shape as well as C-order values. A caller's
    verified extraction receipt supplies original-file provenance separately.
    """
    image_array_sha256: str
    mask_array_sha256: str
    image_shape_yx: tuple[int, int]
    image_dtype: str
    mask_dtype: str
    identity_channel: str = field(default="488", init=False)
    axes: str = field(default="YX", init=False)
    coordinate_frame: str = field(default="raw", init=False)
    object_scope: str = field(default="nuclear_candidates_not_validated_whole_cells", init=False)
    accepted_biological_identities: int = field(default=0, init=False)


@dataclass(frozen=True)
class Detection:
    label: int
    centroid_yx: tuple[float, float]
    area_px: int
    bbox_yxyx: tuple[float, float, float, float]
    flags: tuple[str, ...] = ()
    coordinate_frame: str = "raw"
