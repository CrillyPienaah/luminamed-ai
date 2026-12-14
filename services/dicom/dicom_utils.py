"""DICOM utilities for processing medical images.

Rendering follows the DICOM display pipeline: modality LUT (rescale to real
units such as Hounsfield) then a VOI transform (windowing). A plain min/max
stretch, which is what this module used to do, compresses the whole stored
range into 8 bits and leaves CT and MR studies washed out and unreadable --
soft-tissue contrast in a CT occupies a few hundred of roughly four thousand
Hounsfield units, so it disappears almost entirely.
"""
import io
from typing import Optional, Tuple, Union

import numpy as np
import pydicom
import pydicom.multival  # imported explicitly; not re-exported by pydicom/__init__
from PIL import Image

from apps.api.app.config import get_settings

# pydicom moved these in 3.0; the pinned version is 2.4.4, so support both.
try:  # pydicom >= 3.0
    from pydicom.pixels import apply_modality_lut, apply_voi_lut
except ImportError:  # pydicom < 3.0
    from pydicom.pixel_data_handlers.util import apply_modality_lut, apply_voi_lut


settings = get_settings()

# Direct identifiers read from DICOM headers. These are withheld from anything
# that leaves the process unless settings.strip_phi is explicitly disabled.
_PHI_FIELDS = ("patient_id", "patient_name", "study_date", "study_time")

# Standard display windows as (centre, width). For CT these are in Hounsfield
# units. A chest CT genuinely needs more than one: a lung window and a
# mediastinal window show different pathology on identical pixel data.
WINDOW_PRESETS: dict[str, Tuple[float, float]] = {
    "lung": (-600.0, 1500.0),
    "mediastinum": (50.0, 400.0),
    "soft_tissue": (50.0, 400.0),
    "abdomen": (60.0, 400.0),
    "liver": (60.0, 150.0),
    "bone": (400.0, 1800.0),
    "brain": (40.0, 80.0),
    "angio": (300.0, 600.0),
}

# Used when a study carries no VOI information of its own. MR and ultrasound
# intensities are not standardised across scanners, so no fixed window is
# meaningful for them and they fall through to a percentile stretch.
_MODALITY_DEFAULT_WINDOW: dict[str, Optional[str]] = {
    "CT": "soft_tissue",
    "CR": None,
    "DX": None,
    "MR": None,
    "US": None,
}

WindowSpec = Union[str, Tuple[float, float], None]

# DICOM modality codes (PS3.3 C.7.3.1.1.1) mapped to this system's vocabulary.
# Without this a DICOM "MR" was passed through as the literal string "mr",
# which is not a value packages.types.Modality knows.
_DICOM_MODALITY_MAP = {
    "CT": "ct",
    "MR": "mri",
    "CR": "xray",   # computed radiography
    "DX": "xray",   # digital radiography
    "RF": "xray",   # fluoroscopy
    "XA": "xray",   # angiography
    "US": "ultrasound",
    "MG": "mammography",
}


def normalise_modality(dicom_modality: Optional[str]) -> str:
    """Map a DICOM modality code to this system's vocabulary."""
    if not dicom_modality:
        return "unknown"
    return _DICOM_MODALITY_MAP.get(str(dicom_modality).strip().upper(), "unknown")


def validate_window_name(window: Optional[str]) -> None:
    """Reject an unknown window preset.

    Callable before the file is read so a bad request parameter is reported as
    such, rather than being masked by a later decode failure.

    Raises:
        ValueError: if the name is not a known preset.
    """
    if not window:
        return
    key = window.strip().lower()
    if key not in WINDOW_PRESETS and key != "auto":
        raise ValueError(
            f"Unknown window preset: {window}. "
            f"Expected one of: {', '.join(sorted(WINDOW_PRESETS))}, auto"
        )


class DicomDecodeError(ValueError):
    """Raised when pixel data cannot be decoded.

    This is deliberately fatal. The previous behaviour substituted a flat grey
    square, which the model would then dutifully describe as if it were the
    patient's scan.
    """


def _first(value):
    """DICOM values may be multi-valued; take the first."""
    if isinstance(value, (list, tuple, pydicom.multival.MultiValue)):
        return value[0] if len(value) else None
    return value


