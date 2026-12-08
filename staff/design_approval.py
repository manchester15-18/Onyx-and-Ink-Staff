"""Design approval + quality-reference system (Oct 27, 2026).

Purpose: keep track of which designs are approved, verified, and high-quality,
and mark the best ones as REFERENCES — the standard future designs are judged
against for quality/standard control.

Statuses (one design, one current status):
- pending: generated, not yet reviewed.
- verified: vision PASS + checklist PASS + critique pass (agent/human eye).
  Eligible for approval, but NOT yet a reference standard on its own.
- approved: verified + a named approver signed off. The approver is recorded.
  Self-approval (an agent approving its own design) is recorded as such and
  is weaker QC than an independent approver — James's sign-off is the true
  production standard, and he can revoke any approval.
- reference: approved + marked as the standard for its product. Only
  references are used for comparison and for prompt notation.
- rejected: failed QC — wrong product, AI text, off-brand, or otherwise
  unpublishable. Rejected designs are never references and never used as
  generation examples.
- revoked: previously approved/reference, later withdrawn. The record stays
  (audit trail), the design stops being a reference.

What is stored per design (work/design-approvals.json):
- id: first 12 chars of the file's SHA-256 (stable, detects file replacement).
- image_path (relative to project root when possible), product, agent (generator),
  approver, approved_at_utc, status, reference (bool), verified_by (list:
  e.g. vision, checklist, human_eye, critique), vision_verdict, critique_verdict,
  text_found, dimensions, file_hash, notation, notes, tags.
- notation: the quality note that makes this a standard, e.g.
  "Standard for keychain: round, black face with gold trim, diamond accent at
  top, metal ring, blank face for personalization, no text, black/gold luxe."
  Reference notation is returned by reference_notation(product) and appended
  to learned generation prompts, so future generations are steered toward the
  standard, not just away from past failures.

Comparison: compare_to_reference() (in staff/vision_inspect.py, or via the
CrewAI compare tool) shows the vision model BOTH the reference image and the
candidate image and asks whether the candidate meets the reference standard,
with differences listed. That is the quality-control check, not a text match.

Storage: a single JSON file, written atomically (temp file + rename) to
avoid corruption if the dashboard and a CrewAI run write at the same time.
The file lives in work/ (git-ignored, like the learning state) — back it up
before any PC wipe.
"""
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

STATUSES = ("pending", "verified", "approved", "reference", "rejected", "revoked")

# Lessons that carry no instruction — if any are present, the QC gate fails
# for every design until they are cleaned out (Nov 6, 2026).
_JUNK_LESSONS = {"none", "n/a", "na"}


def _critiques_path(root):
    return Path(root) / "work" / "design-critiques.jsonl"


def _load_critiques(root):
    path = _critiques_path(root)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except Exception:
            continue
    return records


def latest_critique_for(root, image_path, file_hash=None, product=None):
    """Latest critique record for this exact file, or None.

    Matches by file hash when the record carries one (all critiques since
    Nov 6, 2026 do), otherwise by filename — which covers older records
    whose stored path used a different project root (e.g. /tmp/repo).
    A product, when given, must also match the critique's product.
    """
    src = Path(image_path)
    best = None
    for rec in _load_critiques(root):
        if not isinstance(rec, dict):
            continue
        rec_hash = rec.get("file_hash")
        rec_image = str(rec.get("image", ""))
        hash_match = bool(file_hash and rec_hash and str(rec_hash) == str(file_hash))
        name_match = bool(rec_image) and Path(rec_image).name == src.name
        if not (hash_match or name_match):
            continue
        if product and rec.get("product") and str(rec.get("product")).lower() != str(product).lower():
            continue
        best = rec
    return best


