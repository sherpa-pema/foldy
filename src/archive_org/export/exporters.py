"""Non-destructive XMP sidecar writer and DaVinci Resolve / NLE video highlights CSV exporter."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

from archive_org.db.connection import DatabaseManager


def _format_timecode(seconds: Optional[float]) -> str:
    """Format seconds as HH:MM:SS.ff for NLE/spreadsheet review."""
    if seconds is None:
        return "00:00:00.00"
    total = max(0.0, float(seconds))
    hrs = int(total // 3600)
    mins = int((total % 3600) // 60)
    secs = total % 60
    return f"{hrs:02d}:{mins:02d}:{secs:05.2f}"


def _build_xmp_packet(
    rating: int,
    description: str,
    subjects: List[str],
) -> str:
    """Build a standard UTF-8 RDF/XMP sidecar packet without touching source media."""
    clean_subjects = [escape(s.strip()) for s in subjects if s and s.strip() and s.strip().lower() not in ("none", "unknown")]
    subject_items = "\n".join(f"          <rdf:li>{s}</rdf:li>" for s in clean_subjects)
    desc_escaped = escape((description or "").strip())

    return f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
      xmlns:xmp="http://ns.adobe.com/xap/1.0/"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <xmp:Rating>{int(rating)}</xmp:Rating>
      <dc:description>
        <rdf:Alt>
          <rdf:li xml:lang="x-default">{desc_escaped}</rdf:li>
        </rdf:Alt>
      </dc:description>
      <dc:subject>
        <rdf:Bag>
{subject_items}
        </rdf:Bag>
      </dc:subject>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""


def export_xmp_sidecars(
    db_mgr: DatabaseManager,
    drive_id: int,
    only_tagged: bool = True,
) -> Dict[str, Any]:
    """
    Write standard .xmp sidecar files alongside each photo/RAW asset on drive_id.
    Never modifies or overwrites original media files.
    """
    written = 0
    skipped = 0
    errors: List[str] = []

    with db_mgr.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT label, mount_point_last FROM drives WHERE id = ?", (drive_id,))
        d_row = cur.fetchone()
        if not d_row:
            raise ValueError(f"Drive ID {drive_id} not found.")
        mount_last = d_row["mount_point_last"]
        if not mount_last:
            raise ValueError(f"Drive {d_row['label']} has no recorded mount point.")
        mount_path = Path(mount_last).resolve()

        sql = """
            SELECT
                a.id, a.rel_path, a.file_name, a.media_type,
                COALESCE(t.species_common, ht.species_common, dt.species_common, '') as species_common,
                COALESCE(t.category, ht.category, dt.category, '') as category,
                COALESCE(t.behavior, ht.behavior, dt.behavior, '') as behavior,
                COALESCE(t.lighting_mood, ht.lighting_mood, dt.lighting_mood, '') as lighting_mood,
                COALESCE(t.shot_framing, ht.shot_framing, dt.shot_framing, '') as shot_framing,
                COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score,
                COALESCE(t.visual_caption, ht.visual_caption, dt.visual_caption, '') as visual_caption
            FROM assets a
            LEFT JOIN omni_tags t ON a.id = t.asset_id
            LEFT JOIN bursts b ON a.burst_id = b.id
            LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
            LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
            WHERE a.drive_id = ?
              AND a.ingest_status = 'ingested'
              AND a.media_type IN ('raw_photo', 'photo')
        """
        if only_tagged:
            sql += " AND (t.asset_id IS NOT NULL OR ht.asset_id IS NOT NULL OR dt.asset_id IS NOT NULL)"
        sql += " ORDER BY a.id ASC"

        rows = cur.execute(sql, (drive_id,)).fetchall()

    for r in rows:
        clean_rel = str(r["rel_path"]).replace("\\", "/").lstrip("/")
        src_abs = (mount_path / clean_rel).resolve()
        if not src_abs.exists():
            skipped += 1
            continue

        xmp_path = src_abs.with_suffix(".xmp")
        subjects = [
            r["species_common"],
            r["category"],
            r["behavior"],
            r["lighting_mood"],
            r["shot_framing"],
        ]
        packet = _build_xmp_packet(
            rating=int(round(r["aesthetic_score"] or 0)),
            description=r["visual_caption"] or "",
            subjects=subjects,
        )
        try:
            xmp_path.write_text(packet, encoding="utf-8")
            written += 1
        except Exception as e:
            errors.append(f"{r['file_name']}: {e}")

    return {"written": written, "skipped": skipped, "errors": errors}


def build_video_highlights_csv(
    db_mgr: DatabaseManager,
    drive_label: Optional[str] = None,
    min_score: Optional[int] = None,
) -> str:
    """
    Generate UTF-8 CSV of video highlights (or reel-worthy videos) for NLE / spreadsheet review.
    """
    sql = """
        SELECT
            d.label as drive_label,
            a.file_name,
            a.rel_path,
            COALESCE(t.species_common, dt.species_common, '') as species_common,
            COALESCE(t.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score,
            COALESCE(t.reel_worthy, dt.reel_worthy, 0) as reel_worthy,
            COALESCE(t.visual_caption, dt.visual_caption, '') as visual_caption,
            vs.start_sec,
            vs.end_sec,
            vs.action_summary,
            vs.audio_note,
            vs.highlight_score
        FROM assets a
        JOIN drives d ON a.drive_id = d.id
        LEFT JOIN omni_tags t ON a.id = t.asset_id
        LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
        LEFT JOIN video_segments vs ON vs.asset_id = COALESCE(t.asset_id, a.is_duplicate_of_asset_id)
        WHERE a.ingest_status = 'ingested'
          AND a.media_type = 'video'
          AND (vs.id IS NOT NULL OR COALESCE(t.reel_worthy, dt.reel_worthy, 0) = 1)
    """
    params: List[Any] = []
    if drive_label:
        sql += " AND d.label = ?"
        params.append(drive_label)
    if min_score is not None:
        sql += " AND COALESCE(t.aesthetic_score, dt.aesthetic_score, 0) >= ?"
        params.append(int(min_score))

    sql += " ORDER BY COALESCE(t.aesthetic_score, dt.aesthetic_score, 0) DESC, a.id ASC, vs.start_sec ASC"

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Drive",
        "File Name",
        "File Path",
        "Species",
        "Aesthetic Score",
        "Reel Worthy",
        "Start Timecode",
        "End Timecode",
        "Start Sec",
        "End Sec",
        "Action Summary",
        "Audio Note",
        "Highlight Score",
        "Visual Caption",
    ])

    with db_mgr.get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    for r in rows:
        s_sec = r["start_sec"]
        e_sec = r["end_sec"]
        writer.writerow([
            r["drive_label"] or "",
            r["file_name"] or "",
            r["rel_path"] or "",
            r["species_common"] or "",
            r["aesthetic_score"] or 0,
            "Yes" if r["reel_worthy"] else "No",
            _format_timecode(s_sec),
            _format_timecode(e_sec),
            f"{s_sec:.2f}" if s_sec is not None else "",
            f"{e_sec:.2f}" if e_sec is not None else "",
            r["action_summary"] or "",
            r["audio_note"] or "",
            f"{r['highlight_score']:.1f}" if r["highlight_score"] is not None else "",
            r["visual_caption"] or "",
        ])

    return buf.getvalue()
