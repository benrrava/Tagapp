#!/usr/bin/env bash
# Usage: ./converter.sh [folder]
#
# Converts every sound file in the folder (mp3, wav, m4a, aac, flac, opus, 3gp, wma, aiff) into .ogg (Vorbis)
# and deletes the old file once its .ogg has been written and checked. Files that are already .ogg are left alone.
# Old chunker output (every *.chunks folder in the folder) is deleted too: the game no longer uses chunks.
#
# Folder: the one you pass. With no argument it is the current folder ./ (or ./tracks, if ./ has no sound files
# and a tracks folder exists). Not recursive. Needs ffmpeg.
#
#   QUALITY=5 ./converter.sh      Vorbis quality 0-10 (default 5, about 160 kbps; 4 is smaller, 7 is bigger)
set -u
QUALITY="${QUALITY:-5}"
EXTS="mp3 wav m4a aac flac opus 3gp wma aiff aif"

for tool in ffmpeg ffprobe; do
  command -v "$tool" >/dev/null 2>&1 || { echo "$tool not found. Install ffmpeg first." >&2; exit 1; }
done

shopt -s nullglob nocaseglob

find_sounds() {  # prints the convertible files of folder $1
  local d="$1" e f
  for e in $EXTS; do
    for f in "$d"/*."$e"; do [ -f "$f" ] && printf '%s\n' "$f"; done
  done | sort
}

DIR="${1:-.}"
if [ -z "${1:-}" ] && [ -z "$(find_sounds "$DIR")" ] && [ -d ./tracks ]; then
  DIR=./tracks
fi
[ -d "$DIR" ] || { echo "Folder not found: $DIR" >&2; exit 1; }

done_n=0; skipped=0; failed=0
while IFS= read -r f; do
  [ -n "$f" ] || continue
  base="${f%.*}"
  out="$base.ogg"
  if [ -e "$out" ]; then
    echo "skip   $f ($out already exists - not overwriting; delete one of them)"; skipped=$((skipped + 1)); continue
  fi
  tmp="$base.converting.ogg"
  # -vn: drop cover art, -map_metadata -1: drop tags, -ac/-ar untouched: same channels and sample rate as the source
  if ffmpeg -nostdin -loglevel error -y -i "$f" -vn -map 0:a:0 -map_metadata -1 -c:a libvorbis -q:a "$QUALITY" -f ogg "$tmp" \
      && [ -s "$tmp" ] \
      && dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$tmp" 2>/dev/null | head -n1) \
      && [ -n "$dur" ] && awk -v d="$dur" 'BEGIN { exit !(d > 0) }'; then
    mv -f "$tmp" "$out"
    rm -f -- "$f"
    rm -rf -- "$base.chunks"
    echo "done   $f -> $out (${dur%.*}s)"; done_n=$((done_n + 1))
  else
    rm -f -- "$tmp"
    echo "FAILED $f (original kept)" >&2; failed=$((failed + 1))
  fi
done < <(find_sounds "$DIR")

# chunk folders of songs that were already .ogg (made by the old chunker)
for c in "$DIR"/*.chunks; do
  [ -d "$c" ] && rm -rf -- "$c" && echo "removed $c (old chunks)"
done

echo "converted: $done_n, skipped: $skipped, failed: $failed  (folder: $DIR)"
[ "$failed" -eq 0 ]
