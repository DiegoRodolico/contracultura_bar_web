#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

VERSION=1
NOMBRE_DE_VERSION=1.0
HERRAMIENTAS=${HERRAMIENTAS:?carpeta de build-tools}
PLATAFORMA=${PLATAFORMA:?archivo android.jar}
CARPETA_DE_LA_CLAVE=${CARPETA_DE_LA_CLAVE:-$HOME/clave-app-contracultura}
CLAVE=$CARPETA_DE_LA_CLAVE/contracultura.jks
CONTRASENA=$CARPETA_DE_LA_CLAVE/contrasena.txt
ARMADO=$(mktemp -d)
trap 'rm -rf "$ARMADO"' EXIT
mkdir "$ARMADO/generado" "$ARMADO/clases" "$ARMADO/pruebas"

javac --release 11 -d "$ARMADO/pruebas" codigo/bar/contracultura/celular/Direccion*.java pruebas/*.java
java -cp "$ARMADO/pruebas" PruebaDeDirecciones

"$HERRAMIENTAS/aapt2" compile --dir recursos -o "$ARMADO/recursos.zip"
"$HERRAMIENTAS/aapt2" link -I "$PLATAFORMA" --manifest AndroidManifest.xml --java "$ARMADO/generado" \
    --min-sdk-version 26 --target-sdk-version 34 --version-code "$VERSION" --version-name "$NOMBRE_DE_VERSION" \
    -o "$ARMADO/app.apk" "$ARMADO/recursos.zip"
javac -Xlint:all,-options -source 11 -target 11 -classpath "$PLATAFORMA" -d "$ARMADO/clases" \
    $(find codigo "$ARMADO/generado" -name '*.java')
"$HERRAMIENTAS/d8" --release --min-api 26 --lib "$PLATAFORMA" --output "$ARMADO" $(find "$ARMADO/clases" -name '*.class')
(cd "$ARMADO" && zip -q app.apk classes.dex)
"$HERRAMIENTAS/zipalign" -p 4 "$ARMADO/app.apk" "$ARMADO/alineada.apk"
"$HERRAMIENTAS/apksigner" sign --ks "$CLAVE" --ks-pass "file:$CONTRASENA" --v4-signing-enabled false \
    --out ContraculturaBar.apk "$ARMADO/alineada.apk"
"$HERRAMIENTAS/apksigner" verify --verbose ContraculturaBar.apk