def qc_gate(root, image_path, product=None):
    """Concrete QC gate for one design file. Returns (passed, checks).

    A design passes ONLY if ALL of these hold — every check is
    deterministic and auditable, none of them is a prompt or a claim:
    1. File exists, is PNG/JPEG, at least 1024x1024.
    2. A critique record exists for this exact file (by hash, else filename).
    3. The latest critique verdict is "pass".
    4. No AI text was found in that critique (text_found is False).
    5. The critique was not a forced fail (qc_forced_verdict is False).
    6. The lessons store contains no junk ("NONE"/"N/A") lessons.
    7. This file hash has not already been rejected or revoked.
    """
    from PIL import Image
    checks = []
    src = Path(image_path)
    if not src.is_absolute():
        src = Path(root) / src
    if not src.exists():
        checks.append(("FAIL", "File exists", f"File not found: {src}"))
        return False, checks
    checks.append(("PASS", "File exists", str(src)))
    if src.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        checks.append(("FAIL", "Format is PNG/JPEG", f"Got {src.suffix}."))
        return False, checks
    checks.append(("PASS", "Format is PNG/JPEG", src.suffix))
    file_hash = hashlib.sha256(src.read_bytes()).hexdigest()
    try:
        with Image.open(src) as im:
            checks.append(("PASS" if im.width >= 1024 and im.height >= 1024 else "FAIL",
                           "Mockup resolution at least 1024px", f"{im.width}x{im.height}"))
    except Exception as exc:
        checks.append(("FAIL", "Image readable", str(exc)))
        return False, checks
    # Junk lessons fail the gate for every design until cleaned.
    try:
        lessons = json.loads((Path(root) / "work" / "design-lessons.json").read_text())
        junk = []
        for scope, items in lessons.items():
            values = items if isinstance(items, list) else [x for v in items.values() for x in v]
            junk.extend(x for x in values if str(x).strip().lower().strip(" .!") in _JUNK_LESSONS)
        if junk:
            checks.append(("FAIL", "No junk lessons", f"design-lessons.json contains junk lessons: {junk} — clean them before approving anything."))
        else:
            checks.append(("PASS", "No junk lessons", "design-lessons.json is clean."))
    except FileNotFoundError:
        checks.append(("PASS", "No junk lessons", "No lessons file yet."))
    except Exception as exc:
        checks.append(("FAIL", "Lessons file readable", str(exc)))
    # An already-rejected/revoked file hash cannot be approved again.
    for r in load_approvals(root)["records"]:
        if r.get("id") == file_hash[:12] and r.get("status") in ("rejected", "revoked"):
            checks.append(("FAIL", "Not previously rejected/revoked",
                           f"This file was {r.get('status')} before — generate a new file, do not re-approve this one."))
            break
    else:
        checks.append(("PASS", "Not previously rejected/revoked", "No prior rejection for this file."))
    rec = latest_critique_for(root, src, file_hash=file_hash, product=product)
    if rec is None:
        checks.append(("FAIL", "Critique record exists",
                       "No critique record for this file — critique it first (critique_design). Approval without a recorded critique is not allowed."))
        return False, checks
    checks.append(("PASS", "Critique record exists", f"Latest critique {rec.get('timestamp_utc', '')} by {rec.get('agent', '')}."))
    if rec.get("qc_forced_verdict"):
        checks.append(("FAIL", "Critique was not a forced fail",
                       f"Critique verdict was forced from '{rec.get('verdict_requested')}' to fail — AI text was found."))
    elif str(rec.get("verdict", "")).lower() != "pass":
        checks.append(("FAIL", "Latest critique verdict is pass",
                       f"Latest critique verdict is '{rec.get('verdict')}' — only a pass can be approved."))
    else:
        checks.append(("PASS", "Latest critique verdict is pass", "Critique verdict: pass."))
    if rec.get("text_found"):
        checks.append(("FAIL", "No AI text found", "Critique recorded AI text in the image — a design with AI text cannot be approved."))
    else:
        checks.append(("PASS", "No AI text found", "Critique text_found: False."))
    passed = all(status != "FAIL" for status, _, _ in checks)
    return passed, checks


