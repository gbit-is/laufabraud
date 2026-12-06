#!/usr/bin/env python3
"""Export a directory of STL files as Bambu Studio projects, one STL per plate."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

MAX_PLATES = 36
MAC_STUDIO = Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio")
STARTER_MACHINE = "Bambu Lab P1S 0.4 nozzle"


def find_studio(explicit_path):
    if explicit_path:
        binary = shutil.which(os.path.expanduser(explicit_path))
    elif os.access(MAC_STUDIO, os.X_OK):
        binary = str(MAC_STUDIO)
    else:
        binary = shutil.which("bambu-studio") or shutil.which("BambuStudio")
    if not binary:
        raise ValueError("Bambu Studio executable was not found. Set --studio to its path.")
    return str(Path(binary).absolute())


def load_bundled_preset(folder, name, chain=()):
    if name in chain:
        raise ValueError(f"Circular Bambu Studio preset inheritance: {' -> '.join((*chain, name))}")
    path = folder / f"{name}.json"
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    inherited = profile.pop("inherits", "")
    includes = profile.pop("include", [])
    parents = ([inherited] if inherited else []) + includes
    merged = {}
    for parent in parents:
        merged.update(load_bundled_preset(folder, parent, (*chain, name)))
    merged.update(profile)
    return merged


def starter_profiles(studio, work):
    executable = Path(studio).resolve()
    # The app bundle and extracted Linux distributions have different layouts.
    candidates = (
        executable.parent.parent / "Resources" / "profiles" / "BBL",
        executable.parent.parent / "resources" / "profiles" / "BBL",
        executable.parent / "resources" / "profiles" / "BBL",
    )
    for source in candidates:
        if (source / "machine" / f"{STARTER_MACHINE}.json").is_file():
            break
    else:
        # Give stand-alone CLI installations a chance to use their own defaults.
        return ()

    machine = load_bundled_preset(source / "machine", STARTER_MACHINE)
    process = load_bundled_preset(source / "process", machine["default_print_profile"])
    (filament_name, *_) = machine["default_filament_profile"]
    filament = load_bundled_preset(source / "filament", filament_name)
    paths = []
    for kind, preset in (("machine", machine), ("process", process), ("filament", filament)):
        path = work / f"{kind}.json"
        path.write_text(json.dumps(preset, ensure_ascii=False), encoding="utf-8")
        paths.append(path)
    return paths


def profile_arguments(studio, args, work):
    profiles = (args.machine, args.process, args.filament) if args.machine else starter_profiles(
        studio, work
    )
    if not profiles:
        return []
    # Bambu uses semicolons as list delimiters, even inside one argument.
    paths = [str(path.expanduser().resolve(strict=True)) for path in profiles]
    if any(";" in path for path in paths):
        raise ValueError("Profile paths cannot contain semicolons.")
    return ["--load-settings", ";".join(paths[:2]), "--load-filaments", paths[2]]


def make_assembly(models):
    return {
        "plates": [
            {
                "plate_name": unicodedata.normalize("NFC", model.stem),
                "need_arrange": True,
                "objects": [
                    {
                        "path": str(model),
                        "count": 1,
                        "filaments": [1],
                        "assemble_index": [1],
                    }
                ],
            }
            for model in models
        ]
    }


def verify_project(project, expected_count):
    with zipfile.ZipFile(project) as archive:
        metadata = ET.fromstring(archive.read("Metadata/model_settings.config"))

    plates = metadata.findall("plate")
    if len(plates) != expected_count or any(
        len(plate.findall("model_instance")) != 1 for plate in plates
    ):
        raise ValueError(
            f"Bambu Studio exported an unexpected layout. "
            f"Expected {expected_count} plates with exactly one model each."
        )


def export_projects(models, output, studio, args):
    batches = [models[i:i + MAX_PLATES] for i in range(0, len(models), MAX_PLATES)]
    if len(batches) == 1:
        destinations = [output]
    else:
        destinations = [
            output.with_name(f"{output.stem}-{i:02d}.3mf")
            for i in range(1, len(batches) + 1)
        ]

    if not args.force:
        for path in destinations:
            if os.path.lexists(path):
                raise FileExistsError(f"{path} already exists. Use --force to replace it.")

    with tempfile.TemporaryDirectory(prefix=".bambu-plates-", dir=output.parent) as directory, \
            tempfile.TemporaryDirectory(prefix="bambu-presets-") as presets_directory:
        work = Path(directory)
        command = [studio, "--orient", "0"] + profile_arguments(
            studio, args, Path(presets_directory)
        )
        for batch, destination in zip(batches, destinations):
            assembly = work / "plates.json"
            assembly.write_text(
                json.dumps(make_assembly(batch), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            project = work / destination.name
            print(f"Exporting {destination.name} ({len(batch)} plates)", flush=True)
            subprocess.run(
                command + [
                    "--outputdir", str(work),
                    "--load-assemble-list", str(assembly),
                    # Studio prepends --outputdir even to absolute export paths.
                    "--export-3mf", project.name,
                ],
                cwd=work,
                check=True,
            )
            verify_project(project, len(batch))

        for destination in destinations:
            project = work / destination.name
            if args.force:
                project.replace(destination)
            else:
                # Publish atomically without clobbering a file created during export.
                os.link(project, destination)
            print(f"Created {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", nargs="?", type=Path, default=Path(__file__).resolve().parent,
        help="STL directory (default: the directory containing this script)",
    )
    parser.add_argument(
        "-o", "--output", type=Path,
        help="output .3mf path (default: plates.3mf in the STL directory)",
    )
    parser.add_argument("--studio", help="path to the Bambu Studio executable")
    parser.add_argument("--machine", type=Path, help="optional full machine preset JSON")
    parser.add_argument("--process", type=Path, help="optional full process preset JSON")
    parser.add_argument("--filament", type=Path, help="optional full filament preset JSON")
    parser.add_argument("--force", action="store_true", help="replace existing output files")
    args = parser.parse_args()

    profiles = (args.machine, args.process, args.filament)
    if any(profiles) and not all(profiles):
        parser.error("--machine, --process and --filament must be supplied together")

    try:
        directory = args.directory.expanduser().resolve(strict=True)
        models = sorted(
            (file for file in directory.iterdir()
             if file.suffix.lower() == ".stl" and file.is_file()),
            key=lambda file: (unicodedata.normalize("NFC", file.name).casefold(), file.name),
        )
        if not models:
            raise ValueError(f"No STL files found in {directory}.")

        requested = args.output.expanduser() if args.output else directory / "plates.3mf"
        if requested.suffix.lower() != ".3mf":
            raise ValueError("--output must end in .3mf.")
        output = requested.parent.resolve(strict=True) / requested.name

        export_projects(models, output, find_studio(args.studio), args)
    except subprocess.CalledProcessError as error:
        print(f"Error: Bambu Studio exited with status {error.returncode}.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