def _select_frame(dcm, arr: np.ndarray) -> Tuple[np.ndarray, int]:
    """Reduce a multi-frame array to a single frame.

    A CT or MR series arrives as (frames, rows, cols). This used to be treated
    as an RGB image, which produced nonsense. The middle slice is the most
    representative single frame.
    """
    samples = int(getattr(dcm, "SamplesPerPixel", 1) or 1)

    if samples > 1:
        # Colour data: (rows, cols, samples) or (frames, rows, cols, samples)
        if arr.ndim == 4:
            return arr[arr.shape[0] // 2], int(arr.shape[0])
        return arr, 1

    if arr.ndim == 3:
        return arr[arr.shape[0] // 2], int(arr.shape[0])
    return arr, 1


def _resolve_window(dcm, window: WindowSpec) -> Tuple[Optional[float], Optional[float], str]:
    """Work out the (centre, width) to display with.

    Order of preference: an explicit request, then the window recorded in the
    file, then a modality default. Returns (None, None, "auto") when nothing
    applies and a percentile stretch should be used instead.
    """
    if isinstance(window, (tuple, list)) and len(window) == 2:
        return float(window[0]), float(window[1]), "explicit"

    if isinstance(window, str):
        key = window.strip().lower()
        if key in WINDOW_PRESETS:
            centre, width = WINDOW_PRESETS[key]
            return centre, width, key
        if key in ("auto", ""):
            return None, None, "auto"
        raise ValueError(
            f"Unknown window preset: {window}. "
            f"Expected one of: {', '.join(sorted(WINDOW_PRESETS))}, auto"
        )

    centre = _first(getattr(dcm, "WindowCenter", None))
    width = _first(getattr(dcm, "WindowWidth", None))
    if centre is not None and width is not None:
        try:
            centre, width = float(centre), float(width)
            if width > 0:
                return centre, width, "from_file"
        except (TypeError, ValueError):
            pass

    modality = str(getattr(dcm, "Modality", "") or "").upper()
    preset = _MODALITY_DEFAULT_WINDOW.get(modality)
    if preset:
        centre, width = WINDOW_PRESETS[preset]
        return centre, width, f"{preset}_default"

    return None, None, "auto"


def _apply_linear_window(arr: np.ndarray, centre: float, width: float) -> np.ndarray:
    """DICOM LINEAR VOI transform (PS3.3 C.11.2.1.2.1), scaled to 0-255."""
    width = max(float(width), 1.0)
    lower = centre - 0.5 - (width - 1.0) / 2.0
    upper = centre - 0.5 + (width - 1.0) / 2.0

    out = np.empty(arr.shape, dtype=np.float64)
    out[arr <= lower] = 0.0
    out[arr > upper] = 255.0

    middle = (arr > lower) & (arr <= upper)
    out[middle] = (
        ((arr[middle] - (centre - 0.5)) / (width - 1.0)) + 0.5
    ) * 255.0

    return np.clip(out, 0.0, 255.0)


def _percentile_stretch(arr: np.ndarray) -> np.ndarray:
    """Contrast stretch between the 1st and 99th percentile.

    Used when no window is available. Percentiles rather than min/max so a few
    saturated pixels -- metal implants, burnt-in markers, dead detector
    elements -- cannot flatten the rest of the image.
    """
    lo, hi = np.percentile(arr, (1.0, 99.0))
    if hi <= lo:
        lo, hi = float(arr.min()), float(arr.max())
    if hi <= lo:
        return np.zeros(arr.shape, dtype=np.float64)
    return np.clip((arr - lo) / (hi - lo), 0.0, 1.0) * 255.0


def _render_to_uint8(dcm, arr: np.ndarray, window: WindowSpec) -> Tuple[np.ndarray, dict]:
    """Run the display pipeline and return 8-bit pixels plus what was applied."""
    samples = int(getattr(dcm, "SamplesPerPixel", 1) or 1)

    # Colour data is already display-ready.
    if samples > 1:
        if arr.dtype != np.uint8:
            arr = np.rint(_percentile_stretch(arr.astype(np.float64))).astype(np.uint8)
        return arr, {"window_applied": "none_colour", "window_center": None, "window_width": None}

    # 1. Modality LUT: stored values -> real units (Hounsfield for CT).
    try:
        arr = apply_modality_lut(arr, dcm)
    except Exception:
        slope = float(getattr(dcm, "RescaleSlope", 1) or 1)
        intercept = float(getattr(dcm, "RescaleIntercept", 0) or 0)
        arr = arr.astype(np.float64) * slope + intercept

    arr = np.asarray(arr, dtype=np.float64)

    # 2. VOI transform.
    centre, width, source = _resolve_window(dcm, window)

    if source == "auto" and "VOILUTSequence" in dcm:
        # A non-linear lookup table supplied by the scanner.
        try:
            arr = np.asarray(apply_voi_lut(arr, dcm), dtype=np.float64)
            out = _percentile_stretch(arr)
            source = "voi_lut_sequence"
        except Exception:
            out = _percentile_stretch(arr)
    elif centre is not None and width is not None:
        out = _apply_linear_window(arr, centre, width)
    else:
        out = _percentile_stretch(arr)

    # 3. MONOCHROME1 stores minimum as white, so it displays inverted.
    photometric = str(getattr(dcm, "PhotometricInterpretation", "") or "").upper()
    if photometric == "MONOCHROME1":
        out = 255.0 - out

    # Round rather than truncate: casting straight to uint8 discards the
    # fraction, darkening every pixel by up to one level.
    return np.rint(out).astype(np.uint8), {
        "window_applied": source,
        "window_center": centre,
        "window_width": width,
    }


def _apply_phi_policy(metadata: dict) -> dict:
    """Remove direct patient identifiers from extracted DICOM metadata.

    DICOM headers routinely carry the patient's name, medical record number and
    dates of service. These were previously returned verbatim in the API
    response.
    """
    if not settings.strip_phi:
        return metadata
    return {k: v for k, v in metadata.items() if k not in _PHI_FIELDS}


def _build_metadata(dcm, width: int, height: int, frames: int = 1) -> dict:
    """Collect study metadata, subject to the PHI policy."""
    return _apply_phi_policy({
        "patient_id": str(getattr(dcm, "PatientID", "Unknown")),
        "patient_name": str(getattr(dcm, "PatientName", "Unknown")),
        "study_date": str(getattr(dcm, "StudyDate", "Unknown")),
        "study_time": str(getattr(dcm, "StudyTime", "Unknown")),
        "modality": str(getattr(dcm, "Modality", "Unknown")),
        "body_part": str(getattr(dcm, "BodyPartExamined", "Unknown")),
        "study_description": str(getattr(dcm, "StudyDescription", "")),
        "photometric_interpretation": str(
            getattr(dcm, "PhotometricInterpretation", "Unknown")
        ),
        "frames": frames,
        "image_width": width,
        "image_height": height,
    })


def dicom_to_png(
    dicom_bytes: bytes,
    window: WindowSpec = None,
) -> Tuple[bytes, dict]:
    """Render a DICOM study to PNG and return it with its metadata.

    Args:
        dicom_bytes: the raw DICOM file.
        window: a preset name from WINDOW_PRESETS, an explicit (centre, width)
            pair, or None to use the window recorded in the file.

    Raises:
        DicomDecodeError: if the pixel data cannot be decoded.
    """
    dcm = pydicom.dcmread(io.BytesIO(dicom_bytes), force=True)

    try:
        raw = dcm.pixel_array
    except Exception as e:
        raise DicomDecodeError(f"Could not decode DICOM pixel data: {e}") from e

    frame, frames = _select_frame(dcm, raw)
    pixels, window_info = _render_to_uint8(dcm, frame, window)

    if pixels.ndim == 3 and pixels.shape[-1] >= 3:
        image = Image.fromarray(pixels[..., :3], mode="RGB")
    else:
        image = Image.fromarray(np.squeeze(pixels), mode="L")

    png_buffer = io.BytesIO()
    image.save(png_buffer, format="PNG")

    height, width = frame.shape[:2]
    metadata = _build_metadata(
        dcm,
        int(getattr(dcm, "Columns", width) or width),
        int(getattr(dcm, "Rows", height) or height),
        frames,
    )
    metadata.update(window_info)

    return png_buffer.getvalue(), metadata


def extract_dicom_metadata(dicom_bytes: bytes) -> dict:
    """Extract metadata from a DICOM file without rendering it."""
    dcm = pydicom.dcmread(io.BytesIO(dicom_bytes), force=True)

    frames = int(getattr(dcm, "NumberOfFrames", 1) or 1)
    width = int(getattr(dcm, "Columns", 0) or 0)
    height = int(getattr(dcm, "Rows", 0) or 0)

    if not width or not height:
        try:
            shape = dcm.pixel_array.shape
            height, width = shape[-2], shape[-1]
        except Exception:
            width, height = width or 512, height or 512

    return _build_metadata(dcm, width, height, frames)