def batch_qc(root, folder, product=None):
    """Run qc_gate over every image in a folder. Returns a list of results.

    Each result: {"image": str, "product": str|None, "passed": bool,
    "failures": [check names that failed]}. Use this before any project
    launch: one command, one concrete list, no manual image-by-image QC.
    """
    folder = Path(folder)
    if not folder.is_absolute():
        folder = Path(root) / folder
    results = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            continue
        passed, checks = qc_gate(root, path, product=product)
        results.append({
            "image": str(path),
            "product": product,
            "passed": passed,
            "failures": [name for status, name, _ in checks if status == "FAIL"],
        })
    return results


def approvals_path(root):
    return Path(root) / "work" / "design-approvals.json"


def load_approvals(root):
    path = approvals_path(root)
    if not path.exists():
        return {"records": []}
    try:
        data = json.loads(path.read_text())
        data.setdefault("records", [])
        return data
    except Exception:
        return {"records": []}


def _save_approvals(root, data):
    path = approvals_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=str(path.parent), delete=False, suffix=".tmp") as f:
        json.dump(data, f, indent=2)
        tmp = f.name
    Path(tmp).replace(path)


def _file_info(root, image_path):
    src = Path(image_path)
    if not src.is_absolute():
        src = Path(root) / src
    if not src.exists():
        raise FileNotFoundError(f"Design file not found: {src}")
    raw = src.read_bytes()
    file_hash = hashlib.sha256(raw).hexdigest()
    dimensions = None
    try:
        from PIL import Image
        with Image.open(src) as im:
            dimensions = f"{im.width}x{im.height}"
    except Exception:
        pass
    return src, file_hash, dimensions


def _relative(root, src):
    try:
        return str(src.relative_to(Path(root)))
    except Exception:
        return str(src)


def set_approval(root, image_path, product, status, approver="", agent="", verified_by=None,
                 vision_verdict=None, critique_verdict=None, text_found=False,
                 notation="", notes="", tags=None, reference=False):
    """Create or update an approval record. Returns the record.

    Setting status="reference" also requires the design to be approved-grade:
    the caller must have verified it first — this function records what the
    caller claims, it does not re-verify the image. Callers should only set
    reference=True after vision + checklist + critique pass, or human approval.
    Revoking: call with status="revoked" — the old record is kept, reference
    is cleared, and the design stops being a standard.

    Nov 6, 2026 QC GATE (concrete, code-enforced — not a prompt):
    setting status to "verified", "approved" or "reference" now REQUIRES
    qc_gate() to pass for that exact file, and self-approval is blocked.
    A design cannot be approved on a claim alone. "pending", "rejected"
    and "revoked" are not gated (you can always reject or revoke).
    """
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    # QC GATE (Nov 6, 2026): verified / approved / reference require a
    # passing gate for this exact file, and the approver cannot be the
    # agent who generated the design. Rejected / revoked / pending are
    # not gated — you can always reject, revoke, or leave a design pending.
    if status in ("verified", "approved", "reference"):
        if approver and agent and str(approver).strip().lower() == str(agent).strip().lower():
            raise ValueError(
                "Self-approval is not allowed: the approver cannot be the agent who generated the design. "
                "Get an independent approver (Donald, Jordan, or James).")
        if status == "reference" and not str(approver or "").strip():
            raise ValueError("A reference standard needs a named approver.")
        passed, checks = qc_gate(root, image_path, product=product)
        if not passed:
            failures = "; ".join(f"{name}: {detail}" for s, name, detail in checks if s == "FAIL")
            raise ValueError(f"QC gate failed for {image_path}: {failures}")
    src, file_hash, dimensions = _file_info(root, image_path)
    data = load_approvals(root)
    record_id = file_hash[:12]
    record = None
    for r in data["records"]:
        if r["id"] == record_id:
            record = r
            break
    if record is None:
        record = {"id": record_id, "history": []}
        data["records"].append(record)
    record["history"].append({
        "at_utc": datetime.now(timezone.utc).isoformat(),
        "from_status": record.get("status"),
        "to_status": status,
        "approver": approver,
        "notes": notes,
    })
    record.update({
        "image_path": _relative(root, src),
        "product": str(product),
        "agent": agent,
        "approver": approver,
        "approved_at_utc": datetime.now(timezone.utc).isoformat() if status in ("approved", "reference") else record.get("approved_at_utc"),
        "status": status,
        "reference": bool(reference) and status == "reference",
        "verified_by": verified_by or [],
        "vision_verdict": vision_verdict,
        "critique_verdict": critique_verdict,
        "text_found": bool(text_found),
        "dimensions": dimensions,
        "file_hash": file_hash,
        "notation": notation,
        "notes": notes,
        "tags": tags or [],
    })
    _save_approvals(root, data)
    return record


