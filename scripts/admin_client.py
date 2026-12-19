#!/usr/bin/env python3
"""Start the Open Integration Engine admin client without Java Web Start.

Pulls the client jars from the running engine and launches them on Java 17.
Usage: python3 scripts/admin_client.py
       JAVA_HOME=/path/to/zulu17-fx python3 scripts/admin_client.py   # a Java with JavaFX built in
"""
import os
import platform
import ssl
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urljoin, urlsplit

ENGINE = os.environ.get("ENGINE_URL", "https://127.0.0.1:8443")
CACHE = Path(__file__).resolve().parent.parent / ".admin-client"
TLS = ssl._create_unverified_context()  # engine uses a self-signed cert; local only

# Fallback when the Java in use has no JavaFX (see main()).
FX_VERSION = "17.0.13"
FX_MODULES = ["base", "graphics", "controls", "swing", "media", "web"]


def local(url):
    """Point a URL from the JNLP (which says localhost) at ENGINE."""
    parts = urlsplit(url)
    return ENGINE + parts.path


def get(url):
    with urllib.request.urlopen(local(url), context=TLS) as r:
        return r.read()


def collect(jnlp_url, jars, seen):
    if jnlp_url in seen:
        return None
    seen.add(jnlp_url)
    root = ET.fromstring(get(jnlp_url))
    codebase = root.get("codebase")
    base = codebase.rstrip("/") + "/" if codebase else jnlp_url
    for jar in root.iter("jar"):
        url = urljoin(base, jar.get("href"))
        if url not in jars:
            jars.append(url)
    for ext in root.iter("extension"):
        collect(urljoin(base, ext.get("href")), jars, seen)
    return root


def main():
    jars = []
    root = collect(ENGINE + "/webstart.jnlp", jars, set())
    vm_args = next(e.get("java-vm-args") for e in root.iter("j2se") if e.get("java-vm-args"))

    CACHE.mkdir(exist_ok=True)
    classpath = []
    for url in jars:
        dest = CACHE / urlsplit(url).path.strip("/").replace("/", "__")
        if not dest.exists():
            dest.write_bytes(get(url))
        classpath.append(str(dest))
    # The client needs a Java with JavaFX built in (the project itself uses Zulu 17 FX, see its .sdkmanrc).
    # The engine's openjfx.jar holds JavaFX classes but no native libraries, so on a plain JDK the client
    # fails after login with "No toolkit found". Use JAVA_HOME if it has JavaFX; otherwise fetch the
    # official JavaFX jars for this platform.
    java_home = os.environ.get("JAVA_HOME") or subprocess.check_output(
        ["/usr/libexec/java_home", "-v", "17"], text=True).strip()
    modules = subprocess.run([f"{java_home}/bin/java", "--list-modules"], capture_output=True, text=True).stdout
    if "javafx.graphics" in modules:
        print(f"Using JavaFX built into {java_home}")
    elif platform.system() == "Darwin" and platform.machine() == "arm64":
        print(f"{java_home} has no JavaFX: adding the JavaFX {FX_VERSION} jars for Apple Silicon")
        classpath = [p for p in classpath if not p.endswith("openjfx.jar")]
        for m in FX_MODULES:
            name = f"javafx-{m}-{FX_VERSION}-mac-aarch64.jar"
            dest = CACHE / name
            if not dest.exists():
                url = f"https://repo1.maven.org/maven2/org/openjfx/javafx-{m}/{FX_VERSION}/{name}"
                with urllib.request.urlopen(url) as r:
                    dest.write_bytes(r.read())
            classpath.append(str(dest))
    else:
        print(f"Warning: {java_home} has no JavaFX; the client will likely fail with 'No toolkit found'.")
    print(f"{len(classpath)} jars ready in {CACHE}")

    subprocess.run([
        f"{java_home}/bin/java", "-Xmx512m", *vm_args.split(),
        "-cp", os.pathsep.join(classpath),
        "com.mirth.connect.client.ui.Mirth", ENGINE, root.get("version"),
    ])


if __name__ == "__main__":
    main()
