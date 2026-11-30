"""Typer & Rich CLI application for the Chungba Wildlife Archive Organizer."""

from __future__ import annotations

import base64
import io
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image
import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from archive_org import __version__
from archive_org.config import load_config
from archive_org.db.connection import DatabaseManager, get_db
from archive_org.ingest.drive import get_volume_serial_number
from archive_org.ingest.exif import find_exiftool_executable
from archive_org.ingest.pipeline import IngestAgent
from archive_org.vision.client import OmniClient
from archive_org.vision.pipeline import OmniVisionAgent, TaggingProgress, search_archive
from archive_org.vision.prep import PreparedFrame
from archive_org.vision.server import build_llama_server_cmd, check_server_health, discover_model_files

app = typer.Typer(
    name="archive-org",
    help="Chungba Wildlife Archive Organizer — Local AI-Assisted Media Archive Ingest & Vision Tagging",
    add_completion=False,
)
console = Console()


def format_bytes(size_bytes: int | float) -> str:
    """Format bytes into human-readable B, KB, MB, GB, TB string."""
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(size_bytes)
    for u in units:
        if val < 1024.0 or u == units[-1]:
            return f"{val:.2f} {u}"
        val /= 1024.0
    return f"{size_bytes} B"


# ---------------------------------------------------------
# Phase 1 CLI Commands
# ---------------------------------------------------------

@app.command("check-deps")
def check_deps() -> None:
    """Verify Python 3.13+, exiftool, ffmpeg, ffprobe, and SQLite FTS5 are operational."""
    table = Table(title="Dependency & Environment Check", header_style="bold cyan")
    table.add_column("Component", style="bold")
    table.add_column("Status")
    table.add_column("Version")
    table.add_column("Path / Details")

    all_passed = True

    # 1. Python Check
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 13):
        table.add_row("Python", "[green]PASS[/green]", py_ver, sys.executable)
    else:
        table.add_row("Python", "[yellow]WARN[/yellow]", py_ver, "Python 3.13+ recommended")

    # 2. ExifTool Check
    exiftool_bin = find_exiftool_executable()
    if exiftool_bin:
        try:
            res = subprocess.run([exiftool_bin, "-ver"], capture_output=True, text=True, timeout=5)
            ver = res.stdout.strip()
            table.add_row("ExifTool", "[green]PASS[/green]", ver, exiftool_bin)
        except Exception as e:
            all_passed = False
            table.add_row("ExifTool", "[red]FAIL[/red]", "Error", str(e))
    else:
        all_passed = False
        table.add_row("ExifTool", "[red]FAIL[/red]", "Not Found", "Install OliverBetz.ExifTool via winget")

    # 3. FFmpeg Check
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        try:
            res = subprocess.run([ffmpeg_bin, "-version"], capture_output=True, text=True, timeout=5)
            first_line = res.stdout.splitlines()[0] if res.stdout else "Available"
            ver = first_line.split()[2] if len(first_line.split()) >= 3 else "Available"
            table.add_row("FFmpeg", "[green]PASS[/green]", ver, ffmpeg_bin)
        except Exception as e:
            all_passed = False
            table.add_row("FFmpeg", "[red]FAIL[/red]", "Error", str(e))
    else:
        all_passed = False
        table.add_row("FFmpeg", "[red]FAIL[/red]", "Not Found", "Install Gyan.FFmpeg via winget")

    # 4. FFprobe Check
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            res = subprocess.run([ffprobe_bin, "-version"], capture_output=True, text=True, timeout=5)
            first_line = res.stdout.splitlines()[0] if res.stdout else "Available"
            ver = first_line.split()[2] if len(first_line.split()) >= 3 else "Available"
            table.add_row("FFprobe", "[green]PASS[/green]", ver, ffprobe_bin)
        except Exception as e:
            all_passed = False
            table.add_row("FFprobe", "[red]FAIL[/red]", "Error", str(e))
    else:
        all_passed = False
        table.add_row("FFprobe", "[red]FAIL[/red]", "Not Found", "FFprobe must be installed on PATH")

    # 5. SQLite FTS5 Check
    try:
        mem_conn = sqlite3.connect(":memory:")
        mem_conn.execute("CREATE VIRTUAL TABLE test_fts USING fts5(x);")
        mem_conn.close()
        table.add_row("SQLite FTS5", "[green]PASS[/green]", sqlite3.sqlite_version, "FTS5 enabled in standard library")
    except Exception as e:
        all_passed = False
        table.add_row("SQLite FTS5", "[red]FAIL[/red]", "Disabled", str(e))

    console.print(table)
    if not all_passed:
        console.print("\n[bold red]One or more dependency checks failed.[/bold red]")
        raise typer.Exit(code=1)
    else:
        console.print("\n[bold green]All dependencies operational![/bold green]")


