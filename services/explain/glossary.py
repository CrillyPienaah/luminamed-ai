"""Plain-language glossary for terms that actually appear in a report.

This replaces a fixed eight-term chest-radiography glossary that was returned
with *every* explanation regardless of the study. A patient whose renal
ultrasound came back clear was handed definitions of pneumothorax, pleural
effusion and cardiomegaly -- none of which appeared in their report, none of
which relate to their kidney, and all of which name serious conditions. On a
page written for frightened people reading their own results, that is worse
than returning nothing.

Two rules, the same ones the procedure-code table follows:

1. A term is only ever returned if it occurs in the report text. Nothing is
   offered because it is "commonly relevant".
2. Definitions are fixed strings written once, not generated per request. A
   model paraphrasing a medical definition on each call is a fresh chance to
   get one subtly wrong, and the patient has no way to check it.

Matching is whole-word and case-insensitive. Entries are deliberately plain:
the reader is a patient, not a clinician.
"""
from __future__ import annotations

import re
from typing import Dict

# term -> plain-language definition.
#
# Keys are matched against the report text, so they are written as they appear
# in reports. Multi-word keys are matched as phrases.
GLOSSARY: Dict[str, str] = {
    # --- Chest ------------------------------------------------------------
    "consolidation": "An area where the lung is filled with fluid or infection instead of air.",
    "infiltrate": "An abnormal substance in the lung, often infection or inflammation.",
    "pneumothorax": "A collapsed lung: air has leaked into the space around the lung.",
    "pleural effusion": "A build-up of fluid around the lung.",
    "cardiomegaly": "An enlarged heart.",
    "atelectasis": "Part of the lung has collapsed or is not inflating properly.",
    "costophrenic angle": "The corner where the diaphragm meets the chest wall.",
    "cardiac silhouette": "The outline of the heart as it appears on the image.",
    "hilar": "Relating to the area where the airways and blood vessels enter each lung.",
    "interstitial": "Relating to the fine supporting tissue between the air sacs of the lung.",
    "nodule": "A small round spot. Most are harmless, but they are often rechecked over time.",
    "opacity": "An area that looks denser or whiter than expected on the image.",

    # --- Abdomen, kidneys, pelvis ----------------------------------------
    "hydronephrosis": "Swelling of a kidney because urine is not draining away properly.",
    "calculus": "A stone, such as a kidney stone.",
    "calculi": "Stones, such as kidney stones.",
    "nephrolithiasis": "Stones in the kidney.",
    "cholelithiasis": "Stones in the gallbladder.",
    "hepatomegaly": "An enlarged liver.",
    "splenomegaly": "An enlarged spleen.",
    "steatosis": "A build-up of fat, most often described in the liver.",
    "ascites": "A build-up of fluid in the abdomen.",
    "cortical": "Relating to the outer layer of an organ, such as the kidney.",
    "corticomedullary differentiation": "The normal contrast between the outer and inner parts of the kidney. Seeing it is a sign the kidney looks normal.",
    "diverticulum": "A small pouch that bulges out from the wall of the bowel.",
    "diverticulosis": "The presence of small pouches in the wall of the bowel. Very common with age.",

    # --- Head, spine, musculoskeletal ------------------------------------
    "infarct": "An area of tissue damaged because its blood supply was cut off.",
    "ischaemia": "Reduced blood supply to an area of tissue.",
    "ischemia": "Reduced blood supply to an area of tissue.",
    "haemorrhage": "Bleeding.",
    "hemorrhage": "Bleeding.",
    "oedema": "Swelling caused by extra fluid in the tissue.",
    "edema": "Swelling caused by extra fluid in the tissue.",
    "atrophy": "Shrinkage or thinning of tissue, often a normal part of ageing.",
    "degenerative": "Related to normal wear and tear over time.",
    "spondylosis": "Age-related wear and tear affecting the spine.",
    "stenosis": "A narrowing of a passage, such as a blood vessel or the spinal canal.",
    "herniation": "Tissue pushing out beyond where it normally sits.",
    "effusion": "A build-up of fluid in a space, such as a joint.",
    "fracture": "A break in a bone.",
    "lesion": "A general word for an area that looks different from the tissue around it. It does not by itself mean something harmful.",

    # --- Words that commonly worry people unnecessarily -------------------
    "unremarkable": "Normal. Nothing concerning was seen.",
    "no acute": "Nothing requiring urgent attention was found.",
    "contrast": "A dye given during the scan to make certain tissues show up more clearly.",
    "benign": "Not cancerous.",
    "incidental": "Something noticed by chance that was not what the scan was looking for.",
    "correlate clinically": "The radiologist is asking the treating doctor to compare this with the patient's symptoms and examination.",
}


def _pattern(term: str) -> re.Pattern:
    """Whole-word match, tolerant of extra spacing in multi-word terms."""
    parts = [re.escape(p) for p in term.split()]
    return re.compile(r"\b" + r"\s+".join(parts) + r"\w*\b", re.IGNORECASE)


_COMPILED = {term: _pattern(term) for term in GLOSSARY}


def terms_in(report_text: str) -> Dict[str, str]:
    """Glossary entries whose term occurs in ``report_text``.

    Returns an empty dict when none do -- which is the correct answer for a
    report written without jargon, and far better than handing the reader
    definitions of conditions they do not have.
    """
    if not report_text or not report_text.strip():
        return {}

    found = {
        term: definition
        for term, definition in GLOSSARY.items()
        if _COMPILED[term].search(report_text)
    }

    # "calculus"/"calculi" and the -ae/-ae spelling pairs can both hit; that is
    # harmless, they carry the same definition. Ordering is alphabetical so the
    # output does not depend on dict insertion order.
    return dict(sorted(found.items()))
