"""Download fonts from the Google Fonts repository, https://github.com/google/fonts.

Each font and its licence are kept in fonts/google/COMMIT/, so a font is only
downloaded once. The repository is pinned to a commit so that builds stay repeatable.
"""
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMMIT = "ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9"  # December 2026
FOLDER = Path(__file__).resolve().parent / "fonts" / "google"
RAW = "https://raw.githubusercontent.com/google/fonts"
LICENCES = {"ofl": ("OFL.txt",), "ufl": ("UFL.txt", "LICENCE.txt"), "apache": ("LICENSE.txt",)}


class FontNotFound(Exception):
    pass


def download(commit, remote, path):
    """Fetch one file, unless it is there already. Return False if the repository doesn't have it."""
    if path.exists() and commit == COMMIT:
        return True
    url = f"{RAW}/{commit}/{urllib.parse.quote(remote)}"
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise FontNotFound(f"Google Fonts answered with an error for {remote}: {error}") from error
    except OSError as error:
        if path.exists():
            print(f"Can't reach Google Fonts, so using the copy of {path.name} from last time")
            return True
        raise FontNotFound(f"Can't download {remote}: {error}") from error
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}.part")  # so that parallel runs don't collide
    partial.write_bytes(data)
    partial.replace(path)
    return True


def list_files(metadata):
    """The family's files, from its METADATA.pb, as [(weight, italic, filename)]."""
    files = []
    for block in re.findall(r"^fonts \{(.*?)^\}", metadata, re.M | re.S):
        fields = dict(re.findall(r'^\s*(\w+): "?(.*?)"?$', block, re.M))
        files.append((int(fields["weight"]), fields["style"] == "italic", fields["filename"]))
    return files


def fetch(family, weight, italic, commit=COMMIT):
    """Download a family's font for this weight and slant. Return its path, which may be a variable font."""
    slug = re.sub(r"[^a-z0-9]", "", family.lower())
    if not slug:
        raise FontNotFound("Give the name of a Google font, such as 'Cascadia Code'")
    if not re.fullmatch(r"[\w.-]+", commit) or commit.startswith("."):
        raise FontNotFound(f"'{commit}' isn't a commit or branch name")
    folder = FOLDER / commit[:12] / slug
    for licence, licence_files in LICENCES.items():
        if download(commit, f"{licence}/{slug}/METADATA.pb", folder / "METADATA.pb"):
            break
    else:
        raise FontNotFound(f"Google Fonts has no family called '{family}'. See https://fonts.google.com")
    # The cached METADATA.pb matches any licence folder, so read the real one from it.
    metadata = (folder / "METADATA.pb").read_text(encoding="utf-8")
    declared = re.search(r'^license: "(\w+)"', metadata, re.M)
    licence = {"APACHE2": "apache"}.get(declared[1], declared[1].lower()) if declared else licence
    licence_files = LICENCES.get(licence, ())

    files = list_files(metadata)
    for file_weight, file_italic, name in files:
        # A variable font is listed once, under its default weight.
        if file_italic == italic and (file_weight == weight or "[" in name):
            break
    else:
        have = ", ".join(sorted({f"{w}{' italic' if i else ''}" for w, i, _ in files}))
        raise FontNotFound(f"{family} doesn't come in weight {weight}{' italic' if italic else ''}. It has: {have}")
    path = folder / Path(name).name
    if not path.exists():
        print(f"Downloading {name} from Google Fonts")
    if not download(commit, f"{licence}/{slug}/{name}", path):
        raise FontNotFound(f"Google Fonts lists {name}, but the file isn't there")
    if not any([download(commit, f"{licence}/{slug}/{text}", folder / text) for text in licence_files]):
        print(f"Warning: no licence file was found for {family}")
    return path