@app.command("scan")
def scan(
    path: Path = typer.Argument(..., help="Path to drive or directory to scan"),
    drive_label: str = typer.Option(..., "--drive-label", "-l", help="Unique label for this drive (e.g. DRIVE_01)"),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", help="Limit number of files to ingest (testing)"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Run strictly read-only ingest of a drive with batch progress and error logging."""
    if not path.exists():
        console.print(f"[bold red]Error:[/bold red] Path does not exist: {path}")
        raise typer.Exit(code=1)

    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    agent = IngestAgent(db_mgr, config)

    console.print(
        Panel.fit(
            f"[bold green]Starting Strictly Read-Only Ingest[/bold green]\n"
            f"Drive Label: [cyan]{drive_label}[/cyan]\n"
            f"Scan Root:   [dim]{path.resolve()}[/dim]\n"
            f"Database:    [dim]{config.database.path}[/dim]",
            title="Chungba Wildlife Archive IngestAgent",
        )
    )

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("[cyan]{task.fields[filename]}[/cyan]"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Ingesting media...", total=None, filename="Initializing...")

        def update_progress(filename: str, total_scanned: int, newly_ingested: int) -> None:
            progress.update(
                task,
                description=f"Scanned {total_scanned} files ({newly_ingested} ingested)",
                filename=filename,
            )

        try:
            stats = agent.ingest_drive(
                scan_path=path,
                drive_label=drive_label,
                limit=limit,
                progress_callback=update_progress,
            )
        except Exception as e:
            console.print(f"\n[bold red]Ingest error:[/bold red] {e}")
            raise typer.Exit(code=1)

    # Ingest Summary Table
    summary = Table(title=f"Ingest Summary: {drive_label}", header_style="bold magenta")
    summary.add_column("Metric", style="bold")
    summary.add_column("Value", justify="right")

    summary.add_row("Total Files Scanned", str(stats.total_scanned))
    summary.add_row("Skipped (Already Ingested)", str(stats.already_ingested_skipped))
    summary.add_row("Newly Ingested", f"[green]{stats.newly_ingested}[/green]")
    summary.add_row("Ingest Errors (logged)", f"[red]{stats.errors}[/red]" if stats.errors else "0")
    summary.add_row("RAW Photos", str(stats.raw_count))
    summary.add_row("Standard Photos (JPG/PNG)", str(stats.photo_count))
    summary.add_row("Videos", str(stats.video_count))
    summary.add_row("Sidecar Files", str(stats.sidecar_count))
    summary.add_row("Exact Duplicates Skipped", f"[yellow]{stats.duplicates_detected}[/yellow]")
    summary.add_row("Bursts Detected", str(stats.bursts_detected))
    summary.add_row("Burst Heroes Elected", f"[bold green]{stats.heroes_elected}[/bold green]")
    summary.add_row("Total Media Scanned", format_bytes(stats.total_bytes))

    console.print(summary)


@app.command("stats")
def stats(
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Display per-drive breakdown and VLM reduction statistics."""
    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found. Run 'archive-org scan' first.[/yellow]")
        return

    db_mgr.init_db()

    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT 
                d.id, d.label, d.volume_serial, d.mount_point_last, d.last_scanned_at,
                COUNT(a.id) as total_files,
                SUM(CASE WHEN a.media_type = 'raw_photo' THEN 1 ELSE 0 END) as raw_cnt,
                SUM(CASE WHEN a.media_type = 'photo' THEN 1 ELSE 0 END) as photo_cnt,
                SUM(CASE WHEN a.media_type = 'video' THEN 1 ELSE 0 END) as vid_cnt,
                SUM(CASE WHEN a.media_type = 'video' AND a.has_audio = 1 THEN 1 ELSE 0 END) as vid_audio_cnt,
                SUM(CASE WHEN a.media_type = 'sidecar' THEN 1 ELSE 0 END) as sidecar_cnt,
                COALESCE(SUM(a.file_size), 0) as total_size,
                SUM(CASE WHEN a.is_duplicate_of_asset_id IS NOT NULL THEN 1 ELSE 0 END) as dup_cnt,
                SUM(CASE WHEN a.media_type IN ('raw_photo', 'photo') THEN 1 ELSE 0 END) as all_photos,
                SUM(CASE WHEN a.media_type IN ('raw_photo', 'photo') AND (a.omni_tag_status = 'pending' OR a.is_burst_hero = 1) THEN 1 ELSE 0 END) as hero_photos,
                SUM(CASE WHEN a.omni_tag_status = 'done' THEN 1 ELSE 0 END) as tagged_cnt
            FROM drives d
            LEFT JOIN assets a ON d.id = a.drive_id AND a.ingest_status = 'ingested'
            GROUP BY d.id
            ORDER BY d.label
            """
        )
        drives = cur.fetchall()

        if not drives:
            console.print("[yellow]No drives registered yet.[/yellow]")
            return

        table = Table(title="Archive Drive Statistics", header_style="bold cyan")
        table.add_column("Drive")
        table.add_column("Serial", style="dim")
        table.add_column("Total Files", justify="right")
        table.add_column("RAW", justify="right")
        table.add_column("Photos", justify="right")
        table.add_column("Videos (Audio)", justify="right")
        table.add_column("Sidecars", justify="right")
        table.add_column("Total Size", justify="right")
        table.add_column("Duplicates", justify="right")
        table.add_column("VLM Tagged", justify="right")
        table.add_column("VLM Photo Reduction", justify="right")

        for d in drives:
            all_photos = d["all_photos"] or 0
            hero_photos = d["hero_photos"] or 0
            if all_photos > 0:
                reduction_pct = ((all_photos - hero_photos) / all_photos) * 100
                vlm_reduction = f"{hero_photos}/{all_photos} ([green]-{reduction_pct:.1f}%[/green])"
            else:
                vlm_reduction = "N/A"

            video_str = f"{d['vid_cnt'] or 0} ({d['vid_audio_cnt'] or 0})"

            table.add_row(
                d["label"],
                d["volume_serial"] or "N/A",
                str(d["total_files"] or 0),
                str(d["raw_cnt"] or 0),
                str(d["photo_cnt"] or 0),
                video_str,
                str(d["sidecar_cnt"] or 0),
                format_bytes(d["total_size"] or 0),
                str(d["dup_cnt"] or 0),
                str(d["tagged_cnt"] or 0),
                vlm_reduction,
            )

        console.print(table)


@app.command("duplicates")
def duplicates(
    limit: int = typer.Option(20, "--limit", "-n", help="Max duplicate clusters to display"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """List exact cross-drive duplicate clusters and wasted storage space."""
    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found.[/yellow]")
        return

    db_mgr.init_db()

    with db_mgr.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT blake3_hash, COUNT(*) as count, SUM(file_size) as total_cluster_size, MIN(file_size) as single_size
            FROM assets
            WHERE blake3_hash IS NOT NULL AND ingest_status = 'ingested'
            GROUP BY blake3_hash
            HAVING count > 1
            ORDER BY (count - 1) * single_size DESC
            LIMIT ?
            """,
            (limit,),
        )
        clusters = cur.fetchall()

        if not clusters:
            console.print("[bold green]Zero exact duplicates found in archive![/bold green]")
            return

        table = Table(title="Exact Duplicate Clusters (Cross-Drive)", header_style="bold yellow")
        table.add_column("BLAKE3 Hash (prefix)", style="dim")
        table.add_column("Copies", justify="right")
        table.add_column("File Size", justify="right")
        table.add_column("Wasted Space", justify="right", style="bold red")
        table.add_column("Example File Path", style="dim")

        total_wasted = 0

        for c in clusters:
            h = c["blake3_hash"]
            cnt = c["count"]
            single_size = c["single_size"]
            wasted = (cnt - 1) * single_size
            total_wasted += wasted

            cur.execute(
                """
                SELECT d.label, a.rel_path
                FROM assets a
                JOIN drives d ON a.drive_id = d.id
                WHERE a.blake3_hash = ?
                ORDER BY a.id ASC
                LIMIT 1
                """,
                (h,),
            )
            example = cur.fetchone()
            example_path = f"[{example['label']}] {example['rel_path']}" if example else ""

            table.add_row(
                h[:12] + "...",
                str(cnt),
                format_bytes(single_size),
                format_bytes(wasted),
                example_path,
            )

        console.print(table)
        console.print(f"\n[bold]Total wasted duplicate space (top {len(clusters)} clusters):[/bold] [bold red]{format_bytes(total_wasted)}[/bold red]")


@app.command("bursts")
def bursts(
    drive_label: Optional[str] = typer.Option(None, "--drive-label", "-l", help="Filter by drive label"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Show detected burst clusters and estimated Phase 2 VLM token savings."""
    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found.[/yellow]")
        return

    db_mgr.init_db()

    with db_mgr.transaction() as conn:
        cur = conn.cursor()
        query = """
            SELECT 
                b.id, d.label as drive_label, b.asset_count, b.start_utc, b.end_utc,
                h.file_name as hero_name, h.sharpness_score as hero_sharpness
            FROM bursts b
            JOIN drives d ON b.drive_id = d.id
            LEFT JOIN assets h ON b.hero_asset_id = h.id
        """
        params = []
        if drive_label:
            query += " WHERE d.label = ?"
            params.append(drive_label)
        query += " ORDER BY b.id DESC"

        cur.execute(query, params)
        rows = cur.fetchall()

        if not rows:
            console.print("[yellow]No burst sequences detected.[/yellow]")
            return

        table = Table(title="Detected Photo Burst Sequences", header_style="bold magenta")
        table.add_column("Burst ID", justify="right")
        table.add_column("Drive")
        table.add_column("Shots", justify="right")
        table.add_column("Hero Frame")
        table.add_column("Hero Sharpness", justify="right")
        table.add_column("VLM Frames Skipped", justify="right", style="green")

        total_burst_shots = 0
        total_skipped_frames = 0

        for r in rows:
            cnt = r["asset_count"]
            heroes = config.burst.long_burst_hero_count if cnt >= config.burst.long_burst_threshold else config.burst.normal_burst_hero_count
            skipped = max(0, cnt - heroes)
            total_burst_shots += cnt
            total_skipped_frames += skipped

            sharpness_str = f"{r['hero_sharpness']:.1f}" if r["hero_sharpness"] is not None else "N/A"

            table.add_row(
                str(r["id"]),
                r["drive_label"],
                str(cnt),
                r["hero_name"] or "N/A",
                sharpness_str,
                f"+{skipped} frames saved",
            )

        console.print(table)
        console.print(
            f"\n[bold green]Total Burst Savings:[/bold green] {total_skipped_frames} non-hero frames will skip Liquid LFM3 Omni 2B vision processing!"
        )


# ---------------------------------------------------------
# Phase 2 CLI Commands: Liquid LFM3 Omni 2B Multimodal Tagging & Search
# ---------------------------------------------------------

@app.command("omni-cmd")
def omni_cmd(
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Verify local LFM3-Omni GGUF files and display tuned llama-server command."""
    config = load_config(config_file)
    try:
        model_path, mmproj_path = discover_model_files(
            config.omni.model_dir, config.omni.model_file, config.omni.mmproj_file
        )
    except Exception as e:
        console.print(f"[bold red]Model Discovery Error:[/bold red] {e}")
        raise typer.Exit(code=1)

    table = Table(title="Liquid LFM3 Omni 2B Model Files", header_style="bold cyan")
    table.add_column("Role", style="bold")
    table.add_column("File Name")
    table.add_column("Size", justify="right")
    table.add_column("Path", style="dim")

    table.add_row(
        "Main GGUF Model",
        model_path.name,
        format_bytes(model_path.stat().st_size),
        str(model_path),
    )
    table.add_row(
        "Multimodal Projector",
        mmproj_path.name,
        format_bytes(mmproj_path.stat().st_size),
        str(mmproj_path),
    )
    console.print(table)

    server_cmd = build_llama_server_cmd(config.omni)

    panel_content = (
        "[bold green]Ready to launch llama-server for GTX 1060 (6 GB VRAM)![/bold green]\n"
        "Copy and run the command below in a separate Windows PowerShell window:\n\n"
        f"[bold yellow]{server_cmd}[/bold yellow]\n\n"
        f"[dim]Endpoint will be accessible at: {config.omni.server_url}[/dim]"
    )
    console.print(Panel(panel_content, title="llama-server Launch Command"))


@app.command("omni-check")
def omni_check(
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Verify llama-server connectivity and run end-to-end multimodal smoke test."""
    config = load_config(config_file)
    server_url = config.omni.server_url

    console.print(f"[cyan]Connecting to llama-server at {server_url}...[/cyan]")
    reachable, health_msg = check_server_health(server_url)

    table = Table(title="LFM3 Omni 2B Server & Multimodal Diagnostics", header_style="bold magenta")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    if not reachable:
        table.add_row("Server Reachable", "[red]FAIL[/red]", health_msg)
        table.add_row("Multimodal Smoke Test", "[yellow]SKIPPED[/yellow]", "Start llama-server with 'archive-org omni-cmd'")
        console.print(table)
        raise typer.Exit(code=1)

    table.add_row("Server Reachable", "[green]PASS[/green]", health_msg)

    # In-memory tiny test image (64x64 green patch)
    test_img = Image.new("RGB", (64, 64), color=(40, 120, 60))
    buf = io.BytesIO()
    test_img.save(buf, format="JPEG", quality=80)
    b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

    # In-memory 1s 16kHz sine wave audio
    t = np.linspace(0, 1.0, 16000, endpoint=False)
    audio_samples = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
    wbuf = io.BytesIO()
    with wave.open(wbuf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(audio_samples.tobytes())
    b64_audio = base64.b64encode(wbuf.getvalue()).decode("ascii")

    frame = PreparedFrame(timestamp_sec=0.0, image_bytes=buf.getvalue(), b64_data=b64_img)

    smoke_passed = True
    smoke_msg = ""
    latency_str = "N/A"

    with OmniClient(config.omni) as client:
        try:
            tag, raw_json, metrics = client.generate_tags(
                system_prompt="You are an expert wildlife tagger. Return strictly JSON.",
                user_prompt="Analyze this sample image and audio track.",
                frames=[frame],
                audio_b64=b64_audio,
            )
            latency_str = f"{metrics.get('latency_ms', 0):.0f} ms"
            audio_status = "Audio Accepted" if metrics.get("audio_included") else "Vision-Only Fallback (Audio skipped)"
            smoke_msg = f"Valid JSON received (species: {tag.species_common}, score: {tag.aesthetic_score}). {audio_status}"
        except Exception as e:
            smoke_passed = False
            smoke_msg = str(e)

    if smoke_passed:
        table.add_row("Multimodal Smoke Test", "[green]PASS[/green]", smoke_msg)
        table.add_row("Inference Latency", "[cyan]INFO[/cyan]", latency_str)
    else:
        table.add_row("Multimodal Smoke Test", "[red]FAIL[/red]", smoke_msg)

    console.print(table)
    if not smoke_passed:
        raise typer.Exit(code=1)


@app.command("tag")
def tag(
    drive_label: Optional[str] = typer.Option(None, "--drive-label", "-l", help="Limit to specific drive label"),
    drive_root: Optional[Path] = typer.Option(None, "--drive-root", "-r", help="Current drive mount path if changed (e.g. E:\\)"),
    media_type: str = typer.Option("all", "--media-type", "-m", help="Filter by media type: all, photo, video"),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", help="Max assets to process"),
    retry_errors: bool = typer.Option(False, "--retry-errors", help="Retry assets that previously encountered errors"),
    no_audio: bool = typer.Option(False, "--no-audio", help="Disable audio extraction/tagging for videos"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Run resumable multimodal tagging on ingested assets using Liquid LFM3 Omni 2B."""
    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[bold red]Error:[/bold red] Archive database not found. Run 'archive-org scan' first.")
        raise typer.Exit(code=1)

    db_mgr.init_db()

    # Check llama-server availability first
    reachable, health_msg = check_server_health(config.omni.server_url)
    if not reachable:
        console.print(f"[bold red]Cannot connect to llama-server:[/bold red] {health_msg}")
        console.print("[yellow]Tip: Run 'archive-org omni-cmd' to view the launch command.[/yellow]")
        raise typer.Exit(code=1)

    agent = OmniVisionAgent(db_mgr, config)

    # Setup graceful Ctrl+C handler
    def handle_sigint(sig: Any, frame: Any) -> None:
        console.print("\n[bold yellow]Ctrl+C detected: Gracefully stopping after current asset finishes...[/bold yellow]")
        agent.request_stop()

    old_handler = signal.signal(signal.SIGINT, handle_sigint)

    console.print(
        Panel.fit(
            f"[bold green]Starting LFM3 Omni 2B Multimodal Tagging[/bold green]\n"
            f"Server:     [cyan]{config.omni.server_url}[/cyan]\n"
            f"Drive:      {drive_label or 'All Ingested Drives'}\n"
            f"Media Type: {media_type}\n"
            f"Audio Mode: {'Disabled (--no-audio)' if no_audio else '16kHz Mono WAV Enabled'}",
            title="Chungba Wildlife Archive OmniVisionAgent",
        )
    )

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.fields[status]}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Tagging assets...", total=None, status="Scanning queue...")

        def update_progress(p: TaggingProgress) -> None:
            pct = f"{(p.completed / p.total * 100):.1f}%" if p.total > 0 else "0%"
            status_text = (
                f"[bold cyan]{p.completed}/{p.total}[/bold cyan] ({pct}) | "
                f"[dim]{p.assets_per_min} assets/min[/dim] | "
                f"[green]{p.last_species}[/green] ({p.last_confidence:.2f}) [yellow]★{p.last_score}[/yellow] | "
                f"[dim]{p.latency_ms:.0f}ms[/dim]"
            )
            progress.update(
                task,
                total=p.total,
                completed=p.completed,
                description=f"Tagging: {p.last_file_name}",
                status=status_text,
            )

        try:
            final_progress = agent.tag_archive(
                drive_label=drive_label,
                drive_root_override=drive_root,
                media_type=media_type,
                limit=limit,
                retry_errors=retry_errors,
                no_audio=no_audio,
                progress_callback=update_progress,
            )
        finally:
            signal.signal(signal.SIGINT, old_handler)

    console.print("\n[bold green]Tagging Run Complete![/bold green]")
    console.print(f"Total Completed: [bold green]{final_progress.completed}[/bold green] / {final_progress.total}")
    if final_progress.errors:
        console.print(f"Errors Logged:   [bold red]{final_progress.errors}[/bold red]")


@app.command("search")
def search(
    query: Optional[str] = typer.Argument(None, help="Full-text search query (species, caption, sound, transcripts)"),
    species: Optional[str] = typer.Option(None, "--species", "-s", help="Filter by species name"),
    category: Optional[str] = typer.Option(None, "--category", help="Filter by category (e.g. wildlife_bird, landscape)"),
    min_score: Optional[int] = typer.Option(None, "--min-score", help="Minimum aesthetic score (1 to 5)"),
    reel_worthy: Optional[bool] = typer.Option(None, "--reel-worthy", help="Filter for reel-worthy assets"),
    has_audio: Optional[bool] = typer.Option(None, "--has-audio", help="Filter by audio presence"),
    drive_label: Optional[str] = typer.Option(None, "--drive-label", "-l", help="Filter by drive label"),
    limit: int = typer.Option(25, "--limit", "-n", help="Maximum results to display"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Search archive by keywords, species, aesthetic score, and audio features."""
    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found.[/yellow]")
        return

    db_mgr.init_db()

    with db_mgr.transaction() as conn:
        results = search_archive(
            conn,
            query=query,
            species=species,
            category=category,
            min_score=min_score,
            reel_worthy=reel_worthy,
            has_audio=has_audio,
            drive_label=drive_label,
            limit=limit,
        )

    if not results:
        console.print("[yellow]No matching assets found.[/yellow]")
        return

    table = Table(title=f"Archive Search Results ({len(results)} matches)", header_style="bold cyan")
    table.add_column("Drive", style="dim")
    table.add_column("Path")
    table.add_column("Type", style="dim")
    table.add_column("Species (Conf)")
    table.add_column("Score", justify="center")
    table.add_column("Lighting / Mood")
    table.add_column("Caption & Audio Summary")

    for r in results:
        mtype = r["media_type"]
        if r.get("has_audio"):
            type_str = f"{mtype} (audio)"
        else:
            type_str = mtype

        score = r["aesthetic_score"]
        score_stars = "★" * score if score > 0 else "-"
        if r.get("reel_worthy"):
            score_stars += " [yellow](Reel)[/yellow]"

        caption = r["visual_caption"] or ""
        audio_sum = r["audio_summary"] or ""
        desc_parts = []
        if caption:
            desc_parts.append(caption)
        if audio_sum:
            desc_parts.append(f"[dim]Audio: {audio_sum}[/dim]")
        desc_str = " | ".join(desc_parts)
        if len(desc_str) > 75:
            desc_str = desc_str[:72] + "..."

        species_str = f"{r['species_common']} ({r['species_confidence']:.2f})"

        table.add_row(
            r["drive_label"],
            r["rel_path"],
            type_str,
            species_str,
            score_stars,
            r["lighting_mood"] or "-",
            desc_str,
        )

    console.print(table)


# ---------------------------------------------------------
# Phase 3 UI Command
# ---------------------------------------------------------

@app.command("ui")
def ui(
    host: str = typer.Option("127.0.0.1", "--host", "-h", help="Host interface to bind server"),
    port: int = typer.Option(8848, "--port", "-p", help="Port to run web UI server"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not automatically open web browser"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Launch the Chungba Wildlife Archive Local Studio Web UI."""
    import threading
    import webbrowser
    import uvicorn
    from archive_org.ui.app import create_app

    config = load_config(config_file)
    fastapi_app = create_app(config)

    url = f"http://{host}:{port}"
    console.print(
        Panel(
            f"[bold green]Chungba Wildlife Archive Studio[/bold green]\n\n"
            f"Local Studio running at: [bold cyan]{url}[/bold cyan]\n"
            f"[dim]All media operations are strictly read-only.[/dim]\n"
            f"Press [bold red]Ctrl+C[/bold red] to stop.",
            title="Archive Studio UI",
            border_style="cyan",
        )
    )

    if not no_browser:
        def open_browser() -> None:
            import time
            time.sleep(1.2)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=open_browser, daemon=True).start()

    uvicorn_config = uvicorn.Config(
        app=fastapi_app,
        host=host,
        port=port,
        log_level="info",
    )
    server = uvicorn.Server(uvicorn_config)
    server.run()


@app.command("organize")
def organize(
    drive: str = typer.Option(..., "--drive", "-d", help="Drive label to organize (e.g. DRIVE_01)"),
    target: Path = typer.Option(..., "--target", "-t", help="Target destination directory root"),
    pattern: Optional[str] = typer.Option(None, "--pattern", help="Destination path template (e.g. {category}/{species}/{YYYY-MM}/{stem}{ext})"),
    mode: str = typer.Option("move", "--mode", "-m", help="Action mode: 'move' or 'copy'"),
    execute: bool = typer.Option(False, "--execute", help="Execute the operations on disk (default is safe dry-run preview)"),
    only_tagged: bool = typer.Option(False, "--only-tagged", help="Only relocate assets with AI species/category tags"),
    min_score: Optional[float] = typer.Option(None, "--min-score", help="Filter by minimum aesthetic score (1-5)"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Non-destructive media organizer: atomic stem grouping moves with two-way journaling."""
    from archive_org.organizer import create_organization_plan, RelocationEngine

    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found. Scan a drive first.[/yellow]")
        return
    db_mgr.init_db()

    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, label, mount_point_last FROM drives WHERE label = ?", (drive,))
        d_row = cur.fetchone()
        if not d_row:
            console.print(f"[bold red]Drive '{drive}' not found in archive database.[/bold red]")
            return
        drive_id = d_row["id"]

    console.print(f"[bold cyan]Planning organization for {drive} -> {target}...[/bold cyan]")
    plan = create_organization_plan(
        db_mgr=db_mgr,
        drive_id=drive_id,
        target_root=target,
        pattern=pattern,
        mode=mode,
        only_tagged=only_tagged,
        min_score=min_score,
    )

    if not plan.operations:
        console.print("[yellow]No matching assets found to organize.[/yellow]")
        return

    # Display preview table
    table = Table(title=f"Relocation Plan Preview ({plan.run_id})", header_style="bold cyan")
    table.add_column("Asset ID", justify="right", style="dim")
    table.add_column("Type")
    table.add_column("Source Path", style="dim", overflow="ellipsis", max_width=45)
    table.add_column("Destination Path", style="bold green", overflow="ellipsis", max_width=55)

    for op in plan.operations[:20]:
        table.add_row(
            str(op.asset_id),
            op.media_type,
            str(op.old_abs_path),
            str(op.new_abs_path),
        )

    console.print(table)
    if len(plan.operations) > 20:
        console.print(f"[dim]... and {len(plan.operations) - 20} more operations.[/dim]")

    console.print(
        Panel(
            f"Total Assets to {mode.upper()}: [bold]{plan.total_assets}[/bold]\n"
            f"Atomic Stem Groups: [bold]{plan.total_groups}[/bold]\n"
            f"Collisions Disambiguated: [bold]{plan.collisions_resolved}[/bold]\n"
            f"Target Root: [cyan]{plan.target_root}[/cyan]\n"
            f"Mode: [bold magenta]{mode.upper()}[/bold magenta]",
            title="Plan Summary",
            border_style="cyan",
        )
    )

    if not execute:
        console.print(
            Panel(
                "[bold yellow]DRY-RUN SIMULATION ONLY.[/bold yellow] No files were moved or copied on disk.\n"
                "To execute this relocation with atomic two-way journaling, run:\n\n"
                f"  [bold green]archive-org organize --drive {drive} --target \"{target}\" --execute[/bold green]",
                border_style="yellow",
            )
        )
        return

    # Execution confirmed
    confirmed = typer.confirm(f"Are you sure you want to {mode.upper()} {plan.total_assets} files on disk?", default=False)
    if not confirmed:
        console.print("[yellow]Aborted by user.[/yellow]")
        return

    engine = RelocationEngine(db_mgr)
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        task = progress.add_task(f"[cyan]Executing {mode}...[/cyan]", total=len(plan.operations))

        def on_progress(done: int, total: int, filename: str) -> None:
            progress.update(task, completed=done, description=f"[cyan]{mode.capitalize()}ing: {filename}[/cyan]")

        report = engine.execute_plan(plan, progress_callback=on_progress)

    console.print(
        Panel(
            f"[bold green]Relocation Completed![/bold green]\n\n"
            f"Run ID: [bold cyan]{report.run_id}[/bold cyan]\n"
            f"Successfully Relocated: [bold green]{report.success_count}[/bold green] files\n"
            f"Failed: [bold red]{report.failed_count}[/bold red] files\n\n"
            f"[dim]To rollback this run at any time, run:[/dim]\n"
            f"  [bold]archive-org rollback --run-id {report.run_id}[/bold]",
            title="Execution Report",
            border_style="green",
        )
    )


@app.command("rollback")
def rollback(
    run_id: Optional[str] = typer.Option(None, "--run-id", "-r", help="Relocation run ID to rollback"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config.yaml path"),
) -> None:
    """Revert a previous relocation run from the two-way journal."""
    from archive_org.organizer import RelocationEngine

    config = load_config(config_file)
    db_mgr = DatabaseManager(config.database.path)
    if not Path(config.database.path).exists():
        console.print("[yellow]Database not found.[/yellow]")
        return
    db_mgr.init_db()

    engine = RelocationEngine(db_mgr)

    if not run_id:
        # List recent runs
        runs = engine.list_runs()
        if not runs:
            console.print("[yellow]No relocation runs recorded in journal.[/yellow]")
            return

        table = Table(title="Historical Relocation Runs", header_style="bold cyan")
        table.add_column("Run ID", style="bold")
        table.add_column("Mode")
        table.add_column("Started At", style="dim")
        table.add_column("Success", justify="right", style="green")
        table.add_column("Rolled Back", justify="right", style="yellow")
        table.add_column("Failed", justify="right", style="red")

        for r in runs:
            table.add_row(
                r["run_id"],
                r["mode"],
                str(r["started_at"]),
                str(r["success_count"] or 0),
                str(r["rolled_back_count"] or 0),
                str(r["failed_count"] or 0),
            )
        console.print(table)
        console.print("\n[dim]To revert a run, specify: archive-org rollback --run-id <RUN_ID>[/dim]")
        return

    confirmed = typer.confirm(f"Are you sure you want to rollback all operations for run '{run_id}'?", default=False)
    if not confirmed:
        console.print("[yellow]Rollback aborted.[/yellow]")
        return

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("[yellow]Rolling back operations...[/yellow]", total=100)

        def on_progress(done: int, total: int, filename: str) -> None:
            progress.update(task, total=total, completed=done, description=f"[yellow]Restoring: {filename}[/yellow]")

        report = engine.rollback_run(run_id, progress_callback=on_progress)

    console.print(
        Panel(
            f"[bold green]Rollback Complete![/bold green]\n\n"
            f"Run ID: [bold cyan]{report.run_id}[/bold cyan]\n"
            f"Restored: [bold green]{report.restored_count}[/bold green] files\n"
            f"Failed: [bold red]{report.failed_count}[/bold red] files",
            title="Rollback Report",
            border_style="green",
        )
    )


if __name__ == "__main__":
    app()
