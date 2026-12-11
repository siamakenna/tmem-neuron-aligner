from __future__ import annotations

from pathlib import Path

import click
import numpy as np
import pandas as pd

from .config import ensure_dirs, load_config, load_plate_map, load_roi_annotations
from .config import validate_config as validate
from .export_zarr import export_ome_zarr
from .nd2_tools import build_manifest, extract_nd2_selection, print_nd2_report
from .preprocess import calculate_ic_fields_by_timepoint
from .register import register_file_to_reference
from .roi import build_roi_timeseries, roi_from_table
from .stitch import stitch_folder_to_ometiff


@click.group()
def main() -> None:
    """TMEM106B month-long neuron alignment pipeline."""


@main.group("researcher")
def researcher_commands():
    """Verify clearance, inspect 488 rosters, and run agreement-only diagnostics."""


_CONFIG = click.Path(path_type=Path, dir_okay=False)
_OUT = click.Path(path_type=Path, file_okay=False)
_RESEARCH_ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, RuntimeError)


def _source_option(function):
    return click.option(
        "--source-root",
        type=click.Path(path_type=Path, file_okay=False),
        help="Verified checkout for frozen reference files (required with a wheel).",
    )(function)


def _research_workflow(action, **kwargs):
    from .researcher import run_workflow, workflow_error_message

    try:
        for line in run_workflow(action, **kwargs):
            click.echo(line)
    except _RESEARCH_ERRORS as exc:
        raise click.ClickException(workflow_error_message(exc, action)) from exc


def _research_bridge(action, **kwargs):
    from .researcher import bridge_error_message, run_bridge

    try:
        click.echo(run_bridge(action, **kwargs))
    except _RESEARCH_ERRORS as exc:
        raise click.ClickException(bridge_error_message(exc)) from exc


@researcher_commands.command("preflight")
@click.option("--config", type=_CONFIG, required=True)
@_source_option
def researcher_preflight_command(config, source_root):
    """Verify the exact metadata packet without invoking matching."""
    _research_workflow("preflight", config=config, source=source_root)


@researcher_commands.command("run")
@click.option("--config", type=_CONFIG, required=True)
@click.option("--out", type=_OUT, required=True)
@_source_option
def researcher_run_command(config, out, source_root):
    """Evaluate admitted 488 metadata for agreement, not accuracy."""
    _research_workflow("run", config=config, out=out, source=source_root)


@researcher_commands.command("prepare-admission")
@click.option("--config", type=_CONFIG, required=True)
@click.option("--out", type=_OUT, required=True)
@_source_option
def researcher_prepare_command(config, out, source_root):
    """Write a request for exact written clearance, not an admitted packet."""
    _research_bridge("prepare-admission", config=config, out=out, source=source_root)


@researcher_commands.command("export-admission")
@click.option("--config", type=_CONFIG, required=True)
@click.option("--clearance", type=_CONFIG, required=True)
@click.option("--expected-clearance-sha256", required=True)
@click.option("--out", type=_OUT, required=True)
@_source_option
def researcher_export_command(config, clearance, expected_clearance_sha256, out, source_root):
    """Verify exact written clearance and export the bound admission packet."""
    _research_bridge(
        "export-admission", config=config, out=out, source=source_root,
        clearance=clearance, expected_clearance_sha256=expected_clearance_sha256,
    )


@researcher_commands.command("export-roster")
@click.option("--request", type=_CONFIG, required=True)
@click.option("--expected-request-sha256", required=True)
@click.option("--out", type=_OUT, required=True)
def researcher_roster_command(request, expected_request_sha256, out):
    """Export a complete algorithm roster for a generated 488 test observation."""
    from .native.roster import RosterError, export_fixture

    try:
        report = export_fixture(request, expected_request_sha256, out)
    except RosterError as exc:
        raise click.ClickException(str(exc)) from exc
    except _RESEARCH_ERRORS as exc:
        raise click.ClickException("Check the locked fixture request and use a new private output.") from exc
    click.echo(f"SOFTWARE_FIXTURE_ONLY: {report['population_status']} · nuclear_roster.json")


