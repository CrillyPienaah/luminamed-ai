"""Tests for the DICOM rendering pipeline.

The central case is CT: soft-tissue structures differ by tens of Hounsfield
units inside a range that spans several thousand, so a plain min/max stretch
flattens exactly the contrast a radiologist needs.
"""
import io

import numpy as np
import pydicom
import pytest
from PIL import Image
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from services.dicom.dicom_utils import (
    WINDOW_PRESETS,
    DicomDecodeError,
    dicom_to_png,
    extract_dicom_metadata,
    normalise_modality,
)


def make_dicom(
    pixels: np.ndarray,
    *,
    modality: str = "CT",
    intercept: float = -1024.0,
    slope: float = 1.0,
    photometric: str = "MONOCHROME2",
    window: tuple | None = None,
    samples_per_pixel: int = 1,
    patient_name: str = "DOE^JANE",
) -> bytes:
    """Serialise an in-memory DICOM with known pixel semantics."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = CTImageStorage
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.ImplementationClassUID = generate_uid()

    ds = FileDataset("test.dcm", {}, file_meta=file_meta, preamble=b"\0" * 128)

    ds.PatientName = patient_name
    ds.PatientID = "MRN-000123"
    ds.StudyDate = "20260830"
    ds.StudyTime = "120000"
    ds.Modality = modality
    ds.BodyPartExamined = "CHEST"
    ds.StudyDescription = "CT CHEST"

    ds.SamplesPerPixel = samples_per_pixel
    ds.PhotometricInterpretation = photometric
    ds.PixelRepresentation = 0
    ds.BitsAllocated = 8 if pixels.dtype == np.uint8 else 16
    ds.BitsStored = ds.BitsAllocated
    ds.HighBit = ds.BitsStored - 1

    if samples_per_pixel > 1:
        ds.Rows, ds.Columns = pixels.shape[0], pixels.shape[1]
        ds.PlanarConfiguration = 0
    elif pixels.ndim == 3:
        ds.NumberOfFrames = pixels.shape[0]
        ds.Rows, ds.Columns = pixels.shape[1], pixels.shape[2]
    else:
        ds.Rows, ds.Columns = pixels.shape

    if modality == "CT":
        ds.RescaleIntercept = intercept
        ds.RescaleSlope = slope

    if window is not None:
        ds.WindowCenter = window[0]
        ds.WindowWidth = window[1]

    ds.PixelData = pixels.tobytes()

    buffer = io.BytesIO()
    ds.save_as(buffer)
    return buffer.getvalue()


def render(dicom_bytes: bytes, **kwargs) -> tuple[np.ndarray, dict]:
    png, metadata = dicom_to_png(dicom_bytes, **kwargs)
    return np.array(Image.open(io.BytesIO(png))), metadata


def ct_phantom() -> bytes:
    """A CT slice with air, two near-identical soft tissues, and metal.

    Stored values are HU + 1024, matching RescaleIntercept = -1024.
    """
    hu = np.zeros((40, 40), dtype=np.int32)
    hu[:, :10] = -1000   # air
    hu[:, 10:20] = 40    # soft tissue A
    hu[:, 20:30] = 60    # soft tissue B, 20 HU from A
    hu[:, 30:] = 3000    # metal implant
    return make_dicom((hu + 1024).astype(np.uint16))


# --- The core regression --------------------------------------------------

def test_windowing_preserves_soft_tissue_contrast_that_minmax_destroys():
    """20 HU of separation must survive rendering."""
    dicom_bytes = ct_phantom()

    rendered, metadata = render(dicom_bytes, window="soft_tissue")
    tissue_a = int(rendered[:, 10:20].mean())
    tissue_b = int(rendered[:, 20:30].mean())
    windowed_contrast = abs(tissue_b - tissue_a)

    # What the previous implementation did: stretch the full stored range.
    hu = np.array([-1000, 40, 60, 3000], dtype=np.float64)
    stretched = (hu - hu.min()) / (hu.max() - hu.min()) * 255
    minmax_contrast = abs(stretched[2] - stretched[1])

    assert metadata["window_applied"] == "soft_tissue"
    assert minmax_contrast < 2, "sanity: min/max really does flatten this"
    assert windowed_contrast >= 10
    assert windowed_contrast > minmax_contrast * 5


def test_window_clips_air_to_black_and_metal_to_white():
    rendered, _ = render(ct_phantom(), window="soft_tissue")
    assert rendered[:, :10].max() == 0      # air, far below the window
    assert rendered[:, 30:].min() == 255    # metal, far above it


def test_linear_window_matches_the_dicom_formula():
    """Spot-check against PS3.3 C.11.2.1.2.1 computed by hand."""
    rendered, _ = render(ct_phantom(), window=(50.0, 400.0))

    # centre 50, width 400 -> ((x - 49.5) / 399 + 0.5) * 255
    expected_a = round(((40 - 49.5) / 399 + 0.5) * 255)
    expected_b = round(((60 - 49.5) / 399 + 0.5) * 255)

    assert abs(int(rendered[:, 10:20].mean()) - expected_a) <= 1
    assert abs(int(rendered[:, 20:30].mean()) - expected_b) <= 1


# --- Rescale --------------------------------------------------------------

def test_rescale_intercept_is_applied():
    """Stored 24 with intercept -1024 is -1000 HU: air, not mid-grey."""
    stored = np.full((16, 16), 24, dtype=np.uint16)
    rendered, _ = render(make_dicom(stored), window="soft_tissue")
    assert rendered.max() == 0


def test_without_rescale_the_same_values_are_not_air():
    """Guards against the intercept being ignored."""
    stored = np.full((16, 16), 24, dtype=np.uint16)
    rendered, _ = render(
        make_dicom(stored, modality="CT", intercept=0.0), window=(24.0, 400.0)
    )
    assert rendered.max() > 0


# --- Window selection -----------------------------------------------------

def test_presets_produce_different_renderings():
    dicom_bytes = ct_phantom()
    lung, _ = render(dicom_bytes, window="lung")
    bone, _ = render(dicom_bytes, window="bone")
    assert not np.array_equal(lung, bone)


def test_window_from_file_is_used_when_no_override():
    dicom_bytes = make_dicom(
        (np.full((16, 16), 40, dtype=np.int32) + 1024).astype(np.uint16),
        window=(50.0, 400.0),
    )
    _, metadata = render(dicom_bytes)
    assert metadata["window_applied"] == "from_file"
    assert metadata["window_center"] == 50.0
    assert metadata["window_width"] == 400.0


def test_ct_without_window_tags_falls_back_to_a_ct_default():
    _, metadata = render(ct_phantom())
    assert metadata["window_applied"] == "soft_tissue_default"


def test_mr_without_window_tags_uses_percentile_stretch():
    """MR intensities are not standardised, so no fixed window applies."""
    pixels = np.linspace(0, 4000, 16 * 16).reshape(16, 16).astype(np.uint16)
    _, metadata = render(make_dicom(pixels, modality="MR"))
    assert metadata["window_applied"] == "auto"


def test_percentile_stretch_survives_a_saturated_outlier():
    pixels = np.full((32, 32), 1000, dtype=np.uint16)
    pixels[0, 0] = 60000  # one dead-bright pixel
    pixels[16:, :] = 1200
    rendered, _ = render(make_dicom(pixels, modality="MR"))
    # The two tissue regions stay distinguishable despite the outlier.
    assert abs(int(rendered[8, 8]) - int(rendered[24, 24])) > 20


def test_unknown_preset_is_rejected():
    with pytest.raises(ValueError, match="Unknown window preset"):
        render(ct_phantom(), window="not_a_window")


@pytest.mark.parametrize("preset", sorted(WINDOW_PRESETS))
def test_every_preset_renders(preset):
    rendered, metadata = render(ct_phantom(), window=preset)
    assert rendered.shape == (40, 40)
    assert metadata["window_applied"] == preset


# --- Photometric interpretation -------------------------------------------

def test_monochrome1_is_inverted():
    """MONOCHROME1 stores minimum as white; displaying it raw inverts the image."""
    hu = (np.full((16, 16), 40, dtype=np.int32) + 1024).astype(np.uint16)

    normal, _ = render(make_dicom(hu, photometric="MONOCHROME2"), window="soft_tissue")
    inverted, _ = render(make_dicom(hu, photometric="MONOCHROME1"), window="soft_tissue")

    assert int(normal[0, 0]) + int(inverted[0, 0]) == 255


# --- Multi-frame ----------------------------------------------------------

def test_multiframe_series_is_not_treated_as_rgb():
    """A (frames, rows, cols) CT series used to be read as a colour image."""
    frames = np.stack([
        np.full((32, 32), 1024 + i * 200, dtype=np.uint16) for i in range(5)
    ])
    rendered, metadata = render(make_dicom(frames), window="soft_tissue")

    assert rendered.ndim == 2
    assert rendered.shape == (32, 32)
    assert metadata["frames"] == 5


def test_multiframe_selects_the_middle_slice():
    frames = np.stack([
        np.full((16, 16), 1024 + hu, dtype=np.uint16)
        for hu in (-500, -200, 40, 300, 800)
    ])
    rendered, _ = render(make_dicom(frames), window=(40.0, 400.0))

    middle_only, _ = render(
        make_dicom(np.full((16, 16), 1024 + 40, dtype=np.uint16)), window=(40.0, 400.0)
    )
    assert int(rendered.mean()) == int(middle_only.mean())


def test_colour_ultrasound_passes_through_as_rgb():
    pixels = np.zeros((16, 16, 3), dtype=np.uint8)
    pixels[..., 0] = 200
    rendered, _ = render(
        make_dicom(pixels, modality="US", photometric="RGB", samples_per_pixel=3)
    )
    assert rendered.shape == (16, 16, 3)


# --- Failure handling -----------------------------------------------------

def test_undecodable_pixel_data_raises_instead_of_returning_grey():
    """A placeholder image would be described by the model as if it were real.

    This is the shape of the repo's own test_dicom.dcm fixture: a DICOM
    preamble with no transfer syntax and no pixel data.
    """
    stub = b"\x00" * 128 + b"DICM"

    with pytest.raises(DicomDecodeError):
        dicom_to_png(stub)


# --- Metadata and PHI -----------------------------------------------------

def test_phi_is_stripped_from_rendered_metadata():
    _, metadata = render(ct_phantom())
    for field in ("patient_name", "patient_id", "study_date", "study_time"):
        assert field not in metadata
    assert metadata["modality"] == "CT"
    assert metadata["body_part"] == "CHEST"


def test_phi_is_stripped_from_standalone_metadata_extraction():
    metadata = extract_dicom_metadata(ct_phantom())
    assert "patient_name" not in metadata
    assert metadata["image_width"] == 40
    assert metadata["image_height"] == 40


@pytest.mark.parametrize("code,expected", [
    ("CT", "ct"), ("MR", "mri"), ("CR", "xray"), ("DX", "xray"),
    ("US", "ultrasound"), ("MG", "mammography"), ("mr", "mri"),
    ("PT", "unknown"), ("", "unknown"), (None, "unknown"),
])
def test_dicom_modality_codes_map_to_internal_vocabulary(code, expected):
    assert normalise_modality(code) == expected
