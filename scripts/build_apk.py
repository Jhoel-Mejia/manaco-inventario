#!/usr/bin/env python3
"""Compilador CLI del paquete Android .apk para MANACO Inventario.

Busca herramientas en ANDROID_HOME, ~/Android/Sdk o .runtime/android-sdk/.
Si no existen herramientas locales, puede descargarlas automáticamente
en .runtime/android-sdk/ (excluido de Git) mediante --setup-sdk.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / ".runtime"
APP_DIR = ROOT / "android-app"
DIST_DIR = ROOT / "dist"
SDK_DIR = RUNTIME / "android-sdk"
KEYSTORE = RUNTIME / "debug.keystore"
OUTPUT_APK = DIST_DIR / "manaco-inventario.apk"

CMDLINE_TOOLS_URL = "https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip"


def find_tool(name, build_tools_dir=None):
    if build_tools_dir and (build_tools_dir / name).exists():
        return str(build_tools_dir / name)
    found = shutil.which(name)
    if found:
        return found
    if SDK_DIR.exists():
        for path in SDK_DIR.glob(f"**/{name}"):
            if os.access(path, os.X_OK):
                return str(path)
    return None


def resolve_sdk():
    candidates = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path.home() / "Android" / "Sdk"),
        str(SDK_DIR),
    ]
    for c in candidates:
        if c and Path(c).exists():
            sdk_path = Path(c)
            # Buscar android.jar
            jars = list(sdk_path.glob("platforms/*/android.jar"))
            # Buscar build-tools
            build_tools = list(sdk_path.glob("build-tools/*"))
            if jars and build_tools:
                latest_jar = sorted(jars)[-1]
                latest_tools = sorted(build_tools)[-1]
                return {
                    "root": sdk_path,
                    "android_jar": str(latest_jar),
                    "build_tools": latest_tools,
                    "aapt2": find_tool("aapt2", latest_tools),
                    "d8": find_tool("d8", latest_tools),
                    "zipalign": find_tool("zipalign", latest_tools),
                    "apksigner": find_tool("apksigner", latest_tools),
                }
    return None


def ensure_debug_keystore():
    RUNTIME.mkdir(exist_ok=True, mode=0o700)
    if not KEYSTORE.exists():
        print("Generando keystore de depuración en .runtime/debug.keystore...")
        cmd = [
            "keytool", "-genkey", "-v",
            "-keystore", str(KEYSTORE),
            "-storepass", "android",
            "-alias", "androiddebugkey",
            "-keypass", "android",
            "-keyalg", "RSA",
            "-keysize", "2048",
            "-validity", "10000",
            "-dname", "CN=Android Debug,O=Android,C=US"
        ]
        subprocess.run(cmd, check=True)
    return KEYSTORE


def setup_sdk():
    SDK_DIR.mkdir(parents=True, exist_ok=True)
    cmdline_zip = RUNTIME / "commandlinetools.zip"
    if not cmdline_zip.exists():
        print(f"Descargando Android Command Line Tools oficiales ({CMDLINE_TOOLS_URL})...")
        urllib.request.urlretrieve(CMDLINE_TOOLS_URL, str(cmdline_zip))

    dest = SDK_DIR / "cmdline-tools" / "latest"
    if not dest.exists():
        print("Extrayendo command-line tools...")
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(str(cmdline_zip), "r") as z:
            for member in z.namelist():
                # Google empaqueta dentro de cmdline-tools/
                rel = member.split("cmdline-tools/", 1)[-1] if "cmdline-tools/" in member else member
                if not rel:
                    continue
                target = dest / rel
                if member.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(member) as src, open(str(target), "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if "bin/" in member:
                        target.chmod(0o755)

    sdkmanager = dest / "bin" / "sdkmanager"
    if not sdkmanager.exists():
        raise SystemExit(f"No se encontró sdkmanager en {sdkmanager}")

    # Corregir bug en el script sh de Google para rutas con espacios ("ING DE CONTROL")
    sdkmanager_content = sdkmanager.read_text()
    if "DEFAULT_JVM_OPTS='-Dcom.android.sdklib.toolsdir=$APP_HOME'" in sdkmanager_content:
        sdkmanager_content = sdkmanager_content.replace(
            "DEFAULT_JVM_OPTS='-Dcom.android.sdklib.toolsdir=$APP_HOME'",
            "DEFAULT_JVM_OPTS='\"-Dcom.android.sdklib.toolsdir=$APP_HOME\"'"
        )
        sdkmanager.write_text(sdkmanager_content)

    print("Instalando Android SDK Platform 34 y Build-Tools 34.0.0...")
    env = {**os.environ, "JAVA_HOME": os.environ.get("JAVA_HOME", "/usr/lib/jvm/jre")}
    # Aceptar licencias automáticamente
    yes_input = ("y\n" * 20).encode()
    subprocess.run([str(sdkmanager), f"--sdk_root={SDK_DIR}", "platforms;android-34", "build-tools;34.0.0"],
                   input=yes_input, env=env, check=True)
    print("Android SDK instalado exitosamente en .runtime/android-sdk/.")


def build_apk():
    DIST_DIR.mkdir(exist_ok=True)
    ensure_debug_keystore()

    sdk = resolve_sdk()
    if not sdk:
        print("\nAviso: No se detectó un Android SDK instalado en el sistema.")
        print("Para instalar las herramientas mínimas en .runtime/android-sdk/, ejecute:")
        print("  uv run scripts/build_apk.py --setup-sdk")
        print("\nO bien defina la variable ANDROID_HOME apuntando a su SDK existente.")
        sys.exit(1)

    print(f"Usando Android SDK: {sdk['root']}")
    print(f"  android.jar: {sdk['android_jar']}")
    print(f"  build-tools: {sdk['build_tools']}")

    build_dir = RUNTIME / "apk_build"
    if build_dir.exists():
        shutil.rmtree(str(build_dir))
    build_dir.mkdir(parents=True, exist_ok=True)

    gen_dir = build_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)

    classes_dir = build_dir / "classes"
    classes_dir.mkdir(parents=True, exist_ok=True)

    res_zip = build_dir / "resources.zip"
    unaligned_apk = build_dir / "unaligned.apk"

    aapt2 = sdk.get("aapt2") or "aapt2"
    d8 = sdk.get("d8") or "d8"

    # 1. Compilar recursos
    print("Compilando recursos Android...")
    res_dir = APP_DIR / "res"
    if res_dir.exists():
        subprocess.run([aapt2, "compile", "--dir", str(res_dir), "-o", str(res_zip)], check=True)
        link_cmd = [
            aapt2, "link",
            "-I", sdk["android_jar"],
            "--manifest", str(APP_DIR / "AndroidManifest.xml"),
            "-o", str(unaligned_apk),
            "--java", str(gen_dir),
            "--auto-add-overlay",
            str(res_zip)
        ]
    else:
        link_cmd = [
            aapt2, "link",
            "-I", sdk["android_jar"],
            "--manifest", str(APP_DIR / "AndroidManifest.xml"),
            "-o", str(unaligned_apk),
            "--java", str(gen_dir),
        ]
    subprocess.run(link_cmd, check=True)

    # 2. Compilar Java
    print("Compilando clases Java...")
    java_files = list(APP_DIR.glob("**/*.java")) + list(gen_dir.glob("**/*.java"))
    javac_cmd = [
        "javac",
        "-source", "8",
        "-target", "8",
        "-cp", sdk["android_jar"],
        "-d", str(classes_dir),
        *[str(f) for f in java_files]
    ]
    subprocess.run(javac_cmd, check=True)

    # 3. Convertir .class a classes.dex
    print("Generando classes.dex con d8...")
    class_files = list(classes_dir.glob("**/*.class"))
    d8_cmd = [
        d8,
        "--min-api", "24",
        "--output", str(build_dir),
        "--lib", sdk["android_jar"],
        *[str(f) for f in class_files]
    ]
    subprocess.run(d8_cmd, check=True)

    # 4. Añadir classes.dex al APK
    print("Empaquetando classes.dex en el archivo .apk...")
    dex_file = build_dir / "classes.dex"
    with zipfile.ZipFile(str(unaligned_apk), "a") as apk:
        apk.write(str(dex_file), arcname="classes.dex")

    # 5. Alinear y Firmar
    print("Firmando .apk con keystore de depuración...")
    zipalign = sdk.get("zipalign")
    aligned_apk = build_dir / "aligned.apk"
    if zipalign:
        subprocess.run([zipalign, "-f", "-p", "4", str(unaligned_apk), str(aligned_apk)], check=True)
        final_unsigned = aligned_apk
    else:
        final_unsigned = unaligned_apk

    apksigner = sdk.get("apksigner")
    if apksigner:
        subprocess.run([
            apksigner, "sign",
            "--ks", str(KEYSTORE),
            "--ks-pass", "pass:android",
            "--ks-key-alias", "androiddebugkey",
            "--key-pass", "pass:android",
            "--out", str(OUTPUT_APK),
            str(final_unsigned)
        ], check=True)
    else:
        # Fallback a jarsigner
        shutil.copyfile(str(final_unsigned), str(OUTPUT_APK))
        subprocess.run([
            "jarsigner",
            "-keystore", str(KEYSTORE),
            "-storepass", "android",
            "-keypass", "android",
            str(OUTPUT_APK),
            "androiddebugkey"
        ], check=True)

    print(f"\n¡Éxito! APK generado correctamente:")
    print(f"  ➜ {OUTPUT_APK}")
    print(f"  Tamaño: {OUTPUT_APK.stat().st_size:,} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-sdk", action="store_true", help="Descarga e instala Android SDK Platform en .runtime/android-sdk/")
    args = parser.parse_args()

    if args.setup_sdk:
        setup_sdk()
    build_apk()


if __name__ == "__main__":
    main()