def approve_design(root, image_path, product, approver, agent="", verified_by=None,
                   vision_verdict=None, critique_verdict=None, text_found=False,
                   notation="", notes="", tags=None, as_reference=False):
    """Approve a design. as_reference=True marks it as a quality standard.

    Enforced by the QC gate (Nov 6, 2026): the design must pass qc_gate()
    for this exact file, and the approver cannot be the generating agent.
    Raises ValueError with the failing checks otherwise.
    """
    status = "reference" if as_reference else "approved"
    return set_approval(root, image_path, product, status, approver=approver, agent=agent,
                        verified_by=verified_by, vision_verdict=vision_verdict,
                        critique_verdict=critique_verdict, text_found=text_found,
                        notation=notation, notes=notes, tags=tags, reference=as_reference)


def reject_design(root, image_path, product, approver="", agent="", notes="", tags=None):
    """Mark a design rejected — never a reference, never a generation example."""
    return set_approval(root, image_path, product, "rejected", approver=approver, agent=agent,
                        notes=notes, tags=tags, reference=False)


def revoke_approval(root, image_path, approver="", notes=""):
    """Revoke a prior approval/reference. Record stays, reference stops."""
    data = load_approvals(root)
    src, file_hash, _ = _file_info(root, image_path)
    for r in data["records"]:
        if r["id"] == file_hash[:12]:
            return set_approval(root, image_path, r["product"], "revoked", approver=approver,
                                agent=r.get("agent", ""), notes=notes or "Approval revoked.", reference=False)
    raise ValueError("No approval record found for that image.")


def list_approvals(root, product=None, status=None, reference_only=False):
    records = load_approvals(root)["records"]
    out = []
    for r in records:
        if product and r.get("product", "").lower() != str(product).lower():
            continue
        if status and r.get("status") != status:
            continue
        if reference_only and not r.get("reference"):
            continue
        out.append(r)
    return out


def get_references(root, product=None):
    return list_approvals(root, product=product, reference_only=True)


def is_approved(root, image_path):
    try:
        _, file_hash, _ = _file_info(root, image_path)
    except Exception:
        return False
    for r in load_approvals(root)["records"]:
        if r["id"] == file_hash[:12] and r.get("status") in ("approved", "reference"):
            return True
    return False


def reference_notation(root, product):
    """Combined notation of all reference standards for a product, or ''."""
    refs = get_references(root, product)
    notations = [r["notation"] for r in refs if r.get("notation")]
    if not notations:
        return ""
    return " Quality reference standard(s) for " + str(product) + ": " + " | ".join(notations)


if __name__ == "__main__":
    # Concrete batch QC, one command: python -m staff.design_approval <folder> [product]
    # Prints PASS/FAIL per image and exits 1 if any design fails the gate.
    import sys
    if len(sys.argv) < 2:
        print("Usage: python -m staff.design_approval <folder> [product]")
        raise SystemExit(2)
    _root = Path.cwd()
    _results = batch_qc(_root, sys.argv[1], product=sys.argv[2] if len(sys.argv) > 2 else None)
    if not _results:
        print("No images found.")
        raise SystemExit(2)
    _failed = 0
    for _r in _results:
        if _r["passed"]:
            print(f"PASS {Path(_r['image']).name}")
        else:
            _failed += 1
            print(f"FAIL {Path(_r['image']).name}: {'; '.join(_r['failures'])}")
    print(f"{len(_results) - _failed}/{len(_results)} passed the QC gate.")
    raise SystemExit(1 if _failed else 0)
