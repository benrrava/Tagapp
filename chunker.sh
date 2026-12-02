#!/usr/bin/env bash
# Usage: ./chunker.sh [folder] [chunk_seconds]     (defaults: ./tracks and 10)
#
# Splits every song in the folder into short mp3 chunks, in a folder next to it:
#     tracks/lastman.mp3  ->  tracks/lastman.chunks/000.mp3, 001.mp3, ...
# The game (service/main.py) then starts the song from the first short chunk, which opens almost
# instantly, and opens the following chunks in the background while it plays.
# The original song file is kept (the song picker and the preview button still use it).
# Songs shorter than twice the chunk length (under 20 s by default) stay whole. Existing .chunks folders are skipped
# (delete the folder, or run with FORCE=1, to redo a song).
set -u
cd "$(dirname "$0")"
DIR="${1:-tracks}"
LEN="${2:-10}"

for tool in ffmpeg ffprobe; do
  command -v "$tool" >/dev/null 2>&1 || { echo "$tool not found. Install ffmpeg first." >&2; exit 1; }
done
[ -d "$DIR" ] || { echo "Folder not found: $DIR" >&2; exit 1; }

shopt -s nullglob nocaseglob
made=0; skipped=0; failed=0
for f in "$DIR"/*.mp3 "$DIR"/*.ogg "$DIR"/*.wav "$DIR"/*.flac "$DIR"/*.aac "$DIR"/*.opus; do
  out="${f%.*}.chunks"
  dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f" 2>/dev/null | head -n1)
  n=$(awk -v d="${dur:-0}" -v l="$LEN" 'BEGIN { print int(d / l) }')
  if [ -d "$out" ] && [ "${FORCE:-0}" != "1" ]; then
    echo "skip   $f (already has $out)"; skipped=$((skipped + 1)); continue
  fi
  if [ "$n" -lt 2 ]; then
    echo "skip   $f (${dur:-?}s is short enough already)"; skipped=$((skipped + 1)); continue
  fi
  rm -rf "$out"; mkdir -p "$out"
  ok=1
  for ((i = 0; i < n; i++)); do
    start=$((i * LEN))
    name=$(printf "%s/%03d.mp3" "$out" "$i")
    if [ "$i" -eq $((n - 1)) ]; then tlen=(); else tlen=(-t "$LEN"); fi   # the last chunk runs to the end
    # -ss after -i = sample-accurate cut; same codec/rate for every chunk so they join seamlessly
    if ! ffmpeg -nostdin -loglevel error -y -i "$f" -ss "$start" "${tlen[@]}" -vn -c:a libmp3lame -b:a 128k "$name" \
        || [ ! -s "$name" ]; then
      ok=0; break
    fi
  done
  if [ "$ok" -eq 1 ]; then
    echo "done   $f -> $out ($n chunks of ~${LEN}s)"; made=$((made + 1))
  else
    rm -rf "$out"; echo "FAILED $f" >&2; failed=$((failed + 1))
  fi
done

echo "chunked: $made, skipped: $skipped, failed: $failed"
[ "$failed" -eq 0 ]