@researcher_commands.command("export-local-roster")
@click.option("--request", metavar="FILE", required=True)
@click.option("--producer-receipt", metavar="FILE", required=True)
@click.option("--clearance", metavar="FILE", required=True)
@click.option("--expected-clearance-sha256", required=True)
@click.option("--data-root", metavar="DIRECTORY")
@click.option("--out", metavar="DIRECTORY", required=True)
def researcher_local_roster_command(request, producer_receipt, clearance, expected_clearance_sha256,
                                   data_root, out):
    """Export retained nuclei from an expressly approved and source-bound local 488 plane."""
    from .native.local_roster import export_local
    from .native.roster import RosterError

    # Guard paths in the workflow: Click type errors otherwise echo the locator.
    try:
        report = export_local(request, producer_receipt, clearance, expected_clearance_sha256,
                              data_root, out)
    except RosterError as exc:
        raise click.ClickException(str(exc)) from exc
    except _RESEARCH_ERRORS as exc:
        raise click.ClickException("Check the bound local 488 inputs and segmentation settings.") from exc
    click.echo(f"{report['local_ingress']['assurance']}: {report['population_status']} · nuclear_roster.json")


def _selection_options(function):
    for name, metavar in (
        ("--data-root", "DIRECTORY"), ("--expected-extraction-clearance-sha256", "HEX"),
        ("--extraction-clearance", "FILE"), ("--selection", "FILE"),
    ):
        function = click.option(name, metavar=metavar, required=True)(function)
    return function


def _research_nd2_selection(location, *, verify=False, **kwargs):
    from .native.nd2_roster_producer import run_selection
    from .native.roster import RosterError

    try:
        click.echo(run_selection(location=location, verify=verify, **kwargs))
    except RosterError as exc:
        raise click.ClickException(str(exc)) from None
    except _RESEARCH_ERRORS:
        raise click.ClickException("Check the bound native 488 selection and private paths.") from None


@researcher_commands.command("produce-local-488-plane")
@_selection_options
@click.option("--out", metavar="DIRECTORY", required=True)
def researcher_produce_local_488_plane(out, **kwargs):
    """Extract a reviewed, explicitly cleared native 488 ND2 plane for roster use."""
    _research_nd2_selection(out, **kwargs)


@researcher_commands.command("verify-local-488-plane")
@_selection_options
@click.option("--bundle", metavar="DIRECTORY", required=True)
def researcher_verify_local_488_plane(bundle, **kwargs):
    """Read-only replay of a reviewed native 488 extraction against its bundle."""
    _research_nd2_selection(bundle, verify=True, **kwargs)


