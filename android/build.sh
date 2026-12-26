#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
SDK=${ANDROID_SDK:-/opt/android-sdk}
BUILD_TOOLS="$SDK/build-tools/35.0.0"
ANDROID_JAR="$SDK/platforms/android-35/android.jar"
OUT="$ROOT/out"

if ! command -v java >/dev/null 2>&1; then
  JAVA_HOME=${JAVA_HOME:-/opt/watch/jdk}
  export JAVA_HOME
  PATH="$JAVA_HOME/bin:$PATH"
  export PATH
fi

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex"

"$BUILD_TOOLS/aapt" package -f -m \
  -J "$OUT" \
  -M "$ROOT/AndroidManifest.xml" \
  -S "$ROOT/res" \
  -I "$ANDROID_JAR" \
  -F "$OUT/watch.unsigned.apk"

javac -encoding UTF-8 -source 8 -target 8 \
  -classpath "$ANDROID_JAR" \
  -d "$OUT/classes" \
  "$OUT/ir/watch/app/R.java" \
  "$ROOT/src/ir/watch/app/MainActivity.java"

"$BUILD_TOOLS/d8" --min-api 24 --output "$OUT/dex" $(find "$OUT/classes" -name '*.class')
cd "$OUT/dex"
"$BUILD_TOOLS/aapt" add "$OUT/watch.unsigned.apk" classes.dex
cd "$ROOT"

"$BUILD_TOOLS/zipalign" -f 4 "$OUT/watch.unsigned.apk" "$OUT/watch-aligned.apk"
"$BUILD_TOOLS/apksigner" sign --ks "$ROOT/debug.keystore" --ks-pass pass:android --key-pass pass:android \
  --out "$OUT/Watch.apk" "$OUT/watch-aligned.apk"
echo "$OUT/Watch.apk"
