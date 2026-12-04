#!/bin/bash
# Construit PluginSync.app (Apple Silicon + Intel) et l'installe dans Applications.
#
#   ./build-app.sh            construit + installe + ouvre
#   INSTALL=0 ./build-app.sh  construit seulement (dans app/build/)
#
# Prérequis : les outils de ligne de commande d'Apple (xcode-select --install).
set -euo pipefail
cd "$(dirname "$0")"

if ! xcode-select -p >/dev/null 2>&1; then
  echo "Il faut d'abord les outils de ligne de commande d'Apple : une fenêtre d'installation va s'ouvrir."
  echo "Relance ce script une fois l'installation terminée."
  xcode-select --install || true
  exit 1
fi

BUILD="build"
APP="$BUILD/PluginSync.app"
rm -rf "$BUILD"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "→ Compilation…"
for arch in arm64 x86_64; do
  swiftc -O -target "$arch-apple-macos12.0" -o "$BUILD/PluginSync-$arch" main.swift
done
lipo -create -output "$APP/Contents/MacOS/PluginSync" "$BUILD"/PluginSync-arm64 "$BUILD"/PluginSync-x86_64

echo "→ Assemblage…"
cp Info.plist "$APP/Contents/Info.plist"
cp ../pluginsync.py "$APP/Contents/Resources/pluginsync.py"
printf 'APPL????' > "$APP/Contents/PkgInfo"

ICONSET="$BUILD/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z $d $d icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

plutil -lint "$APP/Contents/Info.plist" >/dev/null
codesign --force --sign - "$APP"   # signature locale (ad hoc)
echo "✓ $APP construit."

if [ "${INSTALL:-1}" = "1" ]; then
  DEST="/Applications"
  [ -w "$DEST" ] || DEST="$HOME/Applications"
  mkdir -p "$DEST"
  pkill -f "PluginSync.app/Contents/MacOS/PluginSync" 2>/dev/null || true
  rm -rf "$DEST/PluginSync.app"
  ditto "$APP" "$DEST/PluginSync.app"
  echo "✓ Installé dans $DEST/PluginSync.app"
  open "$DEST/PluginSync.app"
fi
