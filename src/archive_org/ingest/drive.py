"""Windows drive identification and drive registration in the archive database."""

from __future__ import annotations

import ctypes
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Optional, Tuple


def get_volume_serial_number(path: str | Path) -> Optional[str]:
    """
    Retrieve Windows Volume Serial Number for the drive containing path.
    Uses kernel32.GetVolumeInformationW.
    Returns formatted hex string (e.g., 'A1B2-C3D4') or None if unavailable.
    """
    if sys.platform != "win32":
        return None

    try:
        resolved = Path(path).resolve()
        # Get root path, e.g. 'C:\'
        drive_root = resolved.anchor
        if not drive_root:
            drive_prefix = os.path.splitdrive(str(resolved))[0]
            if drive_prefix:
                drive_root = drive_prefix + "\\"
            else:
                return None

        if not drive_root.endswith("\\"):
            drive_root += "\\"

        kernel32 = ctypes.windll.kernel32
        volume_name_buf = ctypes.create_unicode_buffer(261)
        file_system_name_buf = ctypes.create_unicode_buffer(261)
        serial_number = ctypes.c_ulong(0)
        max_component_length = ctypes.c_ulong(0)
        file_system_flags = ctypes.c_ulong(0)

        success = kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive_root),
            volume_name_buf,
            ctypes.sizeof(volume_name_buf),
            ctypes.byref(serial_number),
            ctypes.byref(max_component_length),
            ctypes.byref(file_system_flags),
            file_system_name_buf,
            ctypes.sizeof(file_system_name_buf),
        )

        if success:
            sn = serial_number.value
            high = (sn >> 16) & 0xFFFF
            low = sn & 0xFFFF
            return f"{high:04X}-{low:04X}"
        return None
    except Exception:
        return None


def register_or_get_drive(
    conn: sqlite3.Connection,
    root_path: str | Path,
    label: str,
    notes: Optional[str] = None,
) -> int:
    """
    Register a drive or retrieve existing drive ID.
    Matches primarily by label or volume_serial, and updates last_scanned_at and mount_point_last.
    """
    resolved_path = str(Path(root_path).resolve())
    volume_serial = get_volume_serial_number(resolved_path)
    now_utc = datetime.now(timezone.utc).isoformat()

    # 1. Try to find drive by label
    cur = conn.cursor()
    cur.execute(
        "SELECT id, volume_serial, mount_point_last FROM drives WHERE label = ?",
        (label,),
    )
    row = cur.fetchone()

    if row:
        drive_id = row["id"]
        # Update mount point, volume serial, and last_scanned_at
        cur.execute(
            """
            UPDATE drives
            SET mount_point_last = ?,
                volume_serial = COALESCE(?, volume_serial),
                notes = COALESCE(?, notes),
                last_scanned_at = ?
            WHERE id = ?
            """,
            (resolved_path, volume_serial, notes, now_utc, drive_id),
        )
        return drive_id

    # 2. If label didn't match, check if this is an existing physical drive root whose drive letter changed
    # (e.g. Removable drive root 'E:\' remounted as 'F:\').
    # Only match by volume_serial if resolved_path is a filesystem root (not a subfolder) to avoid
    # conflating different directories on the same partition into one drive record.
    is_drive_root = (
        Path(resolved_path).anchor == resolved_path
        or resolved_path.endswith(":\\")
        or resolved_path.endswith(":/")
    )
    if is_drive_root and volume_serial:
        cur.execute(
            """
            SELECT id, label, mount_point_last FROM drives
            WHERE volume_serial = ? AND (mount_point_last LIKE '%:\\' OR mount_point_last LIKE '%:/')
            ORDER BY id ASC LIMIT 1
            """,
            (volume_serial,),
        )
        row_serial = cur.fetchone()
        if row_serial:
            drive_id = row_serial["id"]
            cur.execute(
                """
                UPDATE drives
                SET mount_point_last = ?,
                    notes = COALESCE(?, notes),
                    last_scanned_at = ?
                WHERE id = ?
                """,
                (resolved_path, notes, now_utc, drive_id),
            )
            return drive_id

    # 3. Create new drive record
    cur.execute(
        """
        INSERT INTO drives (
            label, volume_serial, mount_point_last, notes, first_scanned_at, last_scanned_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (label, volume_serial, resolved_path, notes, now_utc, now_utc),
    )
    drive_id = cur.lastrowid
    if drive_id is None:
        raise RuntimeError("Failed to retrieve inserted drive ID")
    return drive_id
