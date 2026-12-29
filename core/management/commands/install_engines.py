"""Provision ORR and GraphHopper entirely inside the project.

Everything lives under <project>/engines/:

    engines/orr/          railway_routing-1.1.jar, config.yml, graph-cache-*, staging/, logs/
    engines/graphhopper/  graphhopper-web-11.1.jar, config.yml, graph-cache-*, staging/, logs/

Binary sources, in order of preference:
  1. Already installed in engines/<slug>/ (nothing to do)
  2. Copy from the legacy install (/root/OpenRailRouting, /root/GraphHopper)
     unless --no-legacy is given (migrates jar + config + custom models)
  3. GraphHopper: download the release jar from GitHub
     ORR: build from source (git clone + mvn package) if maven is available

Configs are copied from the legacy install when available; otherwise a
sensible template is written from deploy/engine_templates/.
"""
import os
import shutil
import subprocess

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

BASE_DIR = settings.BASE_DIR
ENGINES_DIR = os.path.join(BASE_DIR, "engines")
TEMPLATES_DIR = os.path.join(BASE_DIR, "deploy", "engine_templates")

GH_RELEASE_URL = (
    "https://github.com/graphhopper/graphhopper/releases/download/"
    "11.1/graphhopper-web-11.1.jar"
)
ORR_REPO = "https://github.com/geofabrik/OpenRailRouting.git"

ENGINES = {
    "orr": {
        "jar": "railway_routing-1.1.jar",
        "legacy_dir": "/root/OpenRailRouting",
        "legacy_jar_glob": "railway_routing-*.jar",
    },
    "graphhopper": {
        "jar": "graphhopper-web-11.1.jar",
        "legacy_dir": "/root/GraphHopper",
        "legacy_jar_glob": "graphhopper-web-*.jar",
    },
}


def _find_legacy_jar(legacy_dir, glob_pattern):
    d = os.path.join(legacy_dir, "target")
    for base in (legacy_dir, d):
        if not os.path.isdir(base):
            continue
        import glob as _glob

        matches = sorted(_glob.glob(os.path.join(base, glob_pattern)))
        if matches:
            return matches[-1]  # newest version
    return None


