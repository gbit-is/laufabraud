#!/usr/bin/env bash

#ROOT_MM="${ROOT_MM-1.3}"
DETAIL_MM="${DETAIL_MM-0.6}"
EDGE_MM="${EDGE_MM-0.0001}"


echo "$ROOT_MM $DETAIL_MM $EDGE_MM"



set -eu

if [ "$#" -ne 1 ]; then
    printf 'Usage: %s INPUT.svg\n' "${0##*/}" >&2
    exit 2
fi

case "$1" in
    /*) input_file=$1 ;;
    *)  input_file="$PWD/$1" ;;
esac

if [ ! -f "$input_file" ] || [ ! -r "$input_file" ]; then
    printf 'Cannot read input file: %s\n' "$input_file" >&2
    exit 1
fi

case "$input_file" in
    *.[sS][vV][gG]|*.[sS][vV][gG][zZ]) output_file="${input_file%.*}.stl" ;;
    *)
        printf 'Expected an SVG or SVGZ file: %s\n' "$input_file" >&2
        exit 2
        ;;
esac

script_path=${BASH_SOURCE[0]}
case "$script_path" in
    /*) ;;
    *) script_path="$PWD/$script_path" ;;
esac

# Resolve links, including ones installed in a directory on PATH.
while [ -L "$script_path" ]; do
    link_target=$(readlink "$script_path")
    case "$link_target" in
        /*) script_path=$link_target ;;
        *)  script_path="${script_path%/*}/$link_target" ;;
    esac
done

script_dir=$(CDPATH='' cd -P -- "${script_path%/*}" && pwd -P)
stamp_script="$script_dir/laufabraud_stamp.py"
if [ ! -r "$stamp_script" ]; then
    printf 'Cannot find the Blender script beside the wrapper: %s\n' "$stamp_script" >&2
    exit 1
fi

if blender_bin=$(type -P blender); then
    :
elif [ -x /Applications/Blender.app/Contents/MacOS/Blender ]; then
    blender_bin=/Applications/Blender.app/Contents/MacOS/Blender
else
    printf 'Blender was not found on PATH or in /Applications.\n' >&2
    exit 127
fi

exec "$blender_bin" -b --python-exit-code 1 --python "$stamp_script" -- \
    "$input_file" \
    --base-color '#00ff00' \
    --blade-color '#000000' \
    --stl "$output_file" \
    --detail-mm $DETAIL_MM \
    --edge-mm $EDGE_MM



    #--root-mm $ROOT_MM \
