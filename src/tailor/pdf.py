"""PDF and DOCX resume generation and validation."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

try:
    from weasyprint import HTML, CSS
    _WEASYPRINT_AVAILABLE = True
    _WEASYPRINT_ERROR = ""
except Exception as _wp_exc:
    _WEASYPRINT_AVAILABLE = False
    _WEASYPRINT_ERROR = str(_wp_exc)
    HTML = None  # type: ignore[assignment,misc]
    CSS = None   # type: ignore[assignment,misc]


@dataclass
class PdfValidationResult:
    passed: bool
    details: list[str] = field(default_factory=list)


def render_pdf(
    claims_output: list[dict],
    profile_identity: dict,
    profile_skills: list[str],
    profile_education: list[dict],
    voice_summary: str,
    output_dir: Path,
    css_path: Path,
    template_path: Path,
) -> Path:
    """Render resume to PDF using WeasyPrint.

    Returns:
        Path to the generated resume.pdf file.

    Raises:
        RuntimeError: if WeasyPrint is not available.
    """
    if not _WEASYPRINT_AVAILABLE:
        raise RuntimeError(
            f"WeasyPrint is not available: {_WEASYPRINT_ERROR}. "
            "Install system dependencies: libcairo2, libpango-1.0-0, libgdk-pixbuf-2.0-0"
        )

    from jinja2 import Environment, FileSystemLoader

    template_dir = str(template_path.parent)
    template_name = template_path.name
    env = Environment(loader=FileSystemLoader(template_dir))
    template = env.get_template(template_name)
    rendered_html = template.render(
        identity=profile_identity,
        skills=profile_skills,
        claims_output=claims_output,
        education=profile_education,
        voice_summary=voice_summary,
    )

    pdf_path = output_dir / "resume.pdf"
    output_dir.mkdir(parents=True, exist_ok=True)

    html_obj = HTML(string=rendered_html, base_url=str(template_path.parent))
    css_obj = CSS(filename=str(css_path))
    html_obj.write_pdf(str(pdf_path), stylesheets=[css_obj])

    return pdf_path


def render_docx(
    claims_output: list[dict],
    profile_identity: dict,
    profile_skills: list[str],
    profile_education: list[dict],
    voice_summary: str,
    output_dir: Path,
) -> Path:
    """Render resume to DOCX using python-docx.

    Returns:
        Path to the generated resume.docx file.
    """
    import docx as _docx

    doc = _docx.Document()

    # Contact block
    contact_para = doc.add_paragraph()
    run_name = contact_para.add_run(profile_identity.get("name", ""))
    run_name.bold = True
    contact_parts = []
    if profile_identity.get("email"):
        contact_parts.append(profile_identity["email"])
    if profile_identity.get("phone"):
        contact_parts.append(profile_identity["phone"])
    if profile_identity.get("linkedin"):
        contact_parts.append(profile_identity["linkedin"])
    if contact_parts:
        contact_para.add_run(" | " + " | ".join(contact_parts))

    # Summary
    if voice_summary:
        doc.add_heading("Summary", level=1)
        doc.add_paragraph(voice_summary)

    # Skills
    doc.add_heading("Skills", level=1)
    doc.add_paragraph(", ".join(profile_skills))

    # Experience
    doc.add_heading("Experience", level=1)
    for claim in claims_output:
        role_line = f"{claim.get('role', '')} — {claim.get('company', '')} ({claim.get('dates', '')})"
        role_para = doc.add_paragraph()
        role_run = role_para.add_run(role_line)
        role_run.bold = True
        bullet = doc.add_paragraph(claim.get("rewritten_text", ""), style="List Bullet")

    # Education
    doc.add_heading("Education", level=1)
    for edu in profile_education:
        edu_parts = [edu.get("institution", ""), edu.get("degree", "")]
        if edu.get("dates"):
            edu_parts.append(edu["dates"])
        edu_line = " — ".join(p for p in edu_parts if p)
        doc.add_paragraph(edu_line)

    docx_path = output_dir / "resume.docx"
    output_dir.mkdir(parents=True, exist_ok=True)
    doc.save(str(docx_path))
    return docx_path


def validate_pdf(
    pdf_path: Path,
    claims_output: list[dict],
    profile_skills: list[str],
    profile_identity: dict,
) -> PdfValidationResult:
    """Validate PDF for ATS-readiness.

    Checks selectable text, skills round-trip, claim text, contact info, and section headers.
    """
    import pdfplumber

    details: list[str] = []

    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            extracted = pdf.pages[0].extract_text() if pdf.pages else None
    except Exception as exc:
        return PdfValidationResult(passed=False, details=[f"pdfplumber_error: {exc}"])

    # Check 1: selectable text
    if not extracted or not extracted.strip():
        details.append("no_selectable_text")
        return PdfValidationResult(passed=False, details=details)

    extracted_lower = extracted.lower()

    # Check 2: skills round-trip
    for skill in profile_skills:
        if skill.lower() not in extracted_lower:
            details.append(f"missing_skill: {skill}")

    # Check 3: claim verb+object round-trip (70% word coverage)
    _stop = frozenset({"the", "and", "for", "with", "at", "by", "in", "of", "a", "an", "to", "is", "are"})
    for claim in claims_output:
        rewritten = claim.get("rewritten_text", "")
        words = [w.lower() for w in rewritten.split() if len(w) > 3 and w.lower() not in _stop]
        if not words:
            continue
        found = sum(1 for w in words if w in extracted_lower)
        if found / len(words) < 0.70:
            details.append(f"claim_not_extracted: {claim.get('claim_id', '')}")

    # Check 4: phone round-trip
    phone = profile_identity.get("phone", "")
    if phone and phone not in extracted:
        details.append("phone_not_extracted")

    # Check 5: email round-trip
    email = profile_identity.get("email", "")
    if email and email.lower() not in extracted_lower:
        details.append("email_not_extracted")

    # Check 6: section headers
    for header in ("Summary", "Skills", "Experience", "Education"):
        if header not in extracted:
            details.append(f"missing_section: {header}")

    return PdfValidationResult(passed=len(details) == 0, details=details)


def write_preview_text(pdf_path: Path, output_dir: Path) -> Path:
    """Extract PDF text via pdfplumber and write to resume_extracted_preview.txt.

    Returns:
        Path to the preview text file.
    """
    import pdfplumber

    preview_path = output_dir / "resume_extracted_preview.txt"
    with pdfplumber.open(str(pdf_path)) as pdf:
        pages_text = []
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                pages_text.append(text)
    preview_path.write_text("\n\n".join(pages_text), encoding="utf-8")
    return preview_path
