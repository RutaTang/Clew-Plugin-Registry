#!/usr/bin/env python3
"""Check the registry's entries, and make the index Clew reads.

    registry.py entry <plugins/id.toml>
        Check one entry. What an author runs before opening a pull request.

    registry.py check --base <dir> --head <dir> --author <login> --owner <login>
                      [--summary <file>]
        Check the entries a pull request changes: `base` is the registry
        without it, `head` the registry with it.

    registry.py index --plugins <dir> --out <file> [--previous <file>]
        Write index.json from every entry.

A plugin's file is downloaded and read, never run. What is listed of it is what
its plugin.toml says, which the file carries: reading it takes no Clew, so a
plugin made for a Clew to come is listed like any other. Whether the file loads,
and whether its code keeps to the permissions its plugin.toml lists, Clew finds
out for itself before it installs one, and refuses it if not.

Everything a pull request brings is data here, and is checked by the registry's
own copy of this script, not by the pull request's.
"""

import argparse
import hashlib
import json
import pathlib
import re
import sys
import tomllib
import urllib.request

# The version of index.json's layout. Fields may be added to a format; one
# that changes meaning or goes away takes a new number.
FORMAT = 1

# The largest plugin Clew reads (`MAX_PLUGIN_BYTES` in clew-plugin).
MAX_PLUGIN_BYTES = 32 * 1024 * 1024
MAX_ENTRY_BYTES = 4 * 1024

FIELDS = {
    "repo": str,
    "version": str,
    "download": str,
    "sha256": str,
    "maintainers": list,
}

REPO = re.compile(r"https://github\.com/[A-Za-z0-9-]{1,39}/(?!\.\.?$)[A-Za-z0-9._-]{1,100}")
# A release's tag and its file. No escapes, no `..`, no second slash.
RELEASED = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*/[A-Za-z0-9][A-Za-z0-9._+-]*\.wasm")
SHA256 = re.compile(r"[0-9a-f]{64}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")

# How a file of a WebAssembly component begins.
COMPONENT = b"\0asm\x0d\0\x01\0"
# The sections of one that are read: those of no meaning to WebAssembly, among
# them the plugin's, and the names of what it imports and exports.
CUSTOM, IMPORTS, EXPORTS = 0, 10, 11
# The section that holds a plugin's plugin.toml.
SECTION = b"clew:plugin"
# What a plugin exports, and at which version of the plugin API.
API = re.compile(rb"clew:plugin/[a-z0-9-]+@([0-9]+\.[0-9]+)\.[0-9]+")

