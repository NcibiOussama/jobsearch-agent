"""Tailored CVs: compile one with LaTeX and upload the PDF to the board (served at /api/cv/<offer id>).

usage:
  ROBOT_KEY=... python3 tools/cv.py build <offer-id>   compiles cv/tailored/cv_<offer-id>.tex and uploads it; prints
                                                        OK (then set the offer's "cvPdf" to "db") or the LaTeX error
  python3 tools/cv.py check                             compiles the base CV(s) in tools/profile/ without uploading:
                                                        run it once early in a run to warm up the LaTeX engine

The engine is tectonic (one program; it downloads itself the first time and fetches the LaTeX packages a CV needs)
or, when tectonic cannot run, pdflatex if it is installed. The CV is compiled in a fresh folder with the profile's
photo (tools/profile/photo.jpg or .png), so \\includegraphics{photo.jpg} works.
"""
import base64
import io
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
PROFILE = ROOT / "tools" / "profile"
TAILORED = ROOT / "cv" / "tailored"
VERSION = "0.15.0"
BASE = f"https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40{VERSION}/tectonic-{VERSION}-"
CACHE = pathlib.Path(os.environ.get("TECTONIC_DIR") or (pathlib.Path(tempfile.gettempdir()) / "tectonic-bin"))


def tectonic():
    """Path to a tectonic binary, downloaded once into CACHE when it is not installed."""
    found = shutil.which("tectonic")
    if found:
        return found
    win = platform.system() == "Windows"
    exe = CACHE / ("tectonic.exe" if win else "tectonic")
    if exe.exists():
        return str(exe)
    if platform.machine().lower() not in ("x86_64", "amd64"):
        return None
    url = BASE + ("x86_64-pc-windows-msvc.zip" if win else "x86_64-unknown-linux-musl.tar.gz")
    try:
        data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "job-search-robot"}), timeout=120).read()
        CACHE.mkdir(parents=True, exist_ok=True)
        if win:
            zipfile.ZipFile(io.BytesIO(data)).extract("tectonic.exe", CACHE)
        else:
            tarfile.open(fileobj=io.BytesIO(data), mode="r:gz").extract("tectonic", CACHE)
            exe.chmod(0o755)
        return str(exe)
    except Exception as e:
        print(f"tectonic could not be downloaded ({type(e).__name__}: {e}); trying pdflatex", file=sys.stderr)
        return None


def compile_tex(tex: str):
    """Returns (pdf bytes, None) or (None, the end of the LaTeX log)."""
    with tempfile.TemporaryDirectory() as d:
        work = pathlib.Path(d)
        (work / "cv.tex").write_text(portable(tex), encoding="utf-8")
        for photo in PROFILE.glob("photo.*"):
            shutil.copy(photo, work / photo.name)
        runs = []
        t = tectonic() if os.environ.get("CV_ENGINE", "") != "pdflatex" else None
        if t:
            runs.append([t, "-X", "compile", "--untrusted", "--keep-logs", "cv.tex"])
        if shutil.which("pdflatex"):
            runs.append(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "cv.tex"])
        if not runs:
            return None, "No LaTeX engine: tectonic could not be downloaded and pdflatex is not installed."
        log = ""
        for cmd in runs:
            try:
                p = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=600)
            except Exception as e:
                log = f"{cmd[0]}: {type(e).__name__}: {e}"
                continue
            pdf = work / "cv.pdf"
            if p.returncode == 0 and pdf.exists():
                return pdf.read_bytes(), None
            log = (p.stdout + "\n" + p.stderr)[-1500:]
        return None, log


GLYPH_LINES = re.compile(r"^[ \t]*\\input\{glyphtounicode\}[^\n]*\n[ \t]*\\pdfgentounicode\s*=\s*1[^\n]*$", re.M)


def portable(tex: str) -> str:
    """tectonic is XeTeX, where the pdfTeX-only text-extraction lines fail. Guard them, so a CV written from an older
    template still compiles with both engines."""
    if r"\ifdefined\pdfgentounicode" in tex:
        return tex
    guarded = "\\ifdefined\\pdfgentounicode\n  \\input{glyphtounicode}\n  \\pdfgentounicode=1\n\\fi"
    return GLYPH_LINES.sub(lambda m: guarded, tex.replace("\r\n", "\n"))


def pages(pdf: bytes) -> int:
    """Pages in a PDF. Engines often compress the page objects into object streams, so read the streams too."""
    data = [pdf]
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        try:
            data.append(zlib.decompressobj().decompress(m.group(1)))
        except zlib.error:
            pass
    return len(re.findall(rb"/Type\s*/Page(?![A-Za-z])", b"\n".join(data)))


def build(offer_id):
    src = TAILORED / f"cv_{offer_id}.tex"
    if not src.exists():
        sys.exit(f"{src} is missing: write the tailored CV first.")
    tex = src.read_text(encoding="utf-8")
    pdf, err = compile_tex(tex)
    if not pdf:
        sys.exit(f"LATEX ERROR for {offer_id}: fix the .tex and run this again.\n{err}")
    n = pages(pdf)
    from db import call  # noqa: E402  (the robot API, with ROBOT_KEY)
    r = call("POST", "/cv", {"items": [{"id": offer_id, "pdf": base64.b64encode(pdf).decode(), "tex": tex}]})
    if r.get("saved") != 1:
        sys.exit(f"UPLOAD REFUSED for {offer_id}: {r}")
    warn = f" WARNING: {n} pages, the CV must fit on one: shorten it and build again." if n > 1 else ""
    print(f"OK: {offer_id} compiled ({len(pdf) // 1024} KB, {n} page{'s' if n != 1 else ''}) and uploaded. Set its \"cvPdf\" to \"db\".{warn}")


def check():
    bases = sorted(PROFILE.glob("cv_*.tex"))
    if not bases:
        sys.exit("No base CV in tools/profile/: run db.py pull (or db.py profile) first.")
    for b in bases:
        pdf, err = compile_tex(b.read_text(encoding="utf-8"))
        if not pdf:
            print(f"{b.name}: LATEX ERROR\n{err}")
            continue
        n = pages(pdf)
        warn = "  WARNING: more than one page, shorten it" if n > 1 else ""
        print(f"{b.name}: OK ({n} page{'s' if n != 1 else ''}){warn}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["build"] and len(a) == 2:
        build(a[1])
    elif a == ["check"]:
        check()
    else:
        sys.exit(__doc__)
