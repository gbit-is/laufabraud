#!/usr/bin/env bash

cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1

LETTERS=(A Á B D Ð E É F G H I Í J K L M N O Ó P R S T U Ú V X Y Ý Þ Æ Ö)
SIZE_MM=200
CAP_HEIGHT=116
SPAN=12
DEPTH=6
PITCH=8.7
GAP=3.7
STROKE_WIDTH=1.3

mkdir -p ../svg/letters || exit 1

for LETTER in "${LETTERS[@]}"; do
    svg="../svg/letters/$LETTER.svg"

    python3 chevron_letters.py "$LETTER" --mirror \
        --diameter "$SIZE_MM" --cap-height "$CAP_HEIGHT" \
        --span "$SPAN" --depth "$DEPTH" --pitch "$PITCH" \
        --gap "$GAP" --stroke-width "$STROKE_WIDTH" \
        -o "$svg" || { echo "Unable to generate SVG for $LETTER" >&2; continue; }

    SIZE_MM="$SIZE_MM" ./wrapper.sh "$svg" \
        || { echo "Unable to generate STL for $LETTER" >&2; continue; }

    echo "Finished $LETTER"
done