class Command(BaseCommand):
    help = "Install ORR + GraphHopper binaries and configs into <project>/engines/."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-legacy",
            action="store_true",
            help="Do not reuse jars/configs from /root/OpenRailRouting or /root/GraphHopper.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-download / re-copy binaries even if a jar already exists.",
        )
        parser.add_argument(
            "--orr-jar",
            type=str,
            default=None,
            help="Path to a locally built railway_routing jar to install.",
        )

    def handle(self, *args, **options):
        no_legacy = options["no_legacy"]
        force = options["force"]
        orr_jar_override = options["orr_jar"]

        self._warn_java()
        errors = []
        for slug, spec in ENGINES.items():
            d = os.path.join(ENGINES_DIR, slug)
            for sub in ("staging", "logs"):
                os.makedirs(os.path.join(d, sub), exist_ok=True)
            jar_path = os.path.join(d, spec["jar"])
            config_path = os.path.join(d, "config.yml")

            self.stdout.write(f"\n==> Engine '{slug}' ({d})")

            try:
                # --- binary -------------------------------------------------
                if os.path.exists(jar_path) and not force:
                    self.stdout.write(self.style.SUCCESS(f"  jar already present: {jar_path}"))
                elif orr_jar_override and slug == "orr":
                    shutil.copy(orr_jar_override, jar_path)
                    self.stdout.write(self.style.SUCCESS(f"  installed jar from {orr_jar_override}"))
                elif not no_legacy and os.path.isdir(spec["legacy_dir"]):
                    legacy_jar = _find_legacy_jar(spec["legacy_dir"], spec["legacy_jar_glob"])
                    if legacy_jar:
                        shutil.copy(legacy_jar, jar_path)
                        self.stdout.write(self.style.SUCCESS(f"  copied legacy jar {legacy_jar} -> {jar_path}"))
                    else:
                        self.stdout.write(self.style.WARNING(
                            f"  no jar found in legacy dir {spec['legacy_dir']}"))
                        raise CommandError(f"no jar in {spec['legacy_dir']}")
                elif slug == "graphhopper":
                    self._download_gh_jar(jar_path)
                elif slug == "orr":
                    built = self._build_orr(d)
                    if not built:
                        raise CommandError(
                            "no legacy jar found and source build failed. Install "
                            "maven (apt install maven) and retry, or pass "
                            "--orr-jar /path/to/railway_routing-1.1.jar."
                        )
                else:
                    raise CommandError("no legacy dir and no download source.")

                # --- config -------------------------------------------------
                legacy_config = os.path.join(spec["legacy_dir"], "config.yml")
                if os.path.exists(config_path) and not force:
                    self.stdout.write(self.style.SUCCESS(f"  config already present: {config_path}"))
                elif not no_legacy and os.path.exists(legacy_config):
                    shutil.copy(legacy_config, config_path)
                    self.stdout.write(self.style.SUCCESS(f"  copied legacy config -> {config_path}"))
                    self._copy_legacy_assets(spec["legacy_dir"], d)
                else:
                    tpl = os.path.join(TEMPLATES_DIR, f"{slug}-config.yml")
                    shutil.copy(tpl, config_path)
                    self.stdout.write(self.style.SUCCESS(f"  wrote template config -> {config_path}"))
                    self.stdout.write(self.style.WARNING(
                        "  NOTE: template config written — review profiles/encoded values!"))
            except CommandError as exc:
                errors.append(f"{slug}: {exc}")
                self.stdout.write(self.style.ERROR(f"  FAILED: {exc}"))

        self.stdout.write("\n==> Now run:  python manage.py seed_engines")
        self.stdout.write("==> Queue the first graph import from the Django admin.")
        if errors:
            raise CommandError("Some engines could not be installed:\n  " + "\n  ".join(errors))

    # ------------------------------------------------------------------
    def _warn_java(self):
        try:
            out = subprocess.run(
                ["java", "-version"], capture_output=True, text=True, timeout=30
            )
            first = (out.stderr or out.stdout).splitlines()[0] if (out.stderr or out.stdout) else "?"
            self.stdout.write(f"==> Java: {first}")
        except (OSError, subprocess.TimeoutExpired):
            self.stdout.write(self.style.WARNING(
                "Java not found — engines need it to run:  "
                "apt install -y openjdk-21-jre-headless"))

    def _download_gh_jar(self, jar_path):
        import requests as _requests

        self.stdout.write(f"  downloading {GH_RELEASE_URL} …")
        try:
            with _requests.get(GH_RELEASE_URL, stream=True, timeout=(30, 300), allow_redirects=True) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length", 0)) / 1024 / 1024
                self.stdout.write(f"  size: {total:.1f} MB")
                tmp = jar_path + ".part"
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        fh.write(chunk)
                os.replace(tmp, jar_path)
            self.stdout.write(self.style.SUCCESS(f"  installed {jar_path}"))
        except _requests.RequestException as exc:
            raise CommandError(f"GraphHopper jar download failed: {exc}")

    def _build_orr(self, engine_dir):
        git = shutil.which("git")
        mvn = shutil.which("mvn")
        if not git or not mvn:
            self.stdout.write(self.style.WARNING(
                "  git/maven not available — cannot build ORR from source "
                "(apt install -y git maven openjdk-21-jdk-headless)"))
            return False
        src = os.path.join(engine_dir, "src")
        if not os.path.isdir(src):
            self.stdout.write(f"  cloning {ORR_REPO} …")
            subprocess.run([git, "clone", "--depth", "1", ORR_REPO, src], check=True)
        self.stdout.write("  building ORR with maven (this can take minutes) …")
        subprocess.run(
            [mvn, "-q", "-DskipTests", "package"],
            cwd=src, check=True, timeout=3600,
        )
        import glob as _glob

        jars = sorted(_glob.glob(os.path.join(src, "target", "railway_routing-*.jar")))
        if not jars:
            self.stdout.write(self.style.WARNING("  maven produced no jar?"))
            return False
        shutil.copy(jars[-1], os.path.join(engine_dir, ENGINES["orr"]["jar"]))
        self.stdout.write(self.style.SUCCESS(f"  installed {jars[-1]}"))
        return True

    def _copy_legacy_assets(self, legacy_dir, dest):
        """Copy custom model JSONs the legacy config may reference."""
        import glob as _glob

        for pattern in ("*.json", "custom_models"):
            for path in _glob.glob(os.path.join(legacy_dir, pattern)):
                target = os.path.join(dest, os.path.basename(path))
                if os.path.isdir(path):
                    if not os.path.isdir(target):
                        shutil.copytree(path, target)
                        self.stdout.write(f"  copied directory {path} -> {target}")
                elif os.path.isfile(path) and not os.path.exists(target):
                    shutil.copy(path, target)
                    self.stdout.write(f"  copied asset {path} -> {target}")