@main.command("demo")
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--resume", is_flag=True, help="Reuse a verified complete demo for this exact runtime.")
def demo_command(out: Path, resume: bool) -> None:
    """Run the generated known-truth workflow and write START_HERE.html."""
    from .demo import run_demo

    try:
        result = run_demo(out, resume=resume)
    except (OSError, ValueError, AssertionError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{result['status']} · {out / 'START_HERE.html'}")


@main.command("verify")
@click.argument("folder", type=click.Path(path_type=Path, file_okay=False))
def verify_command(folder: Path) -> None:
    """Verify the complete file inventory and SHA-256 of an evidence folder."""
    from .delivery import verify_evidence

    try:
        manifest = verify_evidence(folder)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Verified {len(manifest['files'])} files · {folder / manifest['entrypoint']}")


@main.command("package-evidence")
@click.argument("plan", type=click.Path(path_type=Path, dir_okay=False))
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--resume", is_flag=True, help="Reuse an exact, verified complete bundle.")
def package_evidence_command(plan: Path, out: Path, resume: bool) -> None:
    """Materialize a private browser folder from explicit paths and hashes."""
    from .delivery import package_evidence

    try:
        manifest = package_evidence(plan, out, resume=resume)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Packaged {len(manifest['files'])} files · {out / manifest['entrypoint']}")


@main.command("catalog")
@click.option("--roster", type=click.Path(path_type=Path, dir_okay=False), multiple=True)
@click.option("--root", "roots", type=click.Path(path_type=Path, file_okay=False), multiple=True)
@click.option("--returns", type=click.Path(path_type=Path, dir_okay=False))
@click.option("--declarations", type=click.Path(path_type=Path, dir_okay=False))
@click.option("--max-files", default=10000, type=click.IntRange(min=1), show_default=True)
@click.option("--out", type=click.Path(path_type=Path), required=True)
def catalog_command(roster, roots, returns, declarations, max_files, out):
    """Index saved rosters, or inspect local image headers without decoding."""
    if bool(roster) == bool(roots) or (roster and declarations) or (roots and returns):
        raise click.UsageError("Use --roster with optional --returns, or --root with optional --declarations.")
    try:
        if roster:
            from .catalog import catalog_rosters

            result = catalog_rosters(roster, out, returns=returns)
            click.echo(f"Indexed {result['record_count']} saved records · {out / 'CATALOG.json'}")
        else:
            from .audit_v1.acquisition_inventory import run

            result = run(roots, out, declarations=declarations, max_files=max_files)
            click.echo(f"Inspected {len(result['sources'])} sources · {out / 'acquisition_inventory.json'}")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("preflight-well")
@click.argument("manifest", type=click.Path(path_type=Path, dir_okay=False))
@click.option("--out", type=click.Path(path_type=Path), required=True)
def preflight_well_command(manifest, out):
    """Validate an original February well manifest and hashes without decoding."""
    from .well_intake import preflight_well

    try:
        receipt = preflight_well(manifest, out)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{receipt['status']} · {out / 'RUN_STATUS.json'}")


@main.command("trace-original-nd2-well")
@click.option("--manifest", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--validate-only", is_flag=True, help="Check the manifest and input hashes without decoding.")
@click.option("--check-headers", is_flag=True, help="Also check ND2 axis metadata in validate-only mode.")
@click.option("--resume", is_flag=True, help="Verify and reuse an exact finalized checkpoint.")
def trace_original_nd2_well_command(manifest, out, validate_only, check_headers, resume):
    """Trace explicit original ND2 tiles through correction, assembly and registration."""
    from .well_workflows.original_nd2 import trace_original_nd2_well

    try:
        status = trace_original_nd2_well(
            manifest, out, validate_only=validate_only, check_headers=check_headers, resume=resume
        )
    except (OSError, ImportError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{status['status']} · {out / 'RUN_STATUS.json'}")


@main.command("assemble-well")
@click.option("--tiles", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--geometry", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--well", required=True)
@click.option("--day", type=int, required=True)
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--max-pixels", type=click.IntRange(min=1))
def assemble_well_command(tiles, geometry, well, day, out, max_pixels):
    """Assemble reviewed, explicitly extracted CYX tiles for one well and visit."""
    from .well_workflows.assemble import main as assemble

    argv = ["--tiles", str(tiles), "--geometry", str(geometry), "--well", well,
            "--day", str(day), "--out", str(out)]
    if max_pixels is not None:
        argv += ["--max-pixels", str(max_pixels)]
    try:
        assemble(argv)
    except (OSError, ValueError, TypeError, KeyError, SystemExit) as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("register-assembled")
@click.option("--visits", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--well", required=True)
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--day", type=int, multiple=True, help="Repeat for an explicit ordered visit roster.")
@click.option("--max-input-gib", type=click.FloatRange(min=0, min_open=True))
def register_assembled_command(visits, well, out, day, max_input_gib):
    """Register explicit assembled visits on 488 with the existing anchored method."""
    from .well_workflows.registration import main as register

    argv = ["--visits", str(visits), "--well", well, "--out", str(out)]
    if day:
        argv += ["--days", *map(str, day)]
    if max_input_gib is not None:
        argv += ["--max-input-gib", str(max_input_gib)]
    try:
        register(argv)
    except (OSError, ValueError, TypeError, KeyError, SystemExit) as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("fate-readiness")
@click.option("--generated", is_flag=True)
@click.option("--configuration", type=click.Path(path_type=Path, dir_okay=False))
@click.option("--configuration-sha256")
@click.option("--out", type=click.Path(path_type=Path), required=True)
def fate_readiness_command(generated, configuration, configuration_sha256, out):
    """Screen a pinned fate packet or run the separate generated readiness example."""
    from .fate_intake import check_readiness, generate_readiness

    if generated and (configuration is not None or configuration_sha256 is not None):
        raise click.UsageError("--generated uses only its fixed fixture.")
    if not generated and not (configuration and configuration_sha256):
        raise click.UsageError("Use --generated or supply --configuration and --configuration-sha256.")
    try:
        if generated:
            generate_readiness(out)
        else:
            check_readiness(configuration, configuration_sha256, out)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Fate readiness receipt · {out / 'RESULT.json'}")


@main.command("inspect-nd2")
@click.argument("nd2_path")
def inspect_nd2_command(nd2_path: str) -> None:
    """Print axes, channels, positions, and basic metadata for one ND2 file."""
    try:
        print_nd2_report(nd2_path)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("build-manifest")
@click.argument("raw_root")
@click.option("--output", default="configs/image_manifest.csv", show_default=True)
def build_manifest_command(raw_root: str, output: str) -> None:
    """Inventory all ND2 files below RAW_ROOT without loading full images."""
    try:
        df = build_manifest(raw_root, output_csv=output)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote {output} with {len(df)} rows")


@main.command("extract-nd2")
@click.argument("nd2_path")
@click.argument("output_path")
@click.option("--position", type=int, default=None, help="Zero-based P/position index.")
@click.option("--time", "time_index", type=int, default=None, help="Zero-based T index.")
@click.option("--channel", type=int, default=None, help="Zero-based C index.")
@click.option("--z", "z_index", type=int, default=None, help="Zero-based Z index.")
@click.option("--max-project-z", is_flag=True, help="Maximum-project retained Z planes.")
def extract_nd2_command(
    nd2_path: str,
    output_path: str,
    position: int | None,
    time_index: int | None,
    channel: int | None,
    z_index: int | None,
    max_project_z: bool,
) -> None:
    """Lazily extract a pilot subset from ND2 and save OME-TIFF."""
    try:
        out = extract_nd2_selection(
            nd2_path,
            output_path,
            position=position,
            time=time_index,
            channel=channel,
            z=z_index,
            max_project_z=max_project_z,
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote {out}")


@main.command("compute-ic-fields")
@click.argument("plate_dir")
@click.option("--output", default=None, help="Output .npz path (default: <plate_dir>/ic_fields.npz).")
@click.option("--sample-fraction", type=float, default=0.25, show_default=True)
@click.option("--workers", type=int, default=None, help="Parallel processes (default: one per timepoint).")
def compute_ic_fields_command(plate_dir: str, output: str | None, sample_fraction: float, workers: int | None) -> None:
    """Compute per-timepoint illumination correction fields for a plate and save as .npz."""
    plate_path = Path(plate_dir)
    out = Path(output) if output else plate_path / "ic_fields.npz"
    try:
        ic_fields = calculate_ic_fields_by_timepoint(plate_path, sample_fraction=sample_fraction, n_workers=workers)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    np.savez_compressed(out, **ic_fields)
    click.echo(f"Wrote {out} ({len(ic_fields)} timepoints)")
    for name, ic in sorted(ic_fields.items()):
        click.echo(f"  {name}: shape={ic.shape}, range=[{ic.min():.2f}, {ic.max():.2f}]")


@main.command("validate-config")
@click.argument("config_path")
def validate_config_command(config_path: str) -> None:
    cfg = load_config(config_path)
    ensure_dirs(cfg)
    for msg in validate(cfg):
        click.echo(msg)
    plate_map = load_plate_map(cfg)
    click.echo(f"Loaded plate map rows: {len(plate_map)}")


@main.command("stitch")
@click.argument("config_path")
@click.option("--plate", required=True)
@click.option("--well", required=True)
def stitch_command(config_path: str, plate: str, well: str) -> None:
    cfg = load_config(config_path)
    plate_map = load_plate_map(cfg)
    rows = plate_map[(plate_map["plate"] == plate) & (plate_map["well"] == well)]
    if rows.empty:
        raise click.ClickException(f"No rows found for plate={plate}, well={well}")

    stitch_cfg = cfg.raw["stitching"]
    rows_n = stitch_cfg.get("grid_rows")
    cols_n = stitch_cfg.get("grid_cols")
    if not rows_n or not cols_n:
        raise click.ClickException("Set stitching.grid_rows and stitching.grid_cols for the quick grid stitcher, or stitch in Fiji first.")

    for _, row in rows.iterrows():
        raw_path = cfg.root / row["raw_path"] if not Path(row["raw_path"]).is_absolute() else Path(row["raw_path"])
        out = cfg.resolve("paths.interim_root") / "stitched" / plate / row["day"] / f"Well_{well}_stitched.ome.tif"
        stitch_folder_to_ometiff(
            raw_path,
            out,
            int(rows_n),
            int(cols_n),
            float(stitch_cfg.get("tile_overlap_fraction", 0.10)),
            bool(stitch_cfg.get("snake_order", False)),
        )
        click.echo(f"Wrote {out}")


@main.command("register-well")
@click.argument("config_path")
@click.option("--plate", required=True)
@click.option("--well", required=True)
@click.option("--reference-day", default=None)
def register_well_command(config_path: str, plate: str, well: str, reference_day: str | None) -> None:
    raise click.ClickException(
        "register-well is not safe: it registers on a max-projection that includes the mCherry "
        "channel, locking onto illumination instead of cells (500–1400 px garbage shifts, "
        "post-corr ~0.005). Use run_260213_all_wells_batch.py with --ref-mode anchored instead."
    )
    cfg = load_config(config_path)
    plate_map = load_plate_map(cfg)
    rows = plate_map[(plate_map["plate"] == plate) & (plate_map["well"] == well)].copy()
    if rows.empty:
        raise click.ClickException(f"No rows found for plate={plate}, well={well}")

    reference_day = reference_day or cfg.raw["registration"]["reference_day"]
    stitched_root = cfg.resolve("paths.interim_root") / "stitched" / plate
    registered_root = cfg.resolve("paths.interim_root") / "registered_wells" / plate / f"Well_{well}"
    registered_root.mkdir(parents=True, exist_ok=True)

    ref_path = stitched_root / reference_day / f"Well_{well}_stitched.ome.tif"
    if not ref_path.exists():
        raise click.ClickException(f"Reference stitched image not found: {ref_path}")

    shifts = []
    reg_cfg = cfg.raw["registration"]["well_registration"]
    for _, row in rows.sort_values("day").iterrows():
        moving = stitched_root / row["day"] / f"Well_{well}_stitched.ome.tif"
        out = registered_root / f"{row['day']}_registered.ome.tif"
        if row["day"] == reference_day:
            # Registering reference to itself keeps naming consistent.
            ref_out, shift, _ = register_file_to_reference(ref_path, ref_path, out, 1, 0)
        else:
            ref_out, shift, _ = register_file_to_reference(
                ref_path,
                moving,
                out,
                int(reg_cfg.get("upsample_factor", 10)),
                float(reg_cfg.get("max_shift_pixels", 500)),
            )
        shifts.append({"day": row["day"], "path": str(ref_out), "dy": shift[0], "dx": shift[1]})
        click.echo(f"Wrote {ref_out} shift={shift}")

    pd.DataFrame(shifts).to_csv(registered_root / "well_registration_shifts.csv", index=False)


@main.command("make-roi-stack")
@click.argument("config_path")
@click.option("--plate", required=True)
@click.option("--well", required=True)
@click.option("--roi-id", required=True)
def make_roi_stack_command(config_path: str, plate: str, well: str, roi_id: str) -> None:
    cfg = load_config(config_path)
    plate_map = load_plate_map(cfg)
    roi_table = load_roi_annotations(cfg)
    roi = roi_from_table(roi_table, plate, well, roi_id)

    days = list(plate_map[(plate_map["plate"] == plate) & (plate_map["well"] == well)].sort_values("day")["day"])
    registered_root = cfg.resolve("paths.interim_root") / "registered_wells" / plate / f"Well_{well}"
    paths = [registered_root / f"{day}_registered.ome.tif" for day in days]
    missing = [p for p in paths if not p.exists()]
    if missing:
        raise click.ClickException(f"Missing registered well files: {missing}")

    out_dir = cfg.resolve("paths.interim_root") / "neuron_rois" / plate / f"Well_{well}" / roi_id
    out = out_dir / f"{roi_id}_registered_timeseries.ome.tif"
    roi_cfg = cfg.raw["registration"]["roi_registration"]
    build_roi_timeseries(
        paths,
        roi,
        out,
        local_register=True,
        upsample_factor=int(roi_cfg.get("upsample_factor", 20)),
        max_shift_pixels=float(roi_cfg.get("max_shift_pixels", 100)),
    )
    click.echo(f"Wrote {out}")


@main.command("quantify")
@click.argument("config_path")
@click.option("--plate", required=True)
@click.option("--well", required=True)
@click.option("--roi-id", required=True)
@click.option("--phenotype-channel-index", type=int, default=None)
def quantify_command(config_path: str, plate: str, well: str, roi_id: str, phenotype_channel_index: int | None) -> None:
    import numpy as np

    from .analysis.mcherry_metrics import MCherryMetricConfig, quantify_mcherry_timeseries
    from .io import read_image

    cfg = load_config(config_path)
    roi_path = cfg.resolve("paths.interim_root") / "neuron_rois" / plate / f"Well_{well}" / roi_id / f"{roi_id}_registered_timeseries.ome.tif"
    if not roi_path.exists():
        raise click.ClickException(f"ROI stack not found: {roi_path}")

    plate_map = load_plate_map(cfg)
    well_rows = plate_map[(plate_map["plate"] == plate) & (plate_map["well"] == well)]
    if well_rows.empty:
        raise click.ClickException(f"No plate-map entry for plate={plate}, well={well}")
    if "mcherry_analysis_valid" in well_rows.columns:
        valid = well_rows["mcherry_analysis_valid"].astype(str).str.lower().isin(["true", "1", "yes"]).any()
        if not valid:
            raise click.ClickException(
                "mCherry puncta/diffusion analysis is not valid for this well. "
                "Use E/F wells or correct the plate map."
            )

    arr = np.asarray(read_image(roi_path))
    arr = np.squeeze(arr)
    if arr.ndim == 2:
        arr = arr[np.newaxis, np.newaxis, :, :]
    elif arr.ndim == 3:
        arr = arr[:, np.newaxis, :, :]

    ch = phenotype_channel_index if phenotype_channel_index is not None else 0
    mcherry_stack = arr[:, ch, :, :]

    qcfg = cfg.raw["quantification"]
    config = MCherryMetricConfig(
        background_percentile=float(qcfg.get("diffuse_percentile_background", 20)),
        min_puncta_area=int(qcfg.get("puncta_min_size_pixels", 6)),
        puncta_sigma_small=float(qcfg.get("puncta_sigma", 1.0)),
    )
    df = quantify_mcherry_timeseries(mcherry_stack, config=config)
    out = cfg.resolve("paths.processed_root") / "measurements" / f"{plate}_Well_{well}_{roi_id}_measurements.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    click.echo(f"Wrote {out}")


@main.command("export-zarr")
@click.argument("config_path")
@click.argument("image_path")
@click.argument("output_zarr")
def export_zarr_command(config_path: str, image_path: str, output_zarr: str) -> None:
    cfg = load_config(config_path)
    chunks = tuple(cfg.raw.get("export", {}).get("zarr_chunks", [])) or None
    out = export_ome_zarr(image_path, output_zarr, chunks=chunks)
    click.echo(f"Wrote {out}")


if __name__ == "__main__":
    main()