# What Clew takes from the index, and leaves an entry out for
# (`Listing::is_well_formed` in clew-plugin).
ID = re.compile(r"(?=.{3,40}$)[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(?=.{1,40}$)(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
PERMISSION = re.compile(r"[a-z][a-z-]{0,39}")
HOST = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")


class Refused(Exception):
    """Why an entry is not taken, in words its author can act on."""


def read_entry(path):
    """The entry at `path`, its fields checked for their form alone."""
    if path.is_symlink() or not path.is_file():
        raise Refused("it is not a plain file")
    if path.stat().st_size > MAX_ENTRY_BYTES:
        raise Refused(f"it is larger than {MAX_ENTRY_BYTES} bytes")
    try:
        entry = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise Refused(f"it is not TOML: {e}") from None

    for field in entry:
        if field not in FIELDS:
            raise Refused(f'"{field}" is not a field of an entry')
    for field, kind in FIELDS.items():
        if field not in entry:
            raise Refused(f'it has no "{field}"')
        if not isinstance(entry[field], kind):
            raise Refused(f'"{field}" is not a {"list" if kind is list else "string"}')

    repo = entry["repo"]
    if not REPO.fullmatch(repo) or repo.endswith(".git"):
        raise Refused('"repo" is not a GitHub repository, as https://github.com/you/your-plugin')
    prefix = f"{repo}/releases/download/"
    download = entry["download"]
    if not download.startswith(prefix) or not RELEASED.fullmatch(download[len(prefix) :]):
        raise Refused(f'"download" is not a .wasm file of a release of "repo", as {prefix}v1.0.0/your-plugin.wasm')
    if not SHA256.fullmatch(entry["sha256"]):
        raise Refused('"sha256" is not 64 lowercase hex digits')
    maintainers = entry["maintainers"]
    if not maintainers:
        raise Refused('"maintainers" names nobody')
    for login in maintainers:
        if not isinstance(login, str) or not LOGIN.fullmatch(login):
            raise Refused(f'"maintainers": {login!r} is not a GitHub login')
    return entry


def download(url):
    """The bytes at `url`, refused when longer than a plugin may be."""
    request = urllib.request.Request(url, headers={"User-Agent": "clew-plugin-registry"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read(MAX_PLUGIN_BYTES + 1)
    except OSError as e:
        raise Refused(f"its file could not be downloaded: {e}") from None
    if len(data) > MAX_PLUGIN_BYTES:
        raise Refused(f"its file is larger than {MAX_PLUGIN_BYTES // (1024 * 1024)} MB")
    return data


def number_at(data, at):
    """The number written at `at` (LEB128, as WebAssembly writes one), and where
    it ends."""
    value = 0
    for shift in range(0, 35, 7):
        if at >= len(data):
            break
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
    raise Refused("its file is damaged")


def sections_of(data):
    """The sections at the top of the component `data`: the kind and the bytes of
    each. One inside another is part of its bytes."""
    at = len(COMPONENT)
    while at < len(data):
        kind = data[at]
        size, start = number_at(data, at + 1)
        at = start + size
        if at > len(data):
            raise Refused("its file is damaged")
        yield kind, data[start:at]


def one_of(table, field, kind, fallback=None):
    """`field` of `table`, which is a `kind`; `fallback` where it is left out."""
    value = table.get(field, fallback)
    if not isinstance(value, kind):
        raise Refused(f'its plugin.toml: "{field}" is missing or is not what it should be')
    return value


def line_of(table, field, most):
    """`field` of `table`: one line of words, `most` characters long at most."""
    line = one_of(table, field, str)
    if not line.strip() or len(line) > most or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in line):
        raise Refused(f'its plugin.toml: "{field}" is not one line of {most} characters at most')
    return line


def named(table, kind):
    """What a plugin adds of one `kind` (`command`), each with its title."""
    listed = []
    for one in one_of(table, kind, list, []):
        if not isinstance(one, dict):
            raise Refused(f"its plugin.toml: a [[{kind}]] is not a table")
        words = one_of(one, "translations", dict, {})
        listed.append({
            "id": one_of(one, "id", str),
            "title": line_of(one, "title", 60),
            "translations": {lang: line_of(words, lang, 60) for lang in sorted(words)},
        })
    return listed


def translated(plugin):
    """The plugin's name and description in other languages, by code."""
    languages = one_of(plugin, "translations", dict, {})
    return {
        lang: {
            field: line_of(one_of(languages, lang, dict), field, most)
            for field, most in (("name", 60), ("description", 300))
            if field in one_of(languages, lang, dict)
        }
        for lang in sorted(languages)
    }


def hosts_of(table):
    """The hosts the plugin connects to, and `*` for a server whose address its
    user gives."""
    hosts = []
    for one in one_of(table, "connection", list, []):
        if not isinstance(one, dict):
            raise Refused("its plugin.toml: a [[connection]] is not a table")
        address = one_of(one, "address", str, "")
        host = address.removeprefix("https://") if address else "*"
        if address and (host == address or not HOST.fullmatch(host)):
            raise Refused(f"its plugin.toml: {address[:200]!r} is not https:// and the name of a host")
        if host not in hosts:
            hosts.append(host)
    return hosts


def inspect(data):
    """What the plugin's file `data` says of itself, as the index lists it."""
    if not data.startswith(COMPONENT):
        raise Refused("its file is not a plugin")
    manifests, versions = [], set()
    for kind, body in sections_of(data):
        if kind == CUSTOM:
            size, start = number_at(body, 0)
            if body[start : start + size] == SECTION:
                manifests.append(body[start + size :])
        elif kind in (IMPORTS, EXPORTS):
            versions |= {found.decode() for found in API.findall(body)}
    if len(manifests) != 1:
        raise Refused(f"its file is not a plugin: it carries {len(manifests) or 'no'} plugin.toml")
    if len(versions) != 1:
        raise Refused("its file is not a plugin Clew built: it does not say which plugin API it is for")
    try:
        table = tomllib.loads(manifests[0].decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise Refused(f"its plugin.toml cannot be read: {e}") from None

    plugin = one_of(table, "plugin", dict)
    for field, form in (("id", ID), ("version", VERSION)):
        if not form.fullmatch(one_of(plugin, field, str)):
            raise Refused(f'its plugin.toml: {plugin[field][:80]!r} is no "{field}"')
    permissions = one_of(plugin, "permissions", list, [])
    for permission in permissions:
        if not isinstance(permission, str) or not PERMISSION.fullmatch(permission):
            raise Refused('its plugin.toml: "permissions" is not a list of their names')
    return {
        "id": plugin["id"],
        "name": line_of(plugin, "name", 60),
        "version": plugin["version"],
        "description": line_of(plugin, "description", 300),
        "translations": translated(plugin),
        "permissions": permissions,
        "connects": hosts_of(table),
        "api": versions.pop(),
        "commands": named(table, "command"),
        "graphs": named(table, "graph"),
        "views": named(table, "view"),
    }


def read_plugin(name, entry, fetch):
    """What the entry `name` lists, read from its file and held against it."""
    data = fetch(entry["download"])
    digest = hashlib.sha256(data).hexdigest()
    if digest != entry["sha256"]:
        raise Refused(f'its file\'s SHA-256 is {digest}, not the "sha256" listed')
    said = inspect(data)
    if said["id"] != name:
        raise Refused(f'its file is the plugin "{said["id"]}", so the entry is plugins/{said["id"]}.toml')
    if said["version"] != entry["version"]:
        raise Refused(f'its file is version {said["version"]}, not the "version" listed')
    return {
        **said,
        "repo": entry["repo"],
        "download": entry["download"],
        "sha256": digest,
        "size": len(data),
    }


def version_key(version):
    """Orders versions as Clew does (`version_order` in clew-plugin)."""
    version = version.split("+", 1)[0]
    core, _, pre = version.partition("-")
    # A pre-release stands before its release. Two of them are ordered part by
    # part, a number by its value (beta.9 before beta.10) and before a word.
    parts = [(0, int(p), "") if re.fullmatch("[0-9]+", p) else (1, 0, p) for p in pre.split(".")]
    return ([int(n) for n in core.split(".")], pre == "", parts)


def entries_in(folder):
    """The files of `folder`, by name: an entry each, but for hidden ones."""
    if not folder.is_dir():
        return {}
    return {p.name: p for p in sorted(folder.iterdir()) if not p.name.startswith(".")}


def same(a, b):
    """Whether two entries are one, byte for byte."""
    plain = all(p.is_file() and not p.is_symlink() for p in (a, b))
    return plain and a.read_bytes() == b.read_bytes()


def check_change(name, old, new, author, owner, fetch):
    """Check the entry `name` going from the file `old` to `new` (either may
    be None), sent by `author`. What it lists now, and what a reviewer should
    look at."""
    before = read_entry(old) if old else None
    after = read_entry(new) if new else None

    # Who may change an entry is said by the one already there, so nobody
    # gives themselves one by listing themselves in it.
    may = {login.lower() for login in (before or after)["maintainers"]}
    if author.lower() not in may | {owner.lower()}:
        raise Refused(
            f"{author} is not one of its maintainers ({', '.join((before or after)['maintainers'])})"
        )
    if after is None:
        return None, ["removed"]

    plugin = read_plugin(name, after, fetch)
    notes = []
    if before is None:
        notes.append("new plugin")
        if after["repo"].split("/")[3].lower() != author.lower():
            notes.append(f"{author} is not the account its repository is in")
    else:
        if after["sha256"] != before["sha256"]:
            if version_key(after["version"]) <= version_key(before["version"]):
                raise Refused(
                    f'its file changed but its version did not go up ({before["version"]} to {after["version"]})'
                )
            notes.append(f'{before["version"]} to {after["version"]}')
        if after["repo"] != before["repo"]:
            notes.append(f'repository changed, from {before["repo"]}')
        if after["maintainers"] != before["maintainers"]:
            notes.append(f'maintainers changed, from {", ".join(before["maintainers"])}')
    return plugin, notes


def connects_of(plugin):
    """What a plugin connects to, in words: its hosts, and `*` as the server
    its user gives the address of."""
    hosts = plugin.get("connects", [])
    return ", ".join("the user's own server" if host == "*" else host for host in hosts)


def summary_of(name, plugin, notes):
    """What a reviewer reads of an entry, as Markdown. The plugin's own words
    stay inside a code block: they are its author's."""
    lines = [f"### {name}", "", *(f"- {note}" for note in notes), ""]
    if plugin:
        adds = [
            f'{kind[:-1]}: {item["title"]}'
            for kind in ("commands", "graphs", "views")
            for item in plugin[kind]
        ]
        shown = [
            f'{plugin["name"]} {plugin["version"]}, plugin API {plugin["api"]}, {plugin["size"]} bytes',
            plugin["description"],
            f'permissions: {", ".join(plugin["permissions"]) or "none"}',
            *[f"connects to: {connects}" for connects in [connects_of(plugin)] if connects],
            *adds,
            plugin["repo"],
            plugin["download"],
        ]
        lines += ["~~~~~~text", *shown, "~~~~~~", ""]
    return "\n".join(lines)


def check(base, head, author, owner, fetch):
    """Check every entry that differs between `base` and `head`. The summary,
    and what is wrong."""
    olds, news = entries_in(base / "plugins"), entries_in(head / "plugins")
    summaries, problems = [], []
    for file in sorted(olds.keys() | news.keys()):
        old, new = olds.get(file), news.get(file)
        if old and new and same(old, new):
            continue
        try:
            name = file.removesuffix(".toml")
            if name == file:
                raise Refused("plugins/ holds entries only, one <plugin id>.toml each")
            plugin, notes = check_change(name, old, new, author, owner, fetch)
            summaries.append(summary_of(name, plugin, notes))
        except Refused as e:
            problems.append(f"plugins/{file}: {e}")
    return summaries, problems


def index(plugins, previous, fetch):
    """index.json's content. An entry `previous` has already read from the
    same file is taken from it, so a plugin whose file went away since does
    not stop the others."""
    known = {}
    if previous.get("format") == FORMAT:
        known = {p["id"]: p for p in previous["plugins"]}
    listed = []
    for file, path in entries_in(plugins).items():
        name = file.removesuffix(".toml")
        try:
            entry = read_entry(path)
            old = known.get(name)
            if old and all(old[k] == entry[k] for k in ("sha256", "download", "repo")):
                listed.append(old)
            else:
                listed.append(read_plugin(name, entry, fetch))
        except Refused as e:
            raise Refused(f"plugins/{file}: {e}") from None
    return {"format": FORMAT, "plugins": listed}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("entry")
    one.add_argument("path", type=pathlib.Path)

    change = commands.add_parser("check")
    change.add_argument("--base", type=pathlib.Path, required=True)
    change.add_argument("--head", type=pathlib.Path, required=True)
    change.add_argument("--author", required=True)
    change.add_argument("--owner", required=True)
    change.add_argument("--summary", type=pathlib.Path)

    whole = commands.add_parser("index")
    whole.add_argument("--plugins", type=pathlib.Path, required=True)
    whole.add_argument("--previous", type=pathlib.Path)
    whole.add_argument("--out", type=pathlib.Path, required=True)

    args = parser.parse_args()

    if args.command == "entry":
        try:
            entry = read_entry(args.path)
            plugin = read_plugin(args.path.name.removesuffix(".toml"), entry, download)
        except Refused as e:
            sys.exit(f"{args.path}: {e}")
        print(f'{plugin["name"]} {plugin["version"]} is ready to be listed.')
    elif args.command == "check":
        summaries, problems = check(args.base, args.head, args.author, args.owner, download)
        text = "\n".join(summaries) or "No entry changed.\n"
        print(text)
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write(text)
        if problems:
            sys.exit("\n".join(problems))
    else:
        previous = {}
        if args.previous and args.previous.is_file():
            previous = json.loads(args.previous.read_text(encoding="utf-8"))
        try:
            made = index(args.plugins, previous, download)
        except Refused as e:
            sys.exit(str(e))
        args.out.write_text(json.dumps(made, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f'{len(made["plugins"])} plugins listed.')


if __name__ == "__main__":
    main()
